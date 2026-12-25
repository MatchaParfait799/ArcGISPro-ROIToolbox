# -*- coding: utf-8 -*-
"""
ROISmartToolbox.pyt —— ROI 智能采集与精修工具箱（ArcGIS Pro Python Toolbox）

"""
import os
import sys
import json
import subprocess
import traceback

import arcpy
import numpy as np

# 把 modules 子目录加入搜索路径，使工具箱可以被整体复制到任意位置运行
_MODULE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modules")
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

import roi_common as C           # noqa: E402
import roi_iotools as IO         # noqa: E402
import roi_algo as A             # noqa: E402
import roi_calib as CAL          # noqa: E402


# ==========================================================================
# 工具箱定义
# ==========================================================================
class Toolbox(object):
    def __init__(self):
        self.label = "ROI 智能采集与精修工具箱"
        self.alias = "roismart"
        self.description = (
            "面向遥感影像的感兴趣区（ROI）采集、诊断与应用工具箱，"
            "提供区域生长提取、光谱阈值提取、分区统计、类别可分性诊断与批量应用。"
        )
        self.tools = [ToolInitROI, ToolGrowROI, ToolThresholdROI,
                      ToolROIStats, ToolApplyROI, ToolSamRefine]


# ==========================================================================
# 公共基类：统一异常处理与参数校验
# ==========================================================================
class _RoiToolBase(object):
    """所有工具的共同行为：异常统一捕获、输出统一的错误信息。"""

    canRunInBackground = True

    def __init__(self):
        self.label = "未命名工具"
        self.description = ""
        self.canRunInBackground = True

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        return

    def updateMessages(self, parameters):
        return

    def execute(self, parameters, messages):
        try:
            self._run(parameters, messages)
        except Exception:
            arcpy.AddError("=" * 60)
            arcpy.AddError("工具执行失败：%s" % self.label)
            arcpy.AddError("-" * 60)
            for line in traceback.format_exc().rstrip().splitlines():
                arcpy.AddError(line)
            arcpy.AddError("=" * 60)
            raise

    def _run(self, parameters, messages):
        raise NotImplementedError

    # ---- 供子类复用的校验小工具 ----
    @staticmethod
    def _require_raster(p, idx, name="输入影像"):
        path = p[idx].valueAsText
        if not path or not arcpy.Exists(path):
            raise RuntimeError("%s 不存在：%s" % (name, path))
        return path

    @staticmethod
    def _require_fc(p, idx, name="ROI 要素类"):
        path = p[idx].valueAsText
        if not path or not arcpy.Exists(path):
            raise RuntimeError("%s 不存在：%s" % (name, path))
        return path


def _same_grid(a, b):
    """
    判断两个栅格是否严格同网格（同坐标系、同像元大小、同范围与行列数）。
    返回 (ok, 说明)。用于“生长范围掩膜”与输入影像的对齐校验。
    """
    def _sr_key(info):
        sr = info.get("sr")
        code = getattr(sr, "factoryCode", 0) if sr is not None else 0
        return (str(code), str(info.get("sr_name", "")))

    if _sr_key(a) != _sr_key(b):
        return False, "坐标系不同（影像 %s，掩膜 %s）" % (a.get("sr_name"), b.get("sr_name"))
    if a["width"] != b["width"] or a["height"] != b["height"]:
        return False, "行列数不同（影像 %d×%d，掩膜 %d×%d）" % (
            a["width"], a["height"], b["width"], b["height"])
    tol_x = max(abs(a["cell_x"]), 1e-9) * 1e-6
    tol_y = max(abs(a["cell_y"]), 1e-9) * 1e-6
    if abs(a["cell_x"] - b["cell_x"]) > tol_x or abs(a["cell_y"] - b["cell_y"]) > tol_y:
        return False, "像元大小不同"
    tol_ext = max(abs(a["cell_x"]), abs(a["cell_y"])) * 0.01
    for key in ("xmin", "ymin", "xmax", "ymax"):
        if abs(a[key] - b[key]) > tol_ext:
            return False, "范围不对齐（%s 相差 %.3g）" % (key, abs(a[key] - b[key]))
    return True, ""


# ==========================================================================
# T1 数据自检与 ROI 数据集初始化
# ==========================================================================
class ToolInitROI(_RoiToolBase):
    def __init__(self):
        super(ToolInitROI, self).__init__()
        # Pro 按工具 label 字母序显示，无法用 self.tools 控制顺序。
        # 为去掉可见序号又保持原 1→6 顺序，在 label 前加不同数量的零宽空格 U+200B 作排序键（界面不可见）。
        self.label = "\u200b\u200b\u200b\u200b\u200b数据自检与 ROI 数据集初始化"
        self.description = (
            "检查待分析影像的波段数、位深、像元大小、坐标系类型、数据量与辐射定标信息，"
            "自动提示地理坐标系、位深、大数据量、指数前是否需要 DN→反射率换算等风险；"
            "同时创建一个带标准字段的 ROI 面要素类，供后续工具写入。"
        )

    def getParameterInfo(self):
        p_raster = arcpy.Parameter(
            displayName="输入影像",
            name="in_raster", datatype="DERasterDataset",
            parameterType="Required", direction="Input")

        p_roi = arcpy.Parameter(
            displayName="输出 ROI 要素类",
            name="out_roi_fc", datatype="DEFeatureClass",
            parameterType="Required", direction="Output")
        p_roi.value = "ROI_Base"

        p_overwrite = arcpy.Parameter(
            displayName="覆盖已存在的 ROI 要素类",
            name="overwrite", datatype="GPBoolean",
            parameterType="Optional", direction="Input")
        p_overwrite.value = True

        p_report = arcpy.Parameter(
            displayName="自检报告（可选）",
            name="out_report", datatype="DEFile",
            parameterType="Optional", direction="Output")

        return [p_raster, p_roi, p_overwrite, p_report]

    def updateMessages(self, parameters):
        # 参数联动演示：输入影像变了就重新评估一次，提示波段数与坐标系
        if parameters[0].value and not parameters[0].hasBeenValidated:
            try:
                info = C.raster_info(parameters[0].valueAsText)
                if info["sr_type"] == "Geographic":
                    parameters[0].setWarningMessage(
                        "影像是地理坐标系，面积字段将失去物理意义，建议先投影。")
                elif info["sr_type"] == "Unknown":
                    parameters[0].setWarningMessage(
                        "影像未定义坐标系，结果无法与其他图层叠加。")
            except Exception:
                pass

    def _run(self, parameters, messages):
        raster = self._require_raster(parameters, 0)
        out_fc = parameters[1].valueAsText
        overwrite = bool(parameters[2].value) if parameters[2].value else True
        report_path = parameters[3].valueAsText

        info = C.raster_info(raster)
        with C.Stopwatch("数据自检"):
            lines = C.raster_report_lines(info)
            if info["band_count"] < 2:
                lines.append("提示：单波段影像无法计算归一化差值指数（NDVI/NDWI），工具 3 仅可用“单波段区间”。")
            # 辐射定标识别：判断工具 3 计算指数前是否需要把 DN 换算为反射率
            cal = CAL.detect_calibration(raster)
            lines.extend(cal["lines"])
            if cal.get("warning"):
                lines.append("警告：" + cal["warning"])

        C.msg_block("影像自检结果", lines)
        if cal.get("warning"):
            C.warn(cal["warning"])
        elif cal["apply"]:
            C.msg("提示：工具 3 计算指数时将自动按上述定标公式换算。")

        with C.Stopwatch("创建 ROI 要素类"):
            IO.create_roi_fc(out_fc, info["sr"], overwrite=overwrite)
        C.msg("ROI 要素类已就绪：%s" % out_fc)
        if C.is_memory_path(out_fc):
            C.warn("输出 ROI 要素类位于内存工作空间 memory：关闭工程/Pro 后数据会丢失；"
                   "需要保留请输出到 .gdb 内的要素类或 .shp。")
        C.msg("标准字段：%s" % ", ".join([f[0] for f in C.ROI_FIELDS]))

        if report_path:
            C.ensure_parent_dir(report_path)
            with open(report_path, "w", encoding="utf-8") as fh:
                fh.write("ROI 工具箱 —— 数据自检报告\n")
                fh.write("生成时间：%s\n" % C.now_str())
                fh.write("=" * 60 + "\n")
                fh.write("\n".join(lines) + "\n")
            C.msg("自检报告已写入：%s" % report_path)


# ==========================================================================
# T2 区域生长 ROI 提取
# ==========================================================================
class ToolGrowROI(_RoiToolBase):
    def __init__(self):
        super(ToolGrowROI, self).__init__()
        self.label = "\u200b\u200b\u200b\u200b区域生长 ROI 提取"
        self.description = (
            "以用户在地图上点击或勾画的种子为起点，按多波段光谱相似性向外生长，"
            "自动贴合地物边界并生成 ROI 面。对应 ENVI 的 ROI Grow 功能。\n"
            "推荐参数：策略=标准化欧氏距离，k=2.5，8 邻域，最大像元 20000。"
        )

    def getParameterInfo(self):
        p_raster = arcpy.Parameter(displayName="输入影像", name="in_raster",
                                   datatype="DERasterDataset",
                                   parameterType="Required", direction="Input")

        p_roi = arcpy.Parameter(displayName="写入的 ROI 要素类", name="roi_fc",
                                datatype="DEFeatureClass",
                                parameterType="Required", direction="Input")

        p_seeds = arcpy.Parameter(displayName="种子", name="seeds",
                                  datatype="GPFeatureRecordSetLayer",
                                  parameterType="Required", direction="Input")

        p_bands = arcpy.Parameter(displayName="参与生长的波段", name="band_list",
                                  datatype="GPString",
                                  parameterType="Required", direction="Input")
        p_bands.value = "1 2 3"

        p_class = arcpy.Parameter(displayName="类别名称", name="class_name",
                                  datatype="GPString",
                                  parameterType="Required", direction="Input")
        p_class.value = "新建类别"

        p_value = arcpy.Parameter(displayName="类别编码", name="class_value",
                                  datatype="GPLong",
                                  parameterType="Optional", direction="Input")
        p_value.value = 1

        p_strategy = arcpy.Parameter(displayName="相似性判据", name="strategy",
                                     datatype="GPString",
                                     parameterType="Required", direction="Input")
        p_strategy.filter.type = "ValueList"
        p_strategy.filter.list = ["标准化欧氏距离", "标准差倍数"]

        p_k = arcpy.Parameter(displayName="相似性阈值 k", name="k_sigma",
                              datatype="GPDouble",
                              parameterType="Required", direction="Input")
        p_k.value = 2.5

        p_nb = arcpy.Parameter(displayName="邻域", name="neighborhood",
                               datatype="GPString",
                               parameterType="Required", direction="Input")
        p_nb.filter.type = "ValueList"
        p_nb.filter.list = ["8 邻域", "4 邻域"]

        p_maxpx = arcpy.Parameter(displayName="最大生长像元数", name="max_pixels",
                                  datatype="GPLong",
                                  parameterType="Required", direction="Input")
        p_maxpx.value = 20000

        p_maxit = arcpy.Parameter(displayName="最大迭代次数", name="max_iter",
                                  datatype="GPLong",
                                  parameterType="Required", direction="Input")
        p_maxit.value = 200

        p_buf = arcpy.Parameter(displayName="种子缓冲半径", name="seed_buffer",
                                datatype="GPLong",
                                parameterType="Required", direction="Input")
        p_buf.value = 1

        p_minarea = arcpy.Parameter(displayName="最小面积过滤",
                                    name="min_area", datatype="GPDouble",
                                    parameterType="Optional", direction="Input")
        p_minarea.value = 4.0

        p_growmask = arcpy.Parameter(
            displayName="生长范围掩膜（可选）", name="grow_mask",
            datatype="DERasterDataset",
            parameterType="Optional", direction="Input")

        p_mask = arcpy.Parameter(displayName="输出的二值掩膜（可选）", name="out_mask",
                                 datatype="DERasterDataset",
                                 parameterType="Optional", direction="Output")

        return [p_raster, p_roi, p_seeds, p_bands, p_class, p_value,
                p_strategy, p_k, p_nb, p_maxpx, p_maxit, p_buf, p_minarea,
                p_growmask, p_mask]

    def updateParameters(self, parameters):
        # 参数联动：种子要素没画的时候，把后续参数置灰，避免用户先填一堆再发现没种子
        has_seed = parameters[2].value is not None
        for i in range(3, 14):
            parameters[i].enabled = has_seed

    def updateMessages(self, parameters):
        if parameters[0].value and not parameters[0].hasBeenValidated:
            try:
                n = C.raster_info(parameters[0].valueAsText)["band_count"]
                idx = IO.parse_band_list(parameters[3].valueAsText, n)
                if max(idx) + 1 > n:
                    parameters[3].setErrorMessage(
                        "波段号超出范围：影像只有 %d 个波段。" % n)
            except Exception:
                pass
        if parameters[7].value is not None:
            try:
                k = float(parameters[7].value)
                if k <= 0:
                    parameters[7].setErrorMessage("阈值 k 必须大于 0。")
                elif k > 8:
                    if not parameters[13].value:
                        parameters[7].setWarningMessage("k 过大，生长可能越过地物边界。")
                elif parameters[13].value:
                    parameters[7].setWarningMessage(
                        "已提供生长范围掩膜：建议把 k 调大（如 20~100），"
                        "否则光谱判据仍会把大面积目标筛成小块。")
            except Exception:
                pass
        if (parameters[0].value and parameters[13].value
                and not parameters[13].hasBeenValidated):
            try:
                info = C.raster_info(parameters[0].valueAsText)
                m_info = C.raster_info(parameters[13].valueAsText)
                ok, why = _same_grid(info, m_info)
                if not ok:
                    parameters[13].setErrorMessage(
                        "生长范围掩膜与输入影像网格不一致：%s。请用工具 3 在同一影像上生成的掩膜，或先对齐。" % why)
            except Exception:
                pass

    def _run(self, parameters, messages):
        raster = self._require_raster(parameters, 0)
        roi_fc = self._require_fc(parameters, 1)
        seed_fs = parameters[2].value
        band_list = parameters[3].valueAsText
        class_name = parameters[4].valueAsText or "未命名"
        class_value = parameters[5].value or 1
        strategy = "euclid" if "欧氏" in (parameters[6].valueAsText or "") else "sigma"
        k = float(parameters[7].value)
        connectivity = 4 if "4" in (parameters[8].valueAsText or "") else 8
        max_pixels = int(parameters[9].value)
        max_iter = int(parameters[10].value)
        seed_buffer = int(parameters[11].value)
        min_area = float(parameters[12].value) if parameters[12].value else 0.0
        grow_mask = parameters[13].valueAsText if parameters[13].value else None
        out_mask = parameters[14].valueAsText

        if seed_fs is None:
            raise RuntimeError("没有提供种子。请用参数面板里的画笔在地图上点选或勾画种子。")

        # 种子可能是内存要素集，也可能是已存在的要素类，统一落到临时工作空间
        seed_fc = C.mem_name("seeds_in")
        try:
            arcpy.management.CopyFeatures(seed_fs, seed_fc)
        except Exception:
            seed_fs.save(seed_fc)

        n_seed = int(arcpy.management.GetCount(seed_fc)[0])
        C.msg("种子要素数：%d" % n_seed)

        info = C.raster_info(raster)
        band_idx = IO.parse_band_list(band_list, info["band_count"])
        C.msg("参与生长的波段（1 起）：%s" % ", ".join(str(i + 1) for i in band_idx))

        # ---- 是否整幅读入内存 ----
        need = info["total_cells"] * len(band_idx)
        full_read = need <= 60_000_000
        if full_read:
            full, meta = IO.read_bands(raster, band_idx, info)
            C.msg("整幅读入：%d 波段 × %d 行 × %d 列（约 %.0f MB）" % (
                full.shape[0], full.shape[1], full.shape[2],
                full.nbytes / 1024.0 / 1024.0))
        else:
            C.msg("影像较大（%s 个像元），改为逐种子窗口处理，避免内存溢出。"
                  % format(info["total_cells"], ","))

        # ---- 生长范围掩膜（可选）----
        allowed_full = None
        if grow_mask:
            if not arcpy.Exists(grow_mask):
                raise RuntimeError("生长范围掩膜不存在：%s" % grow_mask)
            m_info = C.raster_info(grow_mask)
            ok, why = _same_grid(info, m_info)
            if not ok:
                raise RuntimeError("生长范围掩膜与输入影像网格不一致：%s" % why)
            C.msg("已提供生长范围掩膜：%s（生长只在掩膜非0且非NoData处进行）" % grow_mask)
            if full_read:
                allowed_full = IO.read_mask_window(grow_mask, meta)
                n_allow = int(allowed_full.sum())
                if n_allow == 0:
                    raise RuntimeError("生长范围掩膜中没有有效像元（全为 0 或 NoData）。")
                C.msg("掩膜有效像元：%d（占影像 %.2f%%）" % (
                    n_allow, 100.0 * n_allow / float(allowed_full.size)))
            C.msg("提示：提供掩膜后边界由掩膜决定；若掩膜内光谱不均，请把 k 调大（如 20~100），"
                  "并按目标规模放大“最大像元数/最大迭代次数”，否则仍可能只长出一小块或被截断。")

        # ---- 逐种子生长 ----
        vocab = []
        total_mask = np.zeros((info["height"], info["width"]), dtype=bool)
        next_id = IO.next_roi_id(roi_fc)
        inserted_total = 0

        with C.SteppedProgress("区域生长", total=n_seed) as pg:
            with arcpy.da.SearchCursor(seed_fc, ["OID@", "SHAPE@"]) as cur:
                for i, (oid, shape) in enumerate(cur):
                    pg.step(i, "种子 %d/%d" % (i + 1, n_seed))

                    if full_read:
                        sub, sub_meta = full, meta
                        allowed = allowed_full
                    else:
                        pad = int(np.sqrt(max_pixels)) + seed_buffer + 4
                        window = IO.geometry_window(shape, info, pad_pixels=pad)
                        sub, sub_meta = IO.read_bands(raster, band_idx, info, window=window)
                        allowed = (IO.read_mask_window(grow_mask, sub_meta)
                                   if grow_mask else None)

                    seed_mask = IO.rasterize_geometry(shape, sub_meta, seed_buffer)
                    if not seed_mask.any():
                        C.warn("种子 %d 落在影像范围外，已跳过。" % (oid,))
                        continue
                    if allowed is not None:
                        if not (seed_mask & allowed).any():
                            C.warn("种子 %d 落在生长范围掩膜之外（或掩膜缺失），已跳过。" % (oid,))
                            continue
                        seed_mask = seed_mask & allowed

                    # 有掩膜时不再用 sqrt(max_pixels) 截断搜索窗口：
                    # 面积上限由 allowed 与 max_pixels 控制，避免 mask 内的大目标被窗口切掉
                    sr_box = (max(sub_meta["rows"], sub_meta["cols"])
                              if allowed is not None else None)
                    grown, rep = A.region_grow(
                        sub, seed_mask, k=k, strategy=strategy,
                        connectivity=connectivity, max_pixels=max_pixels,
                        max_iter=max_iter, seed_buffer=seed_buffer,
                        search_radius=sr_box, allowed=allowed)

                    if not grown.any():
                        continue

                    # 汇总到整幅掩膜，供可选的掩膜输出使用
                    if full_read:
                        total_mask |= grown
                    else:
                        r0, c0 = sub_meta["r0"], sub_meta["c0"]
                        total_mask[r0:r0 + sub_meta["rows"],
                                   c0:c0 + sub_meta["cols"]] |= grown

                    # 单个种子 -> 一个（或少数几个）ROI 面
                    poly_fc = C.mem_name("grow_poly")
                    IO.mask_to_polygons(grown, sub_meta, poly_fc,
                                        simplify=False, min_area=min_area)
                    n_poly = int(arcpy.management.GetCount(poly_fc)[0])
                    if n_poly == 0:
                        C.warn("种子 %d 生长结果在最小面积过滤后为空。" % (oid,))
                        continue

                    inserted_total += IO.append_polygons_as_roi(
                        roi_fc, poly_fc, class_name, class_value, "区域生长", raster,
                        note="种子 OID=%d 迭代=%d 停止=%s k=%g 掩膜=%s" % (
                            oid, rep["iterations"], rep["stopped_by"], k,
                            "有" if grow_mask else "无"),
                        next_id=next_id)
                    next_id += n_poly
                    vocab.append(rep)

        # ---- 面积与像元数回填 ----
        with C.Stopwatch("面积计算"):
            IO.calculate_area(roi_fc)
            IO.fill_pixel_count(roi_fc, raster)

        # ---- 汇总 ----
        C.msg("-" * 60)
        C.msg("共生成了 %d 个 ROI 面，写入：%s" % (inserted_total, roi_fc))
        for r in vocab:
            C.msg("  种子统计：均值=%s σ=%s 迭代=%d 像元=%d 停止=%s" % (
                r["mean"], r["sigma"], r["iterations"],
                r["grown_pixels"], r["stopped_by"]))

        if out_mask:
            IO.array_to_raster(total_mask.astype("uint8"), {
                "rows": info["height"], "cols": info["width"],
                "xmin": info["xmin"], "ymin": info["ymin"],
                "xmax": info["xmax"], "ymax": info["ymax"],
                "cell_x": info["cell_x"], "cell_y": info["cell_y"],
                "sr": info["sr"],
            }, out_mask, nodata_value=0, dtype="uint8")
            C.msg("二值掩膜已输出：%s" % out_mask)


# ==========================================================================
# T3 光谱阈值 ROI 提取
# ==========================================================================
class ToolThresholdROI(_RoiToolBase):
    def __init__(self):
        super(ToolThresholdROI, self).__init__()
        self.label = "\u200b\u200b\u200b光谱阈值 / 指数 ROI 提取"
        self.description = (
            "按归一化差值指数（NDVI、NDWI 等）或单波段区间批量提取地物并转为 ROI。"
        )

    def getParameterInfo(self):
        p_raster = arcpy.Parameter(displayName="输入影像", name="in_raster",
                                   datatype="DERasterDataset",
                                   parameterType="Required", direction="Input")
        p_roi = arcpy.Parameter(displayName="写入的 ROI 要素类", name="roi_fc",
                                datatype="DEFeatureClass",
                                parameterType="Required", direction="Input")

        p_mode = arcpy.Parameter(displayName="提取方式", name="mode",
                                 datatype="GPString",
                                 parameterType="Required", direction="Input")
        p_mode.filter.type = "ValueList"
        p_mode.filter.list = ["归一化差值指数", "单波段区间"]

        p_ba = arcpy.Parameter(displayName="波段 A", name="band_a",
                               datatype="GPLong",
                               parameterType="Required", direction="Input")
        p_ba.value = 4

        p_bb = arcpy.Parameter(displayName="波段 B", name="band_b",
                               datatype="GPLong",
                               parameterType="Optional", direction="Input")
        p_bb.value = 3

        p_low = arcpy.Parameter(displayName="阈值下限", name="t_low",
                                datatype="GPDouble",
                                parameterType="Required", direction="Input")
        p_low.value = 0.3

        p_high = arcpy.Parameter(displayName="阈值上限", name="t_high",
                                 datatype="GPDouble",
                                 parameterType="Optional", direction="Input")
        p_high.value = 1.0

        p_class = arcpy.Parameter(displayName="类别名称", name="class_name",
                                  datatype="GPString",
                                  parameterType="Required", direction="Input")
        p_class.value = "植被"

        p_value = arcpy.Parameter(displayName="类别编码", name="class_value",
                                  datatype="GPLong",
                                  parameterType="Optional", direction="Input")
        p_value.value = 2

        p_minarea = arcpy.Parameter(displayName="最小面积过滤",
                                    name="min_area", datatype="GPDouble",
                                    parameterType="Optional", direction="Input")
        p_minarea.value = 200.0

        p_smooth = arcpy.Parameter(displayName="3×3 开运算去噪", name="smooth",
                                   datatype="GPBoolean",
                                   parameterType="Optional", direction="Input")
        p_smooth.value = True

        p_calib = arcpy.Parameter(displayName="指数辐射定标", name="calib_mode",
                                  datatype="GPString",
                                  parameterType="Optional", direction="Input")
        p_calib.filter.type = "ValueList"
        p_calib.filter.list = ["自动识别", "不换算", "手动指定"]
        p_calib.value = "自动识别"

        p_gain = arcpy.Parameter(displayName="定标增益", name="calib_gain",
                                 datatype="GPDouble",
                                 parameterType="Optional", direction="Input")
        p_gain.value = 1.0

        p_offset = arcpy.Parameter(displayName="定标偏置", name="calib_offset",
                                   datatype="GPDouble",
                                   parameterType="Optional", direction="Input")
        p_offset.value = 0.0

        p_mask = arcpy.Parameter(displayName="输出的二值掩膜（可选）", name="out_mask",
                                 datatype="DERasterDataset",
                                 parameterType="Optional", direction="Output")

        return [p_raster, p_roi, p_mode, p_ba, p_bb, p_low, p_high,
                p_class, p_value, p_minarea, p_smooth,
                p_calib, p_gain, p_offset, p_mask]

    def updateParameters(self, parameters):
        # 参数联动：单波段区间模式下，波段 B 无意义，置灰。
        # 注意：Parameter.displayName 是只读属性，运行时不能改，只能控制 enabled/value。
        is_index = (parameters[2].valueAsText or "") == "归一化差值指数"
        manual = "手动" in (parameters[11].valueAsText or "")
        parameters[4].enabled = is_index
        parameters[11].enabled = is_index
        parameters[12].enabled = is_index and manual
        parameters[13].enabled = is_index and manual

    def updateMessages(self, parameters):
        if parameters[0].value and not parameters[0].hasBeenValidated:
            try:
                n = C.raster_info(parameters[0].valueAsText)["band_count"]
                for idx, name in ((3, "波段 A"), (4, "波段 B")):
                    v = parameters[idx].value
                    if v is not None and (int(v) < 1 or int(v) > n):
                        parameters[idx].setErrorMessage(
                            "%s 超出范围：影像共 %d 个波段。" % (name, n))
            except Exception:
                pass
        if (parameters[3].value and parameters[4].value
                and (parameters[2].valueAsText or "") == "归一化差值指数"
                and int(parameters[3].value) == int(parameters[4].value)):
            parameters[4].setErrorMessage("波段 A 与波段 B 不能相同，否则指数恒为 0。")
        if (parameters[0].value and not parameters[0].hasBeenValidated
                and (parameters[2].valueAsText or "") == "归一化差值指数"
                and "自动" in (parameters[11].valueAsText or "")):
            try:
                det = CAL.detect_calibration(parameters[0].valueAsText)
                if det.get("warning"):
                    parameters[11].setWarningMessage(det["warning"][:250])
            except Exception:
                pass
        # 最小面积过滤小于单个像元面积时提示：30 m 影像单像元 = 900 m²，默认 200 等于不过滤
        if (parameters[0].value and parameters[9].value is not None
                and (not parameters[0].hasBeenValidated
                     or not parameters[9].hasBeenValidated)):
            try:
                msg = C.min_area_warning(
                    C.raster_info(parameters[0].valueAsText), parameters[9].value)
                if msg:
                    parameters[9].setWarningMessage(msg)
            except Exception:
                pass

    def _run(self, parameters, messages):
        raster = self._require_raster(parameters, 0)
        roi_fc = self._require_fc(parameters, 1)
        mode = parameters[2].valueAsText or "归一化差值指数"
        band_a = int(parameters[3].value)
        band_b = int(parameters[4].value) if parameters[4].value else None
        t_low = float(parameters[5].value)
        t_high = float(parameters[6].value) if parameters[6].value is not None else None
        class_name = parameters[7].valueAsText or "未命名"
        class_value = parameters[8].value or 1
        min_area = float(parameters[9].value) if parameters[9].value else 0.0
        smooth = bool(parameters[10].value) if parameters[10].value is not None else True
        calib_mode = parameters[11].valueAsText or "自动识别"
        gain_in = parameters[12].value
        offset_in = parameters[13].value
        out_mask = parameters[14].valueAsText

        info = C.raster_info(raster)
        warn_ma = C.min_area_warning(info, min_area)
        if warn_ma:
            C.warn(warn_ma)
        if t_high is not None and t_high <= t_low:
            C.msg("上限（%s）不大于下限（%s），按无上限处理。" % (t_high, t_low))
            t_high = None

        need_bands = [band_a - 1] + ([band_b - 1] if band_b else [])
        with C.Stopwatch("读取波段"):
            img, meta = IO.read_bands(raster, need_bands, info)
        C.msg("读取 %d 个波段，数组 %.0f MB" % (len(need_bands), img.nbytes / 1024.0 / 1024.0))

        with C.Stopwatch("计算掩膜"):
            if mode == "归一化差值指数":
                # ---- 辐射定标：决定指数前是否把 DN 换算成反射率 ----
                gain, offset = 1.0, 0.0
                if "手动" in calib_mode:
                    gain = float(gain_in) if gain_in is not None else 1.0
                    offset = float(offset_in) if offset_in is not None else 0.0
                    C.msg("辐射定标：手动指定，%s" % CAL.describe_calibration_gain_offset(gain, offset))
                elif "不换算" in calib_mode:
                    C.msg("辐射定标：按用户选择不换算，使用原始像元值计算指数。")
                else:
                    det = CAL.detect_calibration(raster)
                    for line in det["lines"]:
                        C.msg(line)
                    if det.get("warning"):
                        C.warn(det["warning"])
                    if det["apply"]:
                        gain, offset = det["gain"], det["offset"]
                        C.msg("已按自动识别结果换算：%s" % CAL.describe_calibration_gain_offset(gain, offset))
                    else:
                        C.msg("自动模式结论：本次不换算，按原始像元值计算指数。")

                data = img
                if gain != 1.0 or offset != 0.0:
                    data = img.copy()
                    data[0] = img[0] * gain + offset
                    data[1] = img[1] * gain + offset
                values = A.normalized_difference(data, 0, 1)
                if "手动" in calib_mode:
                    calib_tag = "手动"
                elif "不换算" in calib_mode:
                    calib_tag = "不换算"
                elif gain != 1.0 or offset != 0.0:
                    calib_tag = "自动(已换算)"
                else:
                    calib_tag = "自动(未换算)"
                C.msg("归一化差值指数：(B%d - B%d)/(B%d + B%d)，阈值 [%s, %s)" % (
                    band_a, band_b, band_a, band_b, t_low, "∞" if t_high is None else t_high))
                note_text = "指数 B%d/B%d [%g,%s) 定标=%s" % (
                    band_a, band_b, t_low, "∞" if t_high is None else "%g" % t_high,
                    calib_tag)
            else:
                if "自动" not in calib_mode and "不换算" not in calib_mode:
                    C.msg("提示：单波段区间模式按原始像元值比较，不使用辐射定标。")
                values = img[0]
                C.msg("单波段 B%d，阈值 [%s, %s)" % (
                    band_a, t_low, "∞" if t_high is None else t_high))
                note_text = "单波段 B%d [%g,%s)" % (
                    band_a, t_low, "∞" if t_high is None else "%g" % t_high)

            mask = A.range_mask(values, t_low, t_high, inclusive_low=True,
                                inclusive_high=False)
            if smooth:
                before = int(mask.sum())
                mask = A.morph_open(mask, iterations=1, connectivity=8)
                C.msg("开运算去噪：%d -> %d 像元" % (before, int(mask.sum())))

        C.msg("命中像元：%d（占影像 %.2f%%）" % (
            int(mask.sum()), 100.0 * mask.sum() / float(info["total_cells"])))
        if not mask.any():
            C.warn("没有像元满足条件，请放宽阈值。")
            return

        poly_fc = C.mem_name("thr_poly")
        with C.Stopwatch("栅格转面"):
            IO.mask_to_polygons(mask, meta, poly_fc, simplify=False, min_area=min_area)
        n_poly = int(arcpy.management.GetCount(poly_fc)[0])
        C.msg("转面并过滤后剩余 %d 个面。" % n_poly)
        if n_poly == 0:
            C.warn("所有面都小于最小面积阈值，请减小 min_area。")
            return

        n = IO.append_polygons_as_roi(roi_fc, poly_fc, class_name, class_value,
                                      "光谱阈值", raster, note=note_text,
                                      next_id=IO.next_roi_id(roi_fc))
        with C.Stopwatch("面积计算"):
            IO.calculate_area(roi_fc)
            IO.fill_pixel_count(roi_fc, raster)
        C.msg("已写入 %d 个 ROI 面到 %s" % (n, roi_fc))

        if out_mask:
            IO.array_to_raster(mask.astype("uint8"), meta, out_mask,
                               nodata_value=0, dtype="uint8")
            C.msg("二值掩膜已输出：%s" % out_mask)


# ==========================================================================
# T4 ROI 统计与可分性诊断
# ==========================================================================
class ToolROIStats(_RoiToolBase):
    def __init__(self):
        super(ToolROIStats, self).__init__()
        self.label = "\u200b\u200bROI 统计与可分性诊断"
        self.description = (
            "逐个 ROI 计算各波段的像元数、均值、标准差、极值；"
            "按类别汇总后计算两两之间的 J-M 距离与变换离散度（TD），"
            "用于判断样本是否够用、是否需要合并类别。\n"
            "同时对 ROI 要素类的面积字段做分组统计（调用 analysis.Statistics）。"
        )

    def getParameterInfo(self):
        p_raster = arcpy.Parameter(displayName="输入影像", name="in_raster",
                                   datatype="DERasterDataset",
                                   parameterType="Required", direction="Input")
        p_roi = arcpy.Parameter(displayName="ROI 要素类", name="roi_fc",
                                datatype="DEFeatureClass",
                                parameterType="Required", direction="Input")
        p_bands = arcpy.Parameter(displayName="统计的波段", name="band_list",
                                  datatype="GPString",
                                  parameterType="Required", direction="Input")
        p_bands.value = "1 2 3"

        p_field = arcpy.Parameter(displayName="类别字段", name="class_field",
                                  datatype="GPString",
                                  parameterType="Required", direction="Input")
        p_field.value = C.ROI_CLASS_FIELD

        p_stats = arcpy.Parameter(displayName="输出：ROI 逐条统计表", name="out_stats_table",
                                  datatype="DETable",
                                  parameterType="Required", direction="Output")
        p_stats.value = "ROI_Stats"

        p_sep = arcpy.Parameter(displayName="输出：类别可分性表", name="out_sep_table",
                                datatype="DETable",
                                parameterType="Required", direction="Output")
        p_sep.value = "ROI_Separability"

        p_class_report = arcpy.Parameter(
            displayName="输出：类别字段统计表（可选）", name="out_class_table",
            datatype="DETable", parameterType="Optional", direction="Output")

        p_report = arcpy.Parameter(displayName="输出：文字报告（可选）", name="out_report",
                                   datatype="DEFile",
                                   parameterType="Optional", direction="Output")

        return [p_raster, p_roi, p_bands, p_field, p_stats, p_sep, p_class_report, p_report]

    def _run(self, parameters, messages):
        raster = self._require_raster(parameters, 0)
        roi_fc = self._require_fc(parameters, 1)
        band_list = parameters[2].valueAsText
        class_field = parameters[3].valueAsText or C.ROI_CLASS_FIELD
        out_stats = parameters[4].valueAsText
        out_sep = parameters[5].valueAsText
        out_class = parameters[6].valueAsText
        report_path = parameters[7].valueAsText

        info = C.raster_info(raster)
        band_idx = IO.parse_band_list(band_list, info["band_count"])
        field_names = [f.name for f in arcpy.ListFields(roi_fc)]
        if class_field not in field_names:
            raise RuntimeError("类别字段 %s 不存在。可用字段：%s" % (
                class_field, ", ".join(field_names)))

        # ---- 建表 ----
        IO.create_table(out_stats, [
            ("roi_id", "LONG", 0), ("class_name", "TEXT", 64),
            ("band", "LONG", 0), ("pixel_count", "LONG", 0),
            ("mean", "DOUBLE", 0), ("std", "DOUBLE", 0),
            ("vmin", "DOUBLE", 0), ("vmax", "DOUBLE", 0),
        ])
        IO.create_table(out_sep, [
            ("class_a", "TEXT", 64), ("class_b", "TEXT", 64),
            ("jm_distance", "DOUBLE", 0), ("transformed_divergence", "DOUBLE", 0),
            ("level", "TEXT", 64), ("suggestion", "TEXT", 254),
        ])

        # ---- 逐 ROI 统计 ----
        n_roi = int(arcpy.management.GetCount(roi_fc)[0])
        C.msg("ROI 要素数：%d，统计波段：%s" % (
            n_roi, ", ".join(str(i + 1) for i in band_idx)))

        n_acc = 0
        sum_acc = np.zeros(len(band_idx))
        sq_acc = np.zeros(len(band_idx))
        cls_accum = {}

        stats_rows = []
        with C.SteppedProgress("逐 ROI 统计", total=n_roi) as pg:
            with arcpy.da.SearchCursor(roi_fc, ["OID@", class_field, "SHAPE@"]) as cur:
                for i, (oid, cname, shape) in enumerate(cur):
                    pg.step(i, "ROI %d/%d" % (i + 1, n_roi))
                    if shape is None:
                        continue
                    window = IO.geometry_window(shape, info, pad_pixels=2)
                    img, meta = IO.read_bands(raster, band_idx, info, window=window)
                    mask = IO.rasterize_geometry(shape, meta, buffer_pixels=0)
                    if not mask.any():
                        continue

                    st = A.zonal_stats(img, mask)
                    cname = cname or "未分类"
                    acc = cls_accum.setdefault(cname, {
                        "n": 0,
                        "sum": np.zeros(len(band_idx)),
                        "sq": np.zeros(len(band_idx)),
                    })

                    # 像元数按 ROI 记一次，**不能放在波段循环里**，
                    # 否则 4 个波段会把分母放大 4 倍，均值全部偏小。
                    if st["count"] > 0:
                        acc["n"] += int(st["count"])

                    for b, band_stat in enumerate(st["bands"]):
                        stats_rows.append([
                            oid, C.safe_text(cname, 64), band_idx[b] + 1,
                            int(st["count"]),
                            band_stat["mean"], band_stat["std"],
                            band_stat["min"], band_stat["max"],
                        ])
                        if band_stat["mean"] is not None:
                            values = img[b][mask]
                            values = values[np.isfinite(values)]
                            acc["sum"][b] += float(values.sum())
                            acc["sq"][b] += float((values ** 2).sum())

        with arcpy.da.InsertCursor(out_stats, ["roi_id", "class_name", "band",
                                               "pixel_count", "mean", "std",
                                               "vmin", "vmax"]) as icur:
            for row in stats_rows:
                icur.insertRow(row)
        C.msg("逐条统计写入 %d 行：%s" % (len(stats_rows), out_stats))

        # ---- 类别级统计与可分性 ----
        class_stats = {}
        class_rows = []
        for cname, acc in cls_accum.items():
            if acc["n"] == 0:
                continue
            mean = acc["sum"] / acc["n"]
            var = np.maximum(acc["sq"] / acc["n"] - mean ** 2, 0.0)
            class_stats[cname] = {"mean": list(mean), "std": list(np.sqrt(var)),
                                  "count": acc["n"]}
            class_rows.append([cname, acc["n"]] + list(mean) + list(np.sqrt(var)))

        sep_rows = A.pairwise_separability(class_stats)
        with arcpy.da.InsertCursor(out_sep, ["class_a", "class_b", "jm_distance",
                                             "transformed_divergence", "level",
                                             "suggestion"]) as icur:
            for r in sep_rows:
                if r["jm"] >= 1.9:
                    sug = "可直接用于分类"
                elif r["jm"] >= 1.8:
                    sug = "基本可用，建议再补充样本"
                elif r["jm"] >= 1.0:
                    sug = "可分性差，需编辑或增补样本"
                else:
                    sug = "几乎不可分，建议合并为同一类"
                icur.insertRow([r["class_a"], r["class_b"], r["jm"], r["td"],
                                r["level"], sug])

        C.msg_block("类别可分性诊断", [
            "%s vs %s ：J-M=%.3f  TD=%.3f  %s（%s）" % (
                r["class_a"], r["class_b"], r["jm"], r["td"], r["level"],
                "可分" if r["jm"] >= 1.9 else "需关注")
            for r in sep_rows] or ["只有一个类别，无法计算两两可分性。"])

        # ---- 要素类字段统计----
        if out_class:
            with C.Stopwatch("要素类字段统计"):
                IO.field_statistics(
                    roi_fc,
                    [[C.ROI_AREA_FIELD, "SUM;MEAN;MIN;MAX;COUNT"],
                     [C.ROI_COUNT_FIELD, "SUM"]],
                    case_field=class_field,
                    out_table=out_class)
            C.msg("类别字段统计表：%s" % out_class)

        # ---- 文字报告 ----
        if report_path:
            C.ensure_parent_dir(report_path)
            with open(report_path, "w", encoding="utf-8") as fh:
                fh.write("ROI 统计与可分性诊断报告\n生成时间：%s\n%s\n" % (
                    C.now_str(), "=" * 60))
                fh.write("影像：%s\nROI 要素类：%s（%d 个要素）\n" % (raster, roi_fc, n_roi))
                fh.write("统计波段：%s\n\n" % ", ".join(str(i + 1) for i in band_idx))
                fh.write("一、类别级光谱统计\n")
                for cname, st in class_stats.items():
                    fh.write("  %s（%d 个像元）\n" % (cname, st["count"]))
                    for b in range(len(band_idx)):
                        fh.write("    B%-2d mean=%.4f  std=%.4f\n" % (
                            band_idx[b] + 1, st["mean"][b], st["std"][b]))
                fh.write("\n二、两两可分性\n")
                for r in sep_rows:
                    fh.write("  %s vs %s : J-M=%.4f TD=%.4f %s\n" % (
                        r["class_a"], r["class_b"], r["jm"], r["td"], r["level"]))
            C.msg("报告已写入：%s" % report_path)


# ==========================================================================
# T5 ROI 批量应用
# ==========================================================================
class ToolApplyROI(_RoiToolBase):
    def __init__(self):
        super(ToolApplyROI, self).__init__()
        self.label = "\u200bROI 批量应用"
        self.description = (
            "把已采好的 ROI 批量作用到多景影像上：按类别裁剪影像、"
            "按类别生成二值掩膜，或导出类别样本统计表。用于批量生产与交付。"
        )

    def getParameterInfo(self):
        p_roi = arcpy.Parameter(displayName="ROI 要素类", name="roi_fc",
                                datatype="DEFeatureClass",
                                parameterType="Required", direction="Input")

        p_rasters = arcpy.Parameter(displayName="待处理影像",
                                    name="in_rasters", datatype="DERasterDataset",
                                    parameterType="Required", direction="Input",
                                    multiValue=True)

        p_op = arcpy.Parameter(displayName="操作类型", name="op",
                               datatype="GPString",
                               parameterType="Required", direction="Input")
        p_op.filter.type = "ValueList"
        p_op.filter.list = ["按类别裁剪影像", "按类别生成掩膜", "导出类别样本表"]

        p_field = arcpy.Parameter(displayName="类别字段", name="class_field",
                                  datatype="GPString",
                                  parameterType="Required", direction="Input")
        p_field.value = C.ROI_CLASS_FIELD

        p_folder = arcpy.Parameter(displayName="输出文件夹", name="out_folder",
                                   datatype="DEFolder",
                                   parameterType="Required", direction="Output")

        p_table = arcpy.Parameter(displayName="输出：样本统计表",
                                  name="out_table", datatype="DETable",
                                  parameterType="Optional", direction="Output")

        return [p_roi, p_rasters, p_op, p_field, p_folder, p_table]

    def updateParameters(self, parameters):
        op = parameters[2].valueAsText or ""
        parameters[5].enabled = (op == "导出类别样本表")

    def _run(self, parameters, messages):
        roi_fc = self._require_fc(parameters, 0)
        raster_list = parameters[1].values or []
        if not raster_list:
            raster_list = [parameters[1].valueAsText]
        op = parameters[2].valueAsText or "按类别裁剪影像"
        class_field = parameters[3].valueAsText or C.ROI_CLASS_FIELD
        out_folder = parameters[4].valueAsText
        out_table = parameters[5].valueAsText

        if not os.path.isdir(out_folder):
            os.makedirs(out_folder)

        # 收集类别
        classes = {}
        with arcpy.da.SearchCursor(roi_fc, [class_field, "SHAPE@"]) as cur:
            for cname, shape in cur:
                if shape is None:
                    continue
                classes.setdefault(cname or "未分类", []).append(shape)

        C.msg("类别数：%d，影像数：%d" % (len(classes), len(raster_list)))

        if op == "导出类别样本表":
            if not out_table:
                out_table = os.path.join(out_folder, "ROI_ClassSamples")
            IO.create_table(out_table, [
                ("class_name", "TEXT", 64), ("roi_count", "LONG", 0),
                ("total_area_m2", "DOUBLE", 0), ("mean_area_m2", "DOUBLE", 0),
                ("raster", "TEXT", 254),
            ])
            with arcpy.da.InsertCursor(out_table, ["class_name", "roi_count",
                                                   "total_area_m2", "mean_area_m2",
                                                   "raster"]) as icur:
                for cname, shapes in classes.items():
                    areas = [s.area for s in shapes]
                    icur.insertRow([C.safe_text(cname, 64), len(shapes),
                                    float(sum(areas)), float(sum(areas) / len(areas)),
                                    C.safe_text("; ".join(str(r) for r in raster_list), 254)])
            C.msg("样本统计表已写入：%s" % out_table)
            return

        total = len(classes) * len(raster_list)
        done = 0
        with C.SteppedProgress("批量处理", total=total) as pg:
            for raster in raster_list:
                raster = raster if isinstance(raster, str) else raster.value
                info = C.raster_info(raster)
                base = os.path.splitext(os.path.basename(raster))[0]
                for cname, shapes in classes.items():
                    pg.step(done, "%s / %s" % (base, cname))
                    done += 1
                    safe_cls = "".join(ch for ch in str(cname) if ch not in '\\/:*?"<>|')

                    if op == "按类别生成掩膜":
                        mask = np.zeros((info["height"], info["width"]), dtype=bool)
                        meta = {"rows": info["height"], "cols": info["width"],
                                "xmin": info["xmin"], "ymin": info["ymin"],
                                "xmax": info["xmax"], "ymax": info["ymax"],
                                "cell_x": info["cell_x"], "cell_y": info["cell_y"]}
                        from roi_iotools import _fill_rings
                        for shape in shapes:
                            _fill_rings(IO._shape_rings(shape), mask, meta)
                        out_path = os.path.join(out_folder,
                                                "%s_%s_mask.tif" % (base, safe_cls))
                        IO.array_to_raster(mask.astype("uint8"), meta, out_path,
                                           nodata_value=0, dtype="uint8")
                        C.msg("掩膜：%s" % out_path)
                    else:
                        # 按类别裁剪：先按类别范围裁，再整幅写出多波段影像
                        xs0 = min(s.extent.XMin for s in shapes)
                        ys0 = min(s.extent.YMin for s in shapes)
                        xs1 = max(s.extent.XMax for s in shapes)
                        ys1 = max(s.extent.YMax for s in shapes)
                        img, meta = IO.read_bands(raster, list(range(info["band_count"])),
                                                  info, window=(xs0, ys0, xs1, ys1))
                        out_path = os.path.join(out_folder,
                                                "%s_%s.tif" % (base, safe_cls))
                        IO.array_to_multiband(img, meta, out_path, dtype="float32")
                        C.msg("裁剪：%s（%d×%d，%d 波段）" % (
                            out_path, meta["rows"], meta["cols"], img.shape[0]))

        C.msg("批量处理完成，共 %d 个产物。" % done)


# ==========================================================================
# T6 ROI 驱动 SAM 精修（实验性）
# ==========================================================================
class ToolSamRefine(_RoiToolBase):
    def __init__(self):
        super(ToolSamRefine, self).__init__()
        self.label = "ROI 驱动 SAM 精修"
        self.description = ""
        self.canRunInBackground = True

    def getParameterInfo(self):
        p_raster = arcpy.Parameter(displayName="输入影像", name="in_raster",
                                   datatype="DERasterDataset",
                                   parameterType="Required", direction="Input")
        p_roi = arcpy.Parameter(displayName="粗 ROI 要素类", name="roi_fc",
                                datatype="DEFeatureClass",
                                parameterType="Required", direction="Input")
        p_python = arcpy.Parameter(displayName="独立环境的 python.exe",
                                   name="env_python", datatype="DEFile",
                                   parameterType="Required", direction="Input")
        p_python.filter.list = ["exe"]
        p_worker = arcpy.Parameter(displayName="worker 脚本（sam_refine_worker.py）",
                                   name="worker_script", datatype="DEFile",
                                   parameterType="Required", direction="Input")
        p_worker.filter.list = ["py"]
        p_weights = arcpy.Parameter(displayName="SAM 权重文件（.pth / .pt）",
                                    name="weights", datatype="DEFile",
                                    parameterType="Required", direction="Input")
        p_weights.filter.list = ["pth", "pt"]
        p_mode = arcpy.Parameter(displayName="提示方式", name="prompt_mode",
                                 datatype="GPString",
                                 parameterType="Required", direction="Input")
        p_mode.filter.type = "ValueList"
        p_mode.filter.list = ["边界框", "中心点"]
        p_out = arcpy.Parameter(displayName="输出精修面要素类", name="out_fc",
                                datatype="DEFeatureClass",
                                parameterType="Required", direction="Output")
        p_timeout = arcpy.Parameter(displayName="单次调用超时（秒）", name="timeout",
                                    datatype="GPLong",
                                    parameterType="Optional", direction="Input")
        p_timeout.value = 900
        return [p_raster, p_roi, p_python, p_worker, p_weights,
                p_mode, p_out, p_timeout]

    def updateMessages(self, parameters):
        for idx, name in ((2, "python.exe"), (3, "worker 脚本"), (4, "权重文件")):
            if parameters[idx].value and not os.path.exists(parameters[idx].valueAsText):
                parameters[idx].setErrorMessage("%s 不存在。" % name)

    def _run(self, parameters, messages):
        raster = self._require_raster(parameters, 0)
        roi_fc = self._require_fc(parameters, 1)
        env_python = parameters[2].valueAsText
        worker = parameters[3].valueAsText
        weights = parameters[4].valueAsText
        prompt_mode = parameters[5].valueAsText or "边界框"
        out_fc = parameters[6].valueAsText
        timeout = int(parameters[7].value) if parameters[7].value else 900

        for pth, label in ((env_python, "python.exe"), (worker, "worker 脚本"),
                           (weights, "权重文件")):
            if not os.path.exists(pth):
                raise RuntimeError("%s 不存在：%s" % (label, pth))

        info = C.raster_info(raster)
        work_dir = os.path.dirname(out_fc) if os.path.dirname(out_fc) else os.getcwd()
        job_path = os.path.join(work_dir, "_sam_job.json")
        res_path = os.path.join(work_dir, "_sam_result.json")
        mask_dir = os.path.join(work_dir, "_sam_masks")
        if not os.path.isdir(mask_dir):
            os.makedirs(mask_dir)

        # ---- 在主进程侧把几何转成“像素坐标提示” ----
        # 这样 worker 完全不需要 arcpy，只依赖 rasterio + torch，进程边界最干净。
        class_field = C.ROI_CLASS_FIELD
        fields = [f.name for f in arcpy.ListFields(roi_fc)]
        has_class = class_field in fields

        prompts = []
        meta_full = {
            "xmin": info["xmin"], "ymax": info["ymax"],
            "cell_x": info["cell_x"], "cell_y": info["cell_y"],
            "rows": info["height"], "cols": info["width"],
        }
        cursor_fields = ["OID@", "SHAPE@"] + ([class_field] if has_class else [])
        with arcpy.da.SearchCursor(roi_fc, cursor_fields) as cur:
            for row in cur:
                oid, shape = row[0], row[1]
                cname = row[2] if has_class and len(row) > 2 else "精修"
                if shape is None:
                    continue
                ext = shape.extent
                rc0 = IO.rc_of_point(ext.XMin, ext.YMax, meta_full)
                rc1 = IO.rc_of_point(ext.XMax, ext.YMin, meta_full)
                if rc0 is None or rc1 is None:
                    continue
                r0, c0 = rc0
                r1, c1 = rc1
                if r1 <= r0 or c1 <= c0:
                    continue
                prompts.append({
                    "id": int(oid),
                    "class_name": C.safe_text(cname, 64),
                    "box": [c0, r0, c1, r1],           # 像素坐标 x0,y0,x1,y1
                    "point": [(c0 + c1) // 2, (r0 + r1) // 2],
                    "mask_path": os.path.join(mask_dir, "mask_%d.tif" % int(oid)),
                })

        if not prompts:
            raise RuntimeError("ROI 要素类里没有可用要素，无法生成提示。")
        C.msg("生成 %d 个提示（%s）。" % (len(prompts), prompt_mode))

        job = {
            "raster": os.path.abspath(raster),
            "weights": os.path.abspath(weights),
            "prompt_mode": prompt_mode,
            "bands": [1, 2, 3],
            "prompts": prompts,
            "result_json": os.path.abspath(res_path),
        }
        with open(job_path, "w", encoding="utf-8") as fh:
            json.dump(job, fh, ensure_ascii=False, indent=2)

        C.msg("启动外部进程：%s" % env_python)
        C.msg("任务文件：%s" % job_path)

        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"       # 否则中文输出在 Windows 下会乱码

        proc = subprocess.run(
            [env_python, worker, job_path],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, timeout=timeout)

        for line in (proc.stdout or "").splitlines():
            C.msg("[worker] " + line)
        for line in (proc.stderr or "").splitlines():
            C.warn("[worker] " + line)

        if proc.returncode != 0:
            raise RuntimeError("worker 退出码 %d，请检查上面的错误输出。" % proc.returncode)

        if not os.path.exists(res_path):
            raise RuntimeError("worker 未生成结果文件：%s" % res_path)

        with open(res_path, "r", encoding="utf-8") as fh:
            result = json.load(fh)

        if result.get("status") != "ok":
            raise RuntimeError("worker 报告失败：%s" % result.get("error"))

        mask_rasters = result.get("masks", [])
        C.msg("收到 %d 个精修掩膜。" % len(mask_rasters))

        IO.create_roi_fc(out_fc, info["sr"], overwrite=True)
        inserted = 0
        for item in mask_rasters:
            ras_path = item["mask"]
            if not arcpy.Exists(ras_path):
                C.warn("掩膜不存在，跳过：%s" % ras_path)
                continue
            poly = C.mem_name("sam_poly")
            arcpy.conversion.RasterToPolygon(ras_path, poly, "SIMPLIFY", "VALUE",
                                             "SINGLE_OUTER_PART")
            inserted += IO.append_polygons_as_roi(
                out_fc, poly, item.get("class_name", "精修"), 1, "SAM精修", raster,
                note="prompt=%s score=%s" % (prompt_mode, item.get("score")))
        IO.calculate_area(out_fc)
        IO.fill_pixel_count(out_fc, raster)
        C.msg("精修完成，写入 %d 个面：%s" % (inserted, out_fc))
