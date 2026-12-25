# -*- coding: utf-8 -*-
"""
roi_algo.py —— 算法层

"""
import math

import numpy as np

EPS = 1e-9


# ==========================================================================
# 一、基础形态学
# ==========================================================================
def dilate(mask, connectivity=8):
    """
    二值膨胀一步：把 mask 中为 True 的像元向邻域扩张一圈。
    实现方式：先用 np.pad 在外围补一圈 False，再用 8 个（或 4 个）方向平移后的
    逻辑或叠加。相比 Python 双重循环，向量化后速度快两个数量级。

    """
    m = np.asarray(mask, dtype=bool)
    p = np.pad(m, 1, mode="constant", constant_values=False)
    out = p[1:-1, 1:-1].copy()
    out |= p[:-2, 1:-1]
    out |= p[2:, 1:-1]
    out |= p[1:-1, :-2]
    out |= p[1:-1, 2:]
    if connectivity == 8:
        out |= p[:-2, :-2]
        out |= p[:-2, 2:]
        out |= p[2:, :-2]
        out |= p[2:, 2:]
    return out


def erode(mask, connectivity=8):
    """二值腐蚀一步：膨胀的对偶运算，用于开运算去毛刺。"""
    return ~dilate(~np.asarray(mask, dtype=bool), connectivity=connectivity)


def morph_open(mask, iterations=1, connectivity=8):
    """
    开运算
    """
    out = np.asarray(mask, dtype=bool).copy()
    for _ in range(max(int(iterations), 0)):
        out = erode(out, connectivity)
        out = dilate(out, connectivity)
    return out


# ==========================================================================
# 二、区域生长
# ==========================================================================
def seed_statistics(img, seed_mask):
    """
    统计种子像元在各波段上的均值与标准差（忽略 nan）。

    返回 (mean, std)，均为长度 = 波段数 的一维数组。
    """
    n_bands = img.shape[0]
    mean = np.zeros(n_bands, dtype=np.float64)
    std = np.zeros(n_bands, dtype=np.float64)

    valid_seed = seed_mask & ~np.any(np.isnan(img), axis=0)
    if not valid_seed.any():
        return mean, std

    for b in range(n_bands):
        values = img[b][valid_seed]
        mean[b] = float(np.mean(values))
        std[b] = float(np.std(values, ddof=1)) if values.size > 1 else 0.0
    return mean, std


def _safe_sigma(std, img):
    """
    标准差为 0 时的兜底。

    若种子里所有像元取值完全相同（例如纯水体），标准差为 0，
    此时“k 倍标准差”判据会退化成“必须完全相等”，生长会立即停止。
    因此给一个极小下限，下限取整幅影像动态范围的百万分之一，
    既不改变正常情况的结果，又允许容差内的缓慢生长。
    """
    sigma = np.array(std, dtype=np.float64)
    tiny = np.zeros_like(sigma)
    for b in range(img.shape[0]):
        band = img[b]
        finite = band[np.isfinite(band)]
        rng = float(np.max(finite) - np.min(finite)) if finite.size else 0.0
        tiny[b] = max(rng, 1.0) * 1e-6
    return np.maximum(sigma, tiny)


def region_grow(img, seed_mask, k=2.5, strategy="euclid", connectivity=8,
                max_pixels=20000, max_iter=60, search_radius=None, seed_buffer=1,
                allowed=None):
    """
    多波段区域生长（Region Growing）。

    原理：
        以种子像元的光谱统计量为基准，反复把“与种子足够相似”的相邻像元并入区域，
        直到不再有像元满足条件、达到最大像元数或最大迭代次数为止。

    两种生长判据（strategy）：
        "sigma"  —— 标准差倍数法。要求**每个波段**都满足 |x_b - mean_b| <= k * sigma_b。
                    与 ENVI ROI Grow 的 STDDEV_MULT 语义一致。
        "euclid" —— 标准化欧氏距离法。要求 RMS_b( (x_b - mean_b)/sigma_b ) <= k，
                    把多波段合成一个距离。这里取均方根而不是直接求和，是为了让 k
                    保持“各波段平均意义上偏离种子均值多少个标准差”的直觉含义，
                    否则波段数越多阈值越苛刻，用户无法跨数据复用同一组参数。

    参数：
        img           (bands, rows, cols) float64，nan 表示无效
        seed_mask     (rows, cols) bool，种子像元
        k             相似性阈值，sigma 法典型 1.5~2.5，euclid 法典型 1.5~3
        strategy      "sigma" 或 "euclid"
        connectivity  8 或 4
        max_pixels    生长区域的最大像元数，防止越过地物边界后无限蔓延
        max_iter      最大迭代次数（每轮扩张一圈）
        search_radius 可选，限制在种子外接矩形外扩的像元数，用于性能控制
        seed_buffer   种子自适应膨胀半径（像元）。**这是保证可用的关键参数**：
                      用户在地图上点一下得到的是 1 个像元，其标准差恒为 0，
                      生长判据会退化成“必须与种子完全相等”，一点都长不出来。
                      因此先把种子膨胀成 3×3（seed_buffer=1）再统计均值与标准差，
                      得到有统计意义的基准；对用户手绘的大多边形则几乎没有影响。
        allowed       可选，(rows, cols) bool，**允许生长的范围**（如 NDWI 阈值掩膜）。
                      给定时：种子必须位于 allowed 内，生长也只在 allowed 内扩张。
                      用于大面积目标：边界由全局阈值掩膜决定、连通性由种子决定，
                      避免固定种子统计量在大湖/大片林地内部失效（只长一小块或越界）。
                      不会跨过 allowed 的缺口/断线“搭桥”。

    返回：
        grown      (rows, cols) bool，生长结果
        report     dict，含 iterations / seed_pixels / grown_pixels /
                   mean / sigma / stopped_by
    """
    img = np.asarray(img, dtype=np.float64)
    seed_mask = np.asarray(seed_mask, dtype=bool)
    n_bands, n_rows, n_cols = img.shape

    empty_seed = not seed_mask.any()
    if allowed is not None:
        allowed = np.asarray(allowed, dtype=bool)
        if allowed.shape != seed_mask.shape:
            raise ValueError("allowed 掩膜形状 %s 与种子 %s 不一致" % (
                allowed.shape, seed_mask.shape))
        seed_mask = seed_mask & allowed

    report = {
        "iterations": 0, "seed_pixels": int(seed_mask.sum()),
        "grown_pixels": 0, "mean": [], "sigma": [],
        "stopped_by": "no_change",
    }

    if not seed_mask.any():
        report["stopped_by"] = "empty_seed" if empty_seed else "seed_outside_allowed"
        return np.zeros((n_rows, n_cols), dtype=bool), report

    # 有效像元：所有参与计算的波段都非 nan；若给了 allowed，则范围外一律视为无效
    valid = ~np.any(np.isnan(img), axis=0)
    if allowed is not None:
        valid &= allowed

    # 种子自适应膨胀：单像元种子无法估计标准差，必须先扩成小面
    stat_seed = seed_mask & valid
    for _ in range(max(int(seed_buffer), 0)):
        stat_seed = dilate(stat_seed, connectivity) & valid
    report["seed_pixels_used"] = int(stat_seed.sum())

    mean, std = seed_statistics(img, stat_seed)
    sigma = _safe_sigma(std, img)
    report["mean"] = [round(float(v), 4) for v in mean]
    report["sigma"] = [round(float(v), 4) for v in sigma]

    grown = stat_seed.copy()

    # 只在种子外接矩形 + 半径内工作，避免每轮都遍历整幅影像
    rows_idx, cols_idx = np.where(grown)
    if search_radius is None:
        search_radius = int(math.sqrt(max(max_pixels, 1)) ) + 2
    r0 = max(int(rows_idx.min()) - search_radius, 0)
    r1 = min(int(rows_idx.max()) + search_radius + 1, n_rows)
    c0 = max(int(cols_idx.min()) - search_radius, 0)
    c1 = min(int(cols_idx.max()) + search_radius + 1, n_cols)

    sub_img = img[:, r0:r1, c0:c1]
    sub_grown = grown[r0:r1, c0:c1].copy()
    sub_valid = valid[r0:r1, c0:c1]

    if strategy == "euclid":
        # 标准化：把每个波段除以 sigma，使各波段量纲一致
        norm = sub_img / sigma[:, None, None]
        ref = mean / sigma

    stopped = "max_iter"
    for it in range(1, int(max_iter) + 1):
        frontier = dilate(sub_grown, connectivity) & ~sub_grown & sub_valid
        if not frontier.any():
            stopped = "no_frontier"
            break

        if strategy == "euclid":
            diff = norm[:, frontier] - ref[:, None]
            dist = np.sqrt(np.mean(diff * diff, axis=0))
            accept = dist <= k
        else:
            # 逐波段判断，全部满足才接受（多波段“与”逻辑）
            accept = np.ones(frontier.sum(), dtype=bool)
            for b in range(n_bands):
                values = sub_img[b][frontier]
                accept &= np.abs(values - mean[b]) <= k * sigma[b]

        if not accept.any():
            stopped = "no_similar_pixel"
            break

        new_idx = np.flatnonzero(frontier.ravel())
        add_idx = new_idx[accept]
        flat = sub_grown.ravel()
        flat[add_idx] = True
        sub_grown = flat.reshape(sub_grown.shape)

        report["iterations"] = it
        if int(sub_grown.sum()) >= max_pixels:
            stopped = "max_pixels"
            break
    else:
        stopped = "max_iter"

    grown[r0:r1, c0:c1] = sub_grown
    report["grown_pixels"] = int(grown.sum())
    report["iterations"] = report["iterations"] or 0
    report["stopped_by"] = stopped
    return grown, report


# ==========================================================================
# 三、光谱阈值提取
# ==========================================================================
def normalized_difference(img, band_a, band_b):
    """
    归一化差值指数：(A - B) / (A + B)，A、B 为**从 0 开始的波段下标**。

    分母为 0 时置为 nan，避免除零警告污染结果。
    """
    a = img[band_a].astype(np.float64)
    b = img[band_b].astype(np.float64)
    denom = a + b
    with np.errstate(divide="ignore", invalid="ignore"):
        nd = np.where(np.abs(denom) < EPS, np.nan, (a - b) / np.where(np.abs(denom) < EPS, 1.0, denom))
    return nd


def range_mask(values, low, high, inclusive_low=True, inclusive_high=False):
    """
    区间筛选：low <= v < high（默认左闭右开，便于把指标切成互不重叠的区间）。

    inclusive_high=True 时改为闭区间，用于“上限也包含”的直观场景。
    """
    v = np.asarray(values, dtype=np.float64)
    mask = np.isfinite(v)
    if inclusive_low:
        mask &= v >= low
    else:
        mask &= v > low
    if high is None:
        return mask
    if inclusive_high:
        mask &= v <= high
    else:
        mask &= v < high
    return mask


def combine_masks(*masks):
    """多个掩膜取交集，None 忽略。"""
    result = None
    for m in masks:
        if m is None:
            continue
        result = m if result is None else (result & m)
    return result if result is not None else None


# ==========================================================================
# 四、分区统计与类别可分性
# ==========================================================================
def zonal_stats(img, mask):
    """
    单个 ROI 的分区统计：按波段输出 mean / std / min / max / count。

    返回 dict：{"count": n, "bands": [{mean,std,min,max}, ...]}
    """
    m = np.asarray(mask, dtype=bool)
    result = {"count": int(m.sum()), "bands": []}
    if not m.any():
        for _ in range(img.shape[0]):
            result["bands"].append({"mean": None, "std": None, "min": None, "max": None})
        return result

    for b in range(img.shape[0]):
        values = img[b][m]
        values = values[np.isfinite(values)]
        if values.size == 0:
            result["bands"].append({"mean": None, "std": None, "min": None, "max": None})
            continue
        result["bands"].append({
            "mean": float(np.mean(values)),
            "std": float(np.std(values, ddof=1)) if values.size > 1 else 0.0,
            "min": float(np.min(values)),
            "max": float(np.max(values)),
        })
    return result


def jm_distance(mean1, std1, mean2, std2):
    """
    Jeffries-Matusita 距离（J-M 距离），取值 0~2，越大越可分。

    在**对角协方差**（各波段独立）假设下使用解析式：

        B = 1/8 * Σ_b (m1_b - m2_b)^2 / avg_var_b
          + 1/2 * Σ_b ln( avg_var_b / sqrt(var1_b * var2_b) )

        JM = 2 * (1 - exp(-B))

    采用对角假设的原因：单个类别常常只有几十个像元，若用满协方差矩阵，
    波段数一多矩阵就奇异、无法求逆。对角假设牺牲少量精度换取数值稳定，
    这是小样本遥感分类中的常规工程取舍。

    判读经验与 ENVI 一致：> 1.9 可分性好；1.8~1.9 可接受；
    1.0~1.8 需要补充或编辑样本；< 1.0 建议合并两类。
    """
    m1 = np.asarray(mean1, dtype=np.float64)
    m2 = np.asarray(mean2, dtype=np.float64)
    v1 = np.maximum(np.asarray(std1, dtype=np.float64) ** 2, EPS)
    v2 = np.maximum(np.asarray(std2, dtype=np.float64) ** 2, EPS)

    avg_var = (v1 + v2) / 2.0
    term1 = np.sum((m1 - m2) ** 2 / avg_var) / 8.0
    term2 = 0.5 * np.sum(np.log(avg_var / np.sqrt(v1 * v2)))
    b = term1 + term2
    return float(min(max(2.0 * (1.0 - math.exp(-b)), 0.0), 2.0))


def transformed_divergence(mean1, std1, mean2, std2):
    """
    变换离散度（Transformed Divergence, TD），取值 0~2，越大越可分。

    对角协方差下的解析式：

        D  = 1/2 * Σ_b (v1_b - v2_b)(1/v2_b - 1/v1_b)
           + 1/2 * Σ_b (m1_b - m2_b)^2 (1/v1_b + 1/v2_b)

        TD = 2 * (1 - exp(-D/8))

    TD 与 J-M 同为 ENVI 的样本可分性指标，二者一起给出可以互相印证。
    """
    m1 = np.asarray(mean1, dtype=np.float64)
    m2 = np.asarray(mean2, dtype=np.float64)
    v1 = np.maximum(np.asarray(std1, dtype=np.float64) ** 2, EPS)
    v2 = np.maximum(np.asarray(std2, dtype=np.float64) ** 2, EPS)

    d = 0.5 * np.sum((v1 - v2) * (1.0 / v2 - 1.0 / v1)) \
        + 0.5 * np.sum((m1 - m2) ** 2 * (1.0 / v1 + 1.0 / v2))
    return float(min(max(2.0 * (1.0 - math.exp(-d / 8.0)), 0.0), 2.0))


def quality_level(jm_value):
    """把 J-M 距离翻译成中文结论，供统计表直接输出。"""
    if jm_value >= 1.9:
        return "优（可直接用于分类）"
    if jm_value >= 1.8:
        return "良（基本可用）"
    if jm_value >= 1.0:
        return "差（建议增补或编辑样本）"
    return "极差（建议合并为同一类）"


def pairwise_separability(class_stats):
    """
    两两类别可分性矩阵。

    参数：
        class_stats  {类别名: {"mean": [...], "std": [...]}}
    返回：
        list of dict：{class_a, class_b, jm, td, level}
    """
    names = sorted(class_stats.keys())
    rows = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            sa, sb = class_stats[a], class_stats[b]
            jm = jm_distance(sa["mean"], sa["std"], sb["mean"], sb["std"])
            td = transformed_divergence(sa["mean"], sa["std"], sb["mean"], sb["std"])
            rows.append({
                "class_a": a, "class_b": b,
                "jm": jm, "td": td, "level": quality_level(jm),
            })
    return rows
