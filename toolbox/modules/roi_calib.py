# -*- coding: utf-8 -*-
"""
roi_calib.py —— 辐射定标识别（判断“指数计算前要不要把 DN 换成反射率”）


判定策略
    1. 优先读 TIFF 元数据标签：
         REFLECTANCE_MULT / REFLECTANCE_ADD  → Landsat 等产品级定标系数
         BOA_ADD_OFFSET / QUANTIFICATION_VALUE → Sentinel-2 L2A
    2. 读不到标签时，只做保守推断，且明确标注“低置信”并在需要时给出警告：
         - 浮点且数值落在反射率量级           → 已是反射率，无需换算
         - UInt8                              → 按原值计算（8 位产品无偏移信息）
         - UInt16 且数值 <= 10000 量级        → 推测为 ×10000 反射率（无偏移），无需换算
         - UInt16 且数值明显偏大（疑似 DN）    → 不自动换算！给出警告与手动参数建议
    3. 任何“按推断走”的结论都会在工具消息里写明来源与置信度，用户可在工具 3 中覆盖。

该模块只依赖 numpy 与 GDAL（Pro 环境自带 osgeo）；GDAL 不可用时退回“unknown”。
"""
import os

import numpy as np

_CACHE = {}


def _norm_key(text):
    return str(text or "").strip().upper()


def _md_get(md, key):
    """在 GDAL metadata 字典里按“忽略大小写”取键值。"""
    if not md:
        return None
    want = _norm_key(key)
    for k, v in md.items():
        if _norm_key(k) == want:
            return v
    return None


def _md_get_prefix(md, prefix):
    """取第一个以 prefix 开头的键值（兼容 REFLECTANCE_MULT_BAND_1 这类按波段的写法）。"""
    if not md:
        return None
    p = _norm_key(prefix)
    for k, v in md.items():
        if _norm_key(k).startswith(p):
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def _to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _empty_result(status, reason_lines, warning=None, product="", source="none"):
    return {
        "status": status, "apply": False, "gain": 1.0, "offset": 0.0,
        "product": product, "source": source, "confidence": "none",
        "lines": list(reason_lines), "warning": warning,
    }


def detect_calibration(raster_path):
    """
    检测栅格是否需要辐射定标，返回 dict：

        status      结论代码：
                    needs_conversion        有把握：需换算（带偏移的定标）
                    no_offset               有把握：偏移为 0，指数无需换算
                    already_reflectance     浮点小值，判定已是反射率
                    assumed_no_conversion   低置信推断：推测无需换算
                    suspected_dn            低置信：疑似 DN 但无标签，不自动换算
                    unknown                 无法判断
        apply       工具 3 自动模式是否应执行换算（bool）
        gain/offset 换算系数：ρ = DN × gain + offset（即使不自动换算也会给出供手动填写）
        product     元数据里的产品号（若有）
        source      metadata / heuristic / none
        confidence  high / low / none
        lines       给消息窗口/报告的中文说明行
        warning     需要提醒用户的警告（无则 None）
    """
    try:
        ap = os.path.abspath(raster_path)
        st = os.stat(ap)
        key = (ap, st.st_mtime_ns, st.st_size)
        if key in _CACHE:
            return _CACHE[key]
    except Exception:
        key = None

    result = _detect(raster_path)
    if key is not None:
        _CACHE[key] = result
    return result


def _detect(raster_path):
    try:
        from osgeo import gdal
    except Exception:
        return _empty_result("unknown", [
            "辐射定标检测：当前环境无 GDAL 绑定（osgeo），无法读取消定标标签。",
            "结论：不自动换算，按原始 DN 计算指数；如数据为 Landsat C2 L2 等产品，请在工具 3 手动指定增益/偏置。",
        ], warning="无法读取定标元数据，若为带偏移的 L2 产品请手动指定定标系数。")

    try:
        ds = gdal.Open(raster_path)
        if ds is None:
            return _empty_result("unknown", [
                "辐射定标检测：GDAL 无法打开该文件，跳过定标检测。"])
    except Exception as exc:
        return _empty_result("unknown", [
            "辐射定标检测：读取文件元数据失败（%s），跳过定标检测。" % exc])

    try:
        w, h, nb = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
        md = ds.GetMetadata() or {}
        band_mds = []
        for i in range(1, nb + 1):
            band_mds.append(ds.GetRasterBand(i).GetMetadata() or {})

        product = _md_get(md, "PRODUCT_ID") or ""
        if not product:
            for bm in band_mds:
                product = _md_get(bm, "PRODUCT_ID") or ""
                if product:
                    break

        # ---- 1) 产品级定标标签：REFLECTANCE_MULT / REFLECTANCE_ADD ----
        mult = _to_float(_md_get(md, "REFLECTANCE_MULT"))
        add = _to_float(_md_get(md, "REFLECTANCE_ADD"))
        if mult is None:
            mult = _md_get_prefix(md, "REFLECTANCE_MULT")
        if add is None:
            add = _md_get_prefix(md, "REFLECTANCE_ADD")
        if mult is None or add is None:
            for bm in band_mds[:3]:
                if mult is None:
                    mult = _to_float(_md_get(bm, "REFLECTANCE_MULT")) or _md_get_prefix(bm, "REFLECTANCE_MULT")
                if add is None:
                    add = _to_float(_md_get(bm, "REFLECTANCE_ADD"))
                    if add is None:
                        add = _md_get_prefix(bm, "REFLECTANCE_ADD")
                if mult is not None and add is not None:
                    break

        dtype_name = gdal.GetDataTypeName(ds.GetRasterBand(1).DataType).upper()
        is_float = dtype_name.startswith(("FLOAT", "CFLOAT"))
        is_u8 = dtype_name in ("BYTE", "UINT8")

        # 统计少量抽样像元（降采样到最多 256×256），只用于量级判断
        bw = min(w, 256)
        bh = min(h, 256)
        arr = None
        stats = None
        try:
            arr = ds.ReadAsArray(buf_xsize=bw, buf_ysize=bh)
            if arr.ndim == 2:
                arr = arr[None, :, :]
            valid_all = []
            for i in range(min(nb, arr.shape[0])):
                band = arr[i].astype(np.float64)
                nd = ds.GetRasterBand(i + 1).GetNoDataValue()
                ok = np.isfinite(band)
                if nd is not None and np.isfinite(nd):
                    ok &= band != nd
                valid_all.append(band[ok])
            allv = np.concatenate(valid_all) if valid_all else np.array([], dtype=np.float64)
            if allv.size:
                stats = {
                    "vmin": float(allv.min()), "vmax": float(allv.max()),
                    "p01": float(np.percentile(allv, 1)),
                    "p50": float(np.percentile(allv, 50)),
                    "p99": float(np.percentile(allv, 99)),
                    "mean": float(allv.mean()),
                }
        except Exception:
            stats = None

        # ---- 2) 浮点且数值为反射率量级：优先判为已定标 ----
        if is_float and stats is not None and -0.6 <= stats["p01"] and stats["vmax"] <= 2.0:
            return {
                "status": "already_reflectance", "apply": False,
                "gain": 1.0, "offset": 0.0, "product": product,
                "source": "heuristic", "confidence": "high",
                "lines": [
                    "辐射定标检测：浮点数据，数值范围 [%.3g, %.3g] 位于反射率量级，判定为已定标反射率。"
                    % (stats["vmin"], stats["vmax"]),
                    "结论：指数无需换算。",
                ],
                "warning": None,
            }

        # ---- 3) 产品级定标标签 ----
        if mult is not None and add is not None:
            src_desc = "元数据标签 REFLECTANCE_MULT/REFLECTANCE_ADD"
            if abs(add) < 1e-12:
                lines = [
                    "辐射定标检测：检测到%s%s，定标公式 ρ = DN × %.6g + 0（无偏移）。"
                    % ("产品 %s 的" % product if product else "", src_desc, mult),
                    "结论：纯乘性定标不影响归一化差值指数，无需换算。",
                ]
                return {
                    "status": "no_offset", "apply": False,
                    "gain": float(mult), "offset": float(add),
                    "product": product, "source": "metadata", "confidence": "high",
                    "lines": lines, "warning": None,
                }
            lines = [
                "辐射定标检测：检测到%s%s。"
                % ("产品 %s 的" % product if product else "", src_desc),
                "定标公式：%s" % _formula_text(mult, add),
                "结论：该定标带加性偏移，指数需换算；工具 3 的“自动识别”将按上式换算（可改为不换算）。",
            ]
            return {
                "status": "needs_conversion", "apply": True,
                "gain": float(mult), "offset": float(add),
                "product": product, "source": "metadata", "confidence": "high",
                "lines": lines, "warning": None,
            }

        # ---- 4) Sentinel-2 风格标签：BOA_ADD_OFFSET / QUANTIFICATION_VALUE ----
        boa = _to_float(_md_get(md, "BOA_ADD_OFFSET"))
        if boa is None:
            for bm in band_mds[:3]:
                boa = _to_float(_md_get(bm, "BOA_ADD_OFFSET"))
                if boa is not None:
                    break
        if boa is not None:
            quant = _to_float(_md_get(md, "QUANTIFICATION_VALUE")) or 10000.0
            gain = 1.0 / quant
            offset = boa / quant
            if abs(boa) < 1e-12:
                lines = [
                    "辐射定标检测：检测到 BOA_ADD_OFFSET=0（×%g 反射率），无偏移。" % quant,
                    "结论：指数无需换算。",
                ]
                return {
                    "status": "no_offset", "apply": False,
                    "gain": gain, "offset": offset, "product": product,
                    "source": "metadata", "confidence": "high",
                    "lines": lines, "warning": None,
                }
            lines = [
                "辐射定标检测：检测到 Sentinel-2 风格定标标签 BOA_ADD_OFFSET=%g，QUANTIFICATION_VALUE=%g。"
                % (boa, quant),
                "定标公式：ρ = (DN %+g) / %g  ⇒  %s" % (boa, quant, _formula_text(gain, offset)),
                "结论：该定标带加性偏移，指数需换算；工具 3 的“自动识别”将按上式换算。",
            ]
            return {
                "status": "needs_conversion", "apply": True,
                "gain": gain, "offset": offset, "product": product,
                "source": "metadata", "confidence": "high",
                "lines": lines, "warning": None,
            }

        # ---- 5) 无标签：保守推断 ----
        if is_u8:
            return {
                "status": "assumed_no_conversion", "apply": False,
                "gain": 1.0, "offset": 0.0, "product": product,
                "source": "heuristic", "confidence": "low",
                "lines": [
                    "辐射定标检测：8 位整型数据，未读取到定标标签。",
                    "结论：按原始像元值计算指数（8 位数据通常无加性偏移）。",
                ],
                "warning": None,
            }

        if not is_float and stats is not None:
            if stats["p99"] <= 12000.0 and stats["vmax"] <= 16383.0:
                return {
                    "status": "assumed_no_conversion", "apply": False,
                    "gain": 1.0, "offset": 0.0, "product": product,
                    "source": "heuristic", "confidence": "low",
                    "lines": [
                        "辐射定标检测：整型数据，未读取到定标标签；数值中位数≈%.0f、99%%分位≈%.0f、最大=%.0f，"
                        "位于 ×10000 反射率量级。" % (stats["p50"], stats["p99"], stats["vmax"]),
                        "结论（低置信）：推测无偏移，按原值计算指数（纯倍数不影响指数）。",
                    ],
                    "warning": "未读取到定标标签，按数值范围推测已是 ×10000 反射率。"
                               "若该数据实为带偏移的 L2 产品（如被重存丢失标签），请在工具 3 手动指定定标系数。",
                }
            lines = [
                "辐射定标检测：整型数据，未读取到定标标签；数值中位数≈%.0f、99%%分位≈%.0f、最大=%.0f，"
                "疑似原始 DN。" % (stats["p50"], stats["p99"], stats["vmax"]),
                "结论：无法确定定标系数，不自动换算；按原始 DN 计算指数可能严重失真。",
            ]
            warn = ("疑似 DN 但缺少定标标签，无法自动换算。若为 Landsat C2 L2 请在工具 3 选“手动指定”填 "
                    "增益 2.75e-5、偏置 -0.2；若为 Sentinel-2 L2A（新基线）填 增益 0.0001、偏置 -0.1。")
            return {
                "status": "suspected_dn", "apply": False,
                "gain": 1.0, "offset": 0.0, "product": product,
                "source": "heuristic", "confidence": "low",
                "lines": lines, "warning": warn,
            }

        return _empty_result("unknown", [
            "辐射定标检测：未读取到定标标签，且数据类型/数值范围不足以推断，按原始像元值计算指数。",
        ], warning="未检测到定标信息，若数据为带偏移的 L2 产品请手动指定定标系数。",
            product=product, source="heuristic")
    finally:
        ds = None


def _formula_text(gain, offset):
    if offset < 0:
        return "ρ = DN × %.6g − %.6g" % (float(gain), -float(offset))
    if offset > 0:
        return "ρ = DN × %.6g + %.6g" % (float(gain), float(offset))
    return "ρ = DN × %.6g" % float(gain)


def describe_calibration_gain_offset(gain, offset):
    """格式化定标公式文本，供消息窗口打印。"""
    return _formula_text(gain, offset)
