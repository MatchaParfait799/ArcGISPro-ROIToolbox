# -*- coding: utf-8 -*-
"""
roi_iotools.py —— ArcGIS I/O 层（依赖 arcpy）
把“与 ArcGIS 打交道”的所有细节集中在这里，算法层（roi_algo）保持纯净。
这样分层的好处：算法可以脱离 ArcGIS 单测，I/O 出问题只查这一个文件。

"""
import json
import os

import numpy as np

import arcpy

import roi_common as C


# ==========================================================================
# 一、ROI 要素类结构
# ==========================================================================
def create_roi_fc(path, spatial_reference, overwrite=False):
    """
    创建标准结构的 ROI 面要素类。

    参数：
        path               要素类完整路径（.gdb 内的要素类或独立 shp）
        spatial_reference  空间参考对象；传 None 则创建无坐标系要素类
        overwrite          True 时覆盖已存在要素类
    返回：
        要素类路径
    """
    parent = os.path.dirname(path)
    is_mem = C.is_memory_path(path)
    if parent and not is_mem and not C.is_geodatabase_path(path) and not os.path.isdir(parent):
        os.makedirs(parent)

    if arcpy.Exists(path):
        if overwrite:
            arcpy.management.Delete(path)
        else:
            ensure_roi_schema(path)
            return path

    arcpy.management.CreateFeatureclass(
        out_path=parent,
        out_name=os.path.basename(path),
        geometry_type="POLYGON",
        spatial_reference=spatial_reference,
        has_m="DISABLED",
        has_z="DISABLED",
    )

    for fname, ftype, flen, _desc in C.ROI_FIELDS:
        if ftype == "TEXT":
            arcpy.management.AddField(path, fname, "TEXT", field_length=flen)
        else:
            arcpy.management.AddField(path, fname, ftype)

    if is_mem:
        # memory 工作空间不支持空间索引（ERROR 000664），跳过；数据在关闭工程后即释放
        C.msg("输出位于内存工作空间（memory），已跳过空间索引。")
    else:
        try:
            arcpy.management.AddSpatialIndex(path)
        except Exception as exc:
            # 某些虚拟/只读工作空间不支持索引，不应因此让整个工具失败
            C.warn("添加空间索引失败（不影响结果）：%s" % exc)
    return path


def ensure_roi_schema(fc):
    """
    补齐缺失字段。用户手建的要素类往往缺 roi_id / area_m2 等字段，
    所有写库工具调用前都走这里，避免“字段不存在”报错。
    返回新增的字段名列表。
    """
    existing = {f.name.lower() for f in arcpy.ListFields(fc)}
    added = []
    for fname, ftype, flen, _desc in C.ROI_FIELDS:
        if fname.lower() in existing:
            continue
        if ftype == "TEXT":
            arcpy.management.AddField(fc, fname, "TEXT", field_length=flen)
        else:
            arcpy.management.AddField(fc, fname, ftype)
        added.append(fname)
    return added


def next_roi_id(fc):
    """取当前最大 roi_id + 1，保证序号连续且不重复。"""
    max_id = 0
    if arcpy.Exists(fc):
        try:
            with arcpy.da.SearchCursor(fc, [C.ROI_ID_FIELD]) as cur:
                for (v,) in cur:
                    if v is not None and int(v) > max_id:
                        max_id = int(v)
        except Exception:
            pass
    return max_id + 1


def spatial_reference_of(fc):
    """读取要素类空间参考，用于校验与 ROI 要素类是否一致。"""
    try:
        return arcpy.Describe(fc).spatialReference
    except Exception:
        return None


# ==========================================================================
# 二、栅格读取
# ==========================================================================
def band_objects(raster_path):
    """返回各波段的 Raster 对象列表，下标从 0 开始。"""
    r = arcpy.Raster(raster_path)
    try:
        bands = r.getRasterBands()
    except Exception:
        bands = []
    if not bands:
        bands = [r]
    return bands


def parse_band_list(text, band_count):
    """
    解析用户输入的波段列表，如 "1 2 3" / "1,2,3" / "2-4"。
    返回从 0 开始的下标列表；越界或空则退回全部波段。
    """
    if text is None or str(text).strip() == "":
        return list(range(band_count))

    indices = []
    # 统一分隔符：用户可能写 "1 2 3"、"1,2,3"、"1；2；3" 甚至混用
    normalized = str(text)
    for sep in (";", "；", "，", " ", "\t", "、"):
        normalized = normalized.replace(sep, ",")
    for token in normalized.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            lo, hi = token.split("-", 1)
            if lo.strip().isdigit() and hi.strip().isdigit():
                indices.extend(range(int(lo) - 1, int(hi)))
        elif token.replace(" ", "").isdigit():
            indices.append(int(token) - 1)

    indices = [i for i in indices if 0 <= i < band_count]
    if not indices:
        return list(range(band_count))
    return sorted(set(indices))


def read_bands(raster_path, band_indices, info=None, window=None):
    """
    读取指定波段为 float64 数组，无效值统一转为 nan。

    参数：
        raster_path   栅格路径
        band_indices   从 0 开始的波段下标列表
        info           roi_common.raster_info() 的结果，可传入以避免重复读取
        window         可选，(xmin, ymin, xmax, ymax) 地图坐标；None 表示整幅
    返回：
        (img, meta)
        img  : (len(band_indices), rows, cols) float64，行 0 为最北行
        meta : dict，含 rows/cols/xmin/ymin/cell_x/cell_y/sr 描述窗口位置
    """
    info = info or C.raster_info(raster_path)
    bands = band_objects(raster_path)

    if window is None:
        r0, r1 = 0, info["height"]
        c0, c1 = 0, info["width"]
    else:
        r0, r1, c0, c1 = window_to_rc(window, info)

    n_rows, n_cols = r1 - r0, c1 - c0
    llc_x = info["xmin"] + c0 * info["cell_x"]
    # 行 0 是最北行，因此窗口下边界 = 总行数减去“底边行号”
    llc_y = info["ymin"] + (info["height"] - r1) * info["cell_y"]
    llc = arcpy.Point(llc_x, llc_y)

    stack = np.empty((len(band_indices), n_rows, n_cols), dtype=np.float64)
    nodata = info.get("nodata")
    for k, bidx in enumerate(band_indices):
        band = bands[bidx]
        # 注意：不能给 nodata_to_value 传 NaN —— 整型栅格会直接抛
        # "参数 nodata_to_value: 整型类型不支持 NaN"，因此先读原始值再手工置 NaN
        if n_rows == info["height"] and n_cols == info["width"]:
            arr = arcpy.RasterToNumPyArray(band)
        else:
            arr = arcpy.RasterToNumPyArray(band, llc, n_cols, n_rows)
        arr = np.asarray(arr, dtype=np.float64)
        if arr.ndim == 3:                 # 部分情况下单波段也会返回 (1, r, c)
            arr = arr[0]
        if nodata is not None:
            try:
                nd = float(nodata)
                arr[arr == nd] = np.nan       # nan != nan，本身不会误伤有效值
            except (TypeError, ValueError):
                pass
        stack[k] = arr

    meta = {
        "rows": n_rows, "cols": n_cols,
        "xmin": llc_x, "ymin": llc_y,
        "xmax": llc_x + n_cols * info["cell_x"],
        "ymax": llc_y + n_rows * info["cell_y"],
        "cell_x": info["cell_x"], "cell_y": info["cell_y"],
        "sr": info["sr"],
        "r0": r0, "c0": c0,
        "full_rows": info["height"], "full_cols": info["width"],
    }
    return stack, meta


def read_mask_window(mask_path, meta):
    """
    按给定窗口的几何读取一张掩膜栅格，返回 (rows, cols) bool：
    **非 0 且非 NoData 视为 True（允许）**，0/NoData/nan 为 False。

    要求掩膜与影像同网格（同坐标系、同像元大小、同范围对齐），
    调用方应先自行校验；这里严格按窗口坐标读取，不做重采样。
    """
    band = arcpy.Raster(mask_path)
    llc = arcpy.Point(meta["xmin"], meta["ymin"])
    arr = arcpy.RasterToNumPyArray(band, llc, int(meta["cols"]), int(meta["rows"]))
    arr = np.asarray(arr, dtype=np.float64)
    if arr.ndim == 3:
        arr = arr[0]
    allowed = np.isfinite(arr) & (arr != 0)
    nd = band.noDataValue
    if nd is not None:
        try:
            allowed &= arr != float(nd)
        except (TypeError, ValueError):
            pass
    return allowed


def window_to_rc(window, info):
    """地图坐标范围 -> 行列下标 (r0, r1, c0, c1)，行从最北开始，右开区间。"""
    xmin, ymin, xmax, ymax = window
    c0 = int(np.floor((xmin - info["xmin"]) / info["cell_x"]))
    c1 = int(np.ceil((xmax - info["xmin"]) / info["cell_x"]))
    r0 = int(np.floor((info["ymax"] - ymax) / info["cell_y"]))
    r1 = int(np.ceil((info["ymax"] - ymin) / info["cell_y"]))
    c0 = max(c0, 0)
    r0 = max(r0, 0)
    c1 = min(c1, info["width"])
    r1 = min(r1, info["height"])
    return r0, r1, c0, c1


def geometry_window(geom, info, pad_pixels=8):
    """
    要素几何范围 -> 读取窗口（外扩 pad_pixels 个像元）。
    外扩的意义：ROI 边界上的像元可能因半格偏移被切掉，留一点余量更稳。
    """
    ext = geom.extent
    pad_x = pad_pixels * info["cell_x"]
    pad_y = pad_pixels * info["cell_y"]
    return (ext.XMin - pad_x, ext.YMin - pad_y, ext.XMax + pad_x, ext.YMax + pad_y)


def rc_of_point(x, y, meta):
    """
    地图坐标 -> 窗口内的 (row, col)。行 0 是最北行。
    超出窗口时返回 None。
    """
    col = int(np.floor((x - meta["xmin"]) / meta["cell_x"]))
    row = int(np.floor((meta["ymax"] - y) / meta["cell_y"]))
    if 0 <= row < meta["rows"] and 0 <= col < meta["cols"]:
        return row, col
    return None


# ==========================================================================
# 三、栅格写出与矢量化
# ==========================================================================
def array_to_raster(arr, meta, out_path, nodata_value=0, dtype="uint8"):
    """
    把数组写回带地理参考的栅格。

    注意：arr 的行 0 必须是**最北行**，下边界用 meta 的 ymin。
    nodata_value 默认 0 —— 对二值掩膜极其关键：把背景 0 设为 NoData 后，
    RasterToPolygon 只会为前景生成面，否则会产生一张覆盖全图的巨大背景面。
    """
    out_dir = os.path.dirname(out_path)
    if out_dir and not os.path.isdir(out_dir) and not C.is_geodatabase_path(out_path):
        os.makedirs(out_dir)

    data = np.asarray(arr)
    ras = arcpy.NumPyArrayToRaster(
        data.astype(dtype),
        arcpy.Point(meta["xmin"], meta["ymin"]),
        meta["cell_x"], meta["cell_y"],
        nodata_value if nodata_value is not None else None,
    )
    ras.save(out_path)
    if meta.get("sr") is not None and not meta["sr"].name == "Unknown":
        try:
            arcpy.management.DefineProjection(out_path, meta["sr"])
        except Exception:
            pass
    del ras
    return out_path


def array_to_multiband(arr, meta, out_path, dtype="float32"):
    """
    多波段数组 -> 单个多波段栅格。

    """
    arr = np.asarray(arr)
    if arr.ndim == 2:
        return array_to_raster(arr, meta, out_path, nodata_value=None, dtype=dtype)

    out_dir = os.path.dirname(out_path)
    if out_dir and not os.path.isdir(out_dir) and not C.is_geodatabase_path(out_path):
        os.makedirs(out_dir)

    scratch = os.path.dirname(out_path) or os.getcwd()
    band_paths = []
    for i in range(arr.shape[0]):
        bp = os.path.join(scratch, "_tmp_b%d_%d.tif" % (i, id(arr) % 100000))
        array_to_raster(arr[i], meta, bp, nodata_value=None, dtype=dtype)
        band_paths.append(bp)

    arcpy.management.CompositeBands(band_paths, out_path)
    if meta.get("sr") is not None and meta["sr"].name != "Unknown":
        try:
            arcpy.management.DefineProjection(out_path, meta["sr"])
        except Exception:
            pass
    for bp in band_paths:
        try:
            arcpy.management.Delete(bp)
        except Exception:
            pass
    return out_path


def mask_to_polygons(mask, meta, out_fc, simplify=False, min_area=0.0):
    """
    二值掩膜 -> 面要素类。

    输入 -> 处理 -> 输出：
        输入：mask（bool，行 0 最北）、meta（窗口地理参考）
        处理：uint8 栅格（0 设为 NoData） -> RasterToPolygon -> 可选的碎屑删除
        输出：out_fc（面要素类）

    两个关键参数：
        simplify  False 表示保留像元级的锯齿边界，面积与像元数严格自洽；
                  True 会走边界简化，面积会有 1%~7% 的偏差，仅用于出图好看。
        min_area  删除面积小于该值（平方地图单位）的多边形。

    """
    tmp_ras = C.mem_name("mask_ras")
    array_to_raster(mask.astype("uint8"), meta, tmp_ras, nodata_value=0, dtype="uint8")

    if arcpy.Exists(out_fc):
        arcpy.management.Delete(out_fc)
    arcpy.conversion.RasterToPolygon(
        in_raster=tmp_ras,
        out_polygon_features=out_fc,
        simplify="SIMPLIFY" if simplify else "NO_SIMPLIFY",
        raster_field="VALUE",
        create_multipart_features="SINGLE_OUTER_PART",
    )
    arcpy.management.Delete(tmp_ras)

    if min_area and min_area > 0:
        drop_small_polygons(out_fc, min_area)
    return out_fc


def drop_small_polygons(fc, min_area):
    """
    删除面积小于阈值的多边形，返回删除数量。
    直接遍历并 DeleteRow 而不是“新建要素类再追加”。
    """
    removed = 0
    with arcpy.da.UpdateCursor(fc, ["SHAPE@AREA"]) as cur:
        for row in cur:
            if row[0] is None or float(row[0]) < float(min_area):
                cur.deleteRow()
                removed += 1
    return removed


def _shape_rings(shape):
    """
    把面要素拆成环列表，每个环是 [(x, y), ...]；**外环与内环（孔洞）都返回**。
    先尝试解析 shape.JSON（包含 curveRings），失败则退回 getPart。
    """
    rings = []
    try:
        data = json.loads(shape.JSON)
        raw = data.get("rings") or []
        for ring in raw:
            pts = []
            for p in ring:
                if p is None:
                    continue
                try:
                    pts.append((float(p[0]), float(p[1])))
                except (TypeError, IndexError):
                    continue
            if len(pts) >= 3:
                rings.append(pts)
    except Exception:
        rings = []
    if rings:
        return rings

    # 回退路径：仅有 curveRings（带弧段几何）或 shape.JSON 不可用时走 getPart。
    try:
        n_parts = shape.partCount
    except Exception:
        return rings
    for i in range(n_parts):
        part = shape.getPart(i)
        if part is None or not hasattr(part, "__iter__"):
            # 点几何的 getPart 返回单个 Point（不可迭代），此处不处理
            continue
        current = []
        for pt in part:
            if pt is None:
                if len(current) >= 3:
                    rings.append(current)
                current = []
                continue
            current.append((float(pt.X), float(pt.Y)))
        if len(current) >= 3:
            rings.append(current)
    return rings


def _fill_rings(rings, mask, meta):
    """
    扫描线法栅格化多边形（处理内环/孔洞）。

    算法：
        对每个像元行取行中心的 y，求它与多边形各边的交点 x，排序后成对填充。
        交点为奇数个时落在多边形内部，偶奇规则天然支持带孔洞的面。
    """
    if not rings:
        return mask
    x0 = meta["xmin"]
    ymax = meta["ymax"]
    cx = meta["cell_x"]
    cy = meta["cell_y"]
    n_rows, n_cols = mask.shape

    all_y = [p[1] for ring in rings for p in ring]
    r_lo = int(np.floor((ymax - max(all_y)) / cy))
    r_hi = int(np.ceil((ymax - min(all_y)) / cy))
    r_lo = max(r_lo, 0)
    r_hi = min(r_hi, n_rows - 1)

    for r in range(r_lo, r_hi + 1):
        yc = ymax - (r + 0.5) * cy
        xs = []
        for ring in rings:
            n = len(ring)
            for k in range(n):
                x1, y1 = ring[k]
                x2, y2 = ring[(k + 1) % n]
                if y1 == y2:
                    continue                      # 水平边不产生交点
                if (y1 <= yc < y2) or (y2 <= yc < y1):
                    t = (yc - y1) / (y2 - y1)
                    xs.append(x1 + t * (x2 - x1))
        if len(xs) < 2:
            continue
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            c0 = int(np.ceil((xs[i] - x0) / cx - 0.5))
            c1 = int(np.floor((xs[i + 1] - x0) / cx - 0.5))
            c0 = max(c0, 0)
            c1 = min(c1, n_cols - 1)
            if c1 >= c0:
                mask[r, c0:c1 + 1] = True
    return mask


def rasterize_geometry(shape, meta, buffer_pixels=0):
    """
    把**单个**几何对象栅格化成布尔掩膜。

    参数：
        shape           arcpy 几何对象（Point / Multipoint / Polygon）
        meta            窗口地理参考（rows/cols/xmin/ymax/cell_x/cell_y）
        buffer_pixels   仅对点有效，缓冲半径（像元）
    返回：
        (rows, cols) bool 掩膜，行 0 为最北行
    """
    mask = np.zeros((meta["rows"], meta["cols"]), dtype=bool)
    if shape is None:
        return mask

    gtype = str(getattr(shape, "type", "")).lower()
    if gtype in ("point", "multipoint"):
        pts = []
        if gtype == "point":
            fp = shape.firstPoint
            if fp is not None:
                pts.append((float(fp.X), float(fp.Y)))
        else:
            for i in range(shape.partCount):
                part = shape.getPart(i)
                if part is None or not hasattr(part, "__iter__"):
                    continue
                for pt in part:
                    if pt is not None:
                        pts.append((float(pt.X), float(pt.Y)))

        buf = max(int(buffer_pixels), 0)
        for (x, y) in pts:
            rc = rc_of_point(x, y, meta)
            if rc is None:
                continue
            row, col = rc
            r0 = max(row - buf, 0)
            r1 = min(row + buf + 1, meta["rows"])
            c0 = max(col - buf, 0)
            c1 = min(col + buf + 1, meta["cols"])
            mask[r0:r1, c0:c1] = True
    else:
        _fill_rings(_shape_rings(shape), mask, meta)
    return mask


def rasterize_features(features, template_info, buffer_pixels=1, meta=None):
    """
    把点/面要素栅格化成布尔掩膜。

    参数：
        features        点或多边形要素类 / 图层
        template_info   roi_common.raster_info() 的结果（提供像元大小与范围）
        buffer_pixels   点要素的缓冲半径（像元）。用户在地图上"点一下"得到的是
                        单个坐标，必须扩成一小块才能当种子用，默认 1 -> 3×3
        meta            可选，指定输出掩膜对应哪一块窗口；None 表示整幅影像

    返回：
        (rows, cols) 的 bool 掩膜，行 0 为最北行
    """
    meta = meta or {
        "rows": template_info["height"], "cols": template_info["width"],
        "xmin": template_info["xmin"], "ymin": template_info["ymin"],
        "xmax": template_info["xmax"], "ymax": template_info["ymax"],
        "cell_x": template_info["cell_x"], "cell_y": template_info["cell_y"],
    }
    mask = np.zeros((meta["rows"], meta["cols"]), dtype=bool)

    shape_type = arcpy.Describe(features).shapeType
    n_pts = 0

    if shape_type in ("Point", "Multipoint"):
        buf = max(int(buffer_pixels), 0)
        with arcpy.da.SearchCursor(features, ["SHAPE@XY"]) as cur:
            for (xy,) in cur:
                if xy is None:
                    continue
                rc = rc_of_point(xy[0], xy[1], meta)
                if rc is None:
                    continue
                row, col = rc
                r0 = max(row - buf, 0)
                r1 = min(row + buf + 1, meta["rows"])
                c0 = max(col - buf, 0)
                c1 = min(col + buf + 1, meta["cols"])
                mask[r0:r1, c0:c1] = True
                n_pts += 1
    else:
        with arcpy.da.SearchCursor(features, ["SHAPE@"]) as cur:
            for (shape,) in cur:
                if shape is None:
                    continue
                rings = _shape_rings(shape)
                _fill_rings(rings, mask, meta)
                n_pts += 1

    return mask


# ==========================================================================
# 四、把矢量结果写进 ROI 要素类
# ==========================================================================
def append_polygons_as_roi(roi_fc, polygon_fc, class_name, class_value,
                           method, src_raster, note="", next_id=None):
    """
    把临时面要素类中的每个面写成一条 ROI 记录。

    返回：写入的 ROI 记录数。
    """
    ensure_roi_schema(roi_fc)
    fields = [C.ROI_ID_FIELD, C.ROI_CLASS_FIELD, C.ROI_VALUE_FIELD, "method",
              "src_raster", C.ROI_AREA_FIELD, C.ROI_COUNT_FIELD, "created_at",
              "note", "SHAPE@"]

    cell_area = None
    if src_raster:
        try:
            info = C.raster_info(src_raster)
            cell_area = info["cell_x"] * info["cell_y"]
        except Exception:
            cell_area = None

    roi_id = next_id if next_id is not None else next_roi_id(roi_fc)
    stamp = C.now_str()
    inserted = 0

    with arcpy.da.InsertCursor(roi_fc, fields) as icur:
        with arcpy.da.SearchCursor(polygon_fc, ["SHAPE@"]) as scur:
            for (shape,) in scur:
                if shape is None:
                    continue
                area = float(shape.area)
                count = int(round(area / cell_area)) if cell_area else None
                icur.insertRow([
                    roi_id, C.safe_text(class_name, 64), int(class_value),
                    C.safe_text(method, 32), C.safe_text(src_raster, 254),
                    area, count, stamp, C.safe_text(note, 254), shape,
                ])
                roi_id += 1
                inserted += 1
    return inserted


def calculate_area(fc, area_field=C.ROI_AREA_FIELD, count_field=C.ROI_COUNT_FIELD):
    """
    计算面积并回填像元数。

    坐标系的处理：
        投影坐标系 -> 用 AREA，单位取平方米
        地理坐标系 -> 用 AREA_GEODESIC（测地面积，单位为平方米）。
    """
    sr = spatial_reference_of(fc)
    is_geographic = (sr is not None and sr.type == "Geographic")

    arcpy.management.CalculateGeometryAttributes(
        in_features=fc,
        geometry_property=[[area_field, "AREA_GEODESIC" if is_geographic else "AREA"]],
        area_unit="SQUARE_METERS",
        coordinate_system="" if is_geographic else None,
    )
    return "AREA_GEODESIC" if is_geographic else "AREA"


def fill_pixel_count(fc, raster_path):
    """按面积 / 单像元面积 回填像元数，避免再跑一次分区统计。"""
    try:
        info = C.raster_info(raster_path)
        cell_area = info["cell_x"] * info["cell_y"]
    except Exception:
        return 0
    n = 0
    with arcpy.da.UpdateCursor(fc, [C.ROI_AREA_FIELD, C.ROI_COUNT_FIELD]) as cur:
        for area, _cnt in cur:
            if area is None:
                continue
            cur.updateRow([area, int(round(float(area) / cell_area))])
            n += 1
    return n


# ==========================================================================
# 五、要素类字段统计
# ==========================================================================
def field_statistics(fc, statistics_fields, case_field=None, out_table=None):
    """
    调用地理处理工具 Statistics，对要素类字段做分组统计。

    """
    if out_table is None:
        out_table = C.mem_name("roi_field_stats")
    elif arcpy.Exists(out_table):
        arcpy.management.Delete(out_table)

    expanded = []
    for item in statistics_fields:
        field_name = item[0]
        for stat in str(item[1]).split(";"):
            stat = stat.strip().upper()
            if stat:
                expanded.append([field_name, stat])

    arcpy.analysis.Statistics(
        in_table=fc,
        out_table=out_table,
        statistics_fields=expanded,
        case_field=case_field if case_field else None,
    )
    return out_table


def table_to_records(table):
    """把任意表读成 [{字段: 值}] 列表，便于写报告或二次计算。"""
    fields = [f.name for f in arcpy.ListFields(table)
              if f.type not in ("Geometry", "Blob", "Raster")]
    rows = []
    with arcpy.da.SearchCursor(table, fields) as cur:
        for values in cur:
            rows.append(dict(zip(fields, values)))
    return rows


def create_table(path, columns):
    """
    创建空表。columns 为 [(字段名, 类型, 长度)]。
    用于输出统计表与可分性表，保证字段结构固定、可被后续工具复用。
    """
    ws = os.path.dirname(path)
    name = os.path.basename(path)
    if arcpy.Exists(path):
        arcpy.management.Delete(path)
    arcpy.management.CreateTable(ws, name)
    for fname, ftype, flen in columns:
        if ftype == "TEXT":
            arcpy.management.AddField(path, fname, "TEXT", field_length=flen)
        else:
            arcpy.management.AddField(path, fname, ftype)
    return path
