# -*- coding: utf-8 -*-
"""
roi_common.py —— 公共支持层


"""
import os
import datetime

import arcpy


# --------------------------------------------------------------------------
# 一、成果数据结构定义
# --------------------------------------------------------------------------
# ROI 要素类的标准字段。所有工具写入前都会调用 ensure_roi_schema() 补齐字段。
ROI_FIELDS = [
    # 名称         类型      长度   默认值说明
    ("roi_id",     "LONG",   0,     "ROI 序号，工具自动递增"),
    ("class_name", "TEXT",  64,     "类别名称，如 水体 / 植被 / 建筑"),
    ("class_value", "LONG",  0,     "类别编码，用于分类统计与栅格化"),
    ("method",     "TEXT",  32,     "生成方法：区域生长 / 光谱阈值 / 人工"),
    ("src_raster", "TEXT", 254,     "来源影像路径"),
    ("pixel_count", "LONG",  0,     "ROI 覆盖像元数（由工具回填）"),
    ("area_m2",    "DOUBLE", 0,     "面积，平方米（投影坐标）或平方度（地理坐标）"),
    ("created_at", "TEXT",  32,     "创建时间 "),
    ("note",       "TEXT", 254,     "备注"),
]

ROI_ID_FIELD = "roi_id"
ROI_CLASS_FIELD = "class_name"
ROI_VALUE_FIELD = "class_value"
ROI_AREA_FIELD = "area_m2"
ROI_COUNT_FIELD = "pixel_count"

# 中间结果统一放在 in_memory 工作空间
MEM_WS = "in_memory"

_MEM_COUNTER = [0]


def temp_workspace():
    """
    返回本机可用的临时工作空间路径。
        这里先探测 in_memory 是否真的可用，不可用就退回 Pro 管理的 scratch.gdb。。
    """
    try:
        d = arcpy.Describe(MEM_WS)
        if str(getattr(d, "workspaceType", "")) == "InMemory":
            return MEM_WS
    except Exception:
        pass
    return arcpy.env.scratchGDB


def mem_name(base):
    """
    在临时工作空间中生成唯一名称。

    """
    _MEM_COUNTER[0] += 1
    ws = temp_workspace()
    name = "%s_%d" % (base, _MEM_COUNTER[0])
    if ws == MEM_WS:
        return "%s\\%s" % (MEM_WS, name)
    return os.path.join(ws, name)

# 扩展模块的“界面名称 -> 编码名”映射
EXTENSION_CODES = {
    "Spatial Analyst": "Spatial",
    "Spatial": "Spatial",
    "Image Analyst": "ImageAnalyst",
    "ImageAnalyst": "ImageAnalyst",
    "3D Analyst": "3D",
    "Network Analyst": "Network",
    "Geostatistical Analyst": "GeoStats",
}


# --------------------------------------------------------------------------
# 二、消息与进度
# --------------------------------------------------------------------------
def msg(text):
    """普通信息消息。"""
    arcpy.AddMessage(str(text))


def warn(text):
    """警告消息，不中断执行。"""
    arcpy.AddWarning(str(text))


def error(text):
    """错误消息。GP 工具中 AddError 不会立即中断，需由调用方 raise。"""
    arcpy.AddError(str(text))


def msg_block(title, lines):
    """按“标题 + 若干条”格式输出一段消息，方便用户阅读自检结果。"""
    msg("-" * 60)
    msg(title)
    msg("-" * 60)
    for line in lines:
        msg("  " + str(line))


class SteppedProgress(object):
    """
    步进式进度条。

    用法：
        with SteppedProgress("区域生长", total=len(seeds)) as pg:
            for i, s in enumerate(seeds):
                pg.step(i, "处理种子 %d" % (i + 1))
                ...
    """

    def __init__(self, label, total):
        self.label = label
        self.total = max(int(total), 1)
        self._started = False

    def __enter__(self):
        arcpy.SetProgressor("step", self.label, 0, self.total, 1)
        self._started = True
        return self

    def step(self, index, message=None):
        if not self._started:
            return
        arcpy.SetProgressorPosition(min(index, self.total))
        if message:
            arcpy.SetProgressorLabel("%s：%s" % (self.label, message))

    def __exit__(self, exc_type, exc_val, exc_tb):
        arcpy.ResetProgressor()
        return False


# --------------------------------------------------------------------------
# 三、许可检查
# --------------------------------------------------------------------------
def check_extension(name):
    """
    检查并临时检出扩展模块，返回 (ok, 说明文字)。

    """
    code = EXTENSION_CODES.get(name, name)
    try:
        status = arcpy.CheckExtension(code)
        if status == "Available":
            arcpy.CheckOutExtension(code)
            return True, "已检出扩展 %s（%s）" % (code, name)
        return False, "扩展 %s 不可用（状态：%s）" % (code, status)
    except Exception as exc:                       # 许可服务异常时不应中断主流程
        return False, "扩展 %s 检查失败：%s" % (code, exc)

# --------------------------------------------------------------------------
# 四、栅格元信息
# --------------------------------------------------------------------------
def raster_info(path):
    """
    读取栅格的关键元信息，返回 dict。

    """
    r = arcpy.Raster(path)
    ext = r.extent
    info = {
        "path": path,
        "band_count": int(r.bandCount),
        "pixel_type": str(r.pixelType),            # 例：U8 / S16 / F32
        "width": int(r.width),
        "height": int(r.height),
        "cell_x": float(r.meanCellWidth),
        "cell_y": float(r.meanCellHeight),
        "xmin": float(ext.XMin),
        "ymin": float(ext.YMin),
        "xmax": float(ext.XMax),
        "ymax": float(ext.YMax),
        "nodata": r.noDataValue,
        "sr": r.spatialReference,
        "sr_type": r.spatialReference.type,        # Projected / Geographic / Unknown
        "sr_name": r.spatialReference.name,
        "is_integer": str(r.pixelType).startswith(("U", "S")),
    }
    info["total_cells"] = info["width"] * info["height"]
    return info


def min_area_warning(info, min_area):
    """
    检查“最小面积过滤”是否小于单个像元面积，是则返回提示文本，否则返回 None。

    """
    try:
        cell_area = abs(float(info["cell_x"]) * float(info["cell_y"]))
        ma = float(min_area)
    except (KeyError, TypeError, ValueError):
        return None
    if cell_area > 0 and 0 <= ma < cell_area:
        return ("最小面积过滤（%g）小于单个像元面积（%g 平方地图单位），等于不过滤，"
                "碎斑会全部保留；建议设为 %g（10 个像元）以上。"
                % (ma, cell_area, cell_area * 10))
    return None


def bit_depth_of(pixel_type):
    """把 arcpy 的 pixelType 转成位深，用于判断是否需要 BigTIFF。"""
    table = {"U1": 1, "U2": 2, "U4": 4, "U8": 8,
             "U16": 16, "S8": 8, "S16": 16,
             "U32": 32, "S32": 32, "F32": 32, "F64": 64}
    return table.get(str(pixel_type).upper(), 0)


def raster_report_lines(info, roi_fc=None):
    """
    生成“数据自检”结果的文本行。被 InitROI 工具直接打印到消息窗口，
    同时可写入 txt 报告。
    """
    band_bytes = (bit_depth_of(info["pixel_type"]) + 7) // 8
    approx_mb = info["total_cells"] * max(band_bytes, 1) * max(info["band_count"], 1) / 1024.0 / 1024.0

    lines = [
        "影像路径      ：%s" % info["path"],
        "波段数        ：%d" % info["band_count"],
        "像元类型/位深 ：%s / %d 位" % (info["pixel_type"], bit_depth_of(info["pixel_type"])),
        "行列数        ：%d 列 × %d 行（共 %s 个像元）" % (
            info["width"], info["height"], format(info["total_cells"], ",")),
        "像元大小      ：%.6g × %.6g %s" % (
            info["cell_x"], info["cell_y"],
            "米" if info["sr_type"] == "Projected" else "度(或未知)"),
        "范围          ：(%.3f, %.3f) - (%.3f, %.3f)" % (
            info["xmin"], info["ymin"], info["xmax"], info["ymax"]),
        "坐标系        ：%s（%s）" % (info["sr_name"], info["sr_type"]),
        "NoData        ：%s" % info["nodata"],
        "估算数据量    ：约 %.1f MB（未压缩）" % approx_mb,
    ]

    # 常见风险自动提示，这是自检工具的主要价值
    if info["sr_type"] == "Geographic":
        lines.append("【提示】影像是地理坐标系（单位=度）："
                     "面积字段将为“平方度”，面积统计无物理意义。"
                     "建议先用“投影”工具转为 CGCS2000 3 度带或 UTM 后再分析。")
    elif info["sr_type"] == "Unknown":
        lines.append("【提示】影像未定义坐标系：面积与距离均不可用，结果无法叠加到其他图层。"
                     "请先用“定义投影”补上正确的空间参考。")

    if info["band_count"] < 3:
        lines.append("【提示】波段数少于 3：光谱阈值工具可正常工作，"
                     "但区域生长建议至少用 2 个波段才能区分地物。")

    if bit_depth_of(info["pixel_type"]) > 8 and info["is_integer"]:
        lines.append("【提示】影像是 %d 位整型：直接做比值运算（如 NDVI）前需先转浮点，"
                     "本工具箱已在内部自动转为 float64 计算，无需手工处理。" % bit_depth_of(info["pixel_type"]))

    if approx_mb > 2048:
        lines.append("【提示】数据量较大（>2GB）：本工具箱按窗口分块读取，不会整幅载入内存；"
                     "若需输出中间栅格，建议使用 BigTIFF 格式。")

    if roi_fc:
        lines.append("ROI 要素类    ：%s（已存在，要素数 %d）" % (
            roi_fc, int(arcpy.management.GetCount(roi_fc)[0])))

    return lines


# --------------------------------------------------------------------------
# 五、路径与命名
# --------------------------------------------------------------------------
def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_parent_dir(path):
    """为输出文件创建父目录（只处理普通文件路径，不处理地理数据库内部的要素类）。"""
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)


def is_geodatabase_path(path):
    low = path.lower()
    return (".gdb" in low) or (".sde" in low)


def is_memory_path(path):
    """
    判断数据集路径是否位于内存/临时工作空间（Pro 的 memory 或 in_memory）。

    """
    p = str(path or "").replace("/", "\\").strip().lower()
    if not p:
        return False
    return p in ("memory", "in_memory") or p.startswith("memory\\") or p.startswith("in_memory\\")


def unique_name(base, workspace):
    """在指定工作空间中生成不冲突的名字，避免覆盖用户已有数据。"""
    name = base
    idx = 1
    while arcpy.Exists(os.path.join(workspace, name)):
        idx += 1
        name = "%s_%d" % (base, idx)
    return name


def safe_text(value, max_len=254):
    """把任意值转成安全字符串：去 None、截断超长、去掉不可见换行。"""
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text[:max_len]


# --------------------------------------------------------------------------
# 六、简易耗时记录（用于文档里的性能测试表）
# --------------------------------------------------------------------------
class Stopwatch(object):
    """
    简易耗时记录，既能当普通对象用，也能用 with 语法：

        with Stopwatch("栅格转面"):
            ...

        sw = Stopwatch("统计")
        ...
        sw.stop()
    """

    def __init__(self, label):
        self.label = label
        self.t0 = datetime.datetime.now()
        self.cost = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.stop()
        return False

    def stop(self):
        self.cost = (datetime.datetime.now() - self.t0).total_seconds()
        msg("【耗时】%s：%.2f 秒" % (self.label, self.cost))
        return self.cost
