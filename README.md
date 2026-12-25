# ROI 智能采集与精修工具箱

基于 ArcPy 的 ArcGIS Pro Python 工具箱（`.pyt`），面向遥感影像提供 ROI（感兴趣区）的**采集、统计诊断、批量应用与 SAM 精修**。在 ArcGIS Pro 3.7 实测通过，Basic 许可即可使用，仅依赖 numpy。

## 功能

补齐 ArcGIS Pro 相比 ENVI ROI Tool 的缺口（区域生长、阈值/指数提取、可分性诊断），无需 Image Analyst 或 Spatial Analyst 扩展。

| # | 工具 | 作用 |
|---|---|---|
| 1 | 数据自检与 ROI 数据集初始化 | 检查波段、位深、坐标系、数据量与辐射定标，建立 9 字段标准 ROI 要素类 |
| 2 | 区域生长 ROI 提取 | 从种子点按多波段光谱相似性生长，得到贴合边界的 ROI 面；支持生长范围掩膜 |
| 3 | 光谱阈值 / 指数 ROI 提取 | 按 NDVI、NDWI 等指数或单波段区间批量提取，自动识别 Landsat C2 L2 辐射定标 |
| 4 | ROI 统计与可分性诊断 | 逐 ROI 多波段统计、类别字段统计、J-M 与 TD 可分性诊断 |
| 5 | ROI 批量应用 | 按类别生成掩膜、裁剪影像、导出样本表 |

## 仓库结构

```text
ROI_Smart_Toolkit/
├── toolbox/
│   ├── ROISmartToolbox.pyt     工具箱入口（6 个工具）
│   └── modules/                算法、I/O、定标识别、公共层（须与 .pyt 同级）
├── sample_data/                三景 Landsat 示例影像
├── docs/                       开发文档、操作文档、部署教程及配图
├── README.md
└── LICENSE
```

## 快速开始

1. ArcGIS Pro → 目录窗格 → 工具箱 → 右键「添加工具箱」→ 选择 `toolbox/ROISmartToolbox.pyt`。
2. 展开工具箱，应看到 6 个工具（`toolbox/modules` 必须与 `.pyt` 保持同级）。
3. 将 `sample_data/` 中的影像拖入地图，按 [操作文档](docs/ROI工具箱_操作文档.md) 逐步执行。

## 示例数据

| 文件 | 影像 | 成像日期 | 坐标系 |
|---|---|---|---|
| `L8_20250415_TaihuSouth_B2345_UTM50N_30m.tif` | Landsat 8，太湖南岸 | 2025-04-15 | WGS 84 / UTM 50N |
| `L9_20240923_MiyunReservoir_B2345_UTM50N_30m.tif` | Landsat 9，密云水库 | 2024-09-23 | WGS 84 / UTM 50N |
| `L9_20250328_FuxianLake_B2345_UTM48N_30m.tif` | Landsat 9，抚仙湖 | 2025-03-28 | WGS 84 / UTM 48N |

均为 USGS Landsat Collection 2 Level-2 数据（公开领域），30 m 分辨率、4 波段（B2 蓝 / B3 绿 / B4 红 / B5 近红外）。

## 文档

- [开发文档](docs/ROI工具箱_开发文档.md)：问题理解、设计思路、算法、界面与类/函数说明
- [操作文档](docs/ROI工具箱_操作文档.md)：以密云水库为例的完整操作步骤与参数填写、结果判读
- [部署教程](docs/ROI工具箱_部署教程.md)：环境要求、加载工具箱与目录说明

## 环境要求

- ArcGIS Pro 3.3 及以上（实测 3.7；仅支持 Windows）
- Basic 及以上许可，无需扩展模块
- 仅使用 numpy
- 工具 6 额外需要独立 Python 环境（PyTorch、segment-geospatial）与本地 SAM 权重，推理部分未在本仓库附带数据上验证

## 已知局限

- **非实时交互**：交互依赖 Pro 原生编辑工具与 `Feature Set` 参数，无法做到 ENVI 的画笔刷式实时编辑。
- **区域生长为单尺度**：整块区域使用同一阈值，光谱梯度大的地物需分段处理或配合掩膜。
- **可分性采用对角协方差**：小样本时为数值稳定性取舍，精度略低于满协方差。

## 许可

本项目代码以 [MIT License](LICENSE) 发布。示例影像来自 USGS Landsat 公开数据；ArcGIS、ArcGIS Pro、ArcPy 为 Esri 商标，ENVI 为 NV5 商标，本项目与二者无关联。
