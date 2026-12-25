# ROI 智能采集与精修工具箱 · 部署教程

## 1. 环境要求

| 项目 | 要求 | 说明 |
| --- | --- | --- |
| ArcGIS Pro | 3.3 及以上 | —— |
| 许可级别 | Basic 及以上 | 主干 5 个工具不需要 Image Analyst 或 Spatial Analyst |
| Python | Pro 自带的 arcgispro-py3 | 勿向该环境安装 torch 等第三方库 |
| 依赖库 | Numpy，arcpy | Pro 自带 |

## 2. 部署步骤

### 2.1 拷贝整个 toolbox 文件夹

以下为文件包含内容：

```
ROI_Smart_Toolkit\
├── toolbox\
│ ├── ROISmartToolbox.pyt ← 工具箱入口（在 Pro 里添加这个文件）
│ ├── modules\ ← 必须与 .pyt 同级
│ │ ├── roi_common.py
│ │ ├── roi_algo.py
│ │ ├── roi_iotools.py
│ │ └── roi_calib.py
│ └── worker\sam_refine_worker.py
├── sample_data\
├── tests\ ← 示例数据生成与自动化测试
└── docs\ ← 文档
```

### 2.2 添加到 ArcGIS Pro

1. 把上面的 ROI_Smart_Toolkit 文件夹整体放到纯英文路径下（如 D:\Tools\）。

2. 启动 ArcGIS Pro，新建或打开一个工程。

3. 目录窗格 → 工具箱 → 右键「添加工具箱」→ 选择 toolbox\ROISmartToolbox.pyt。

4. 展开工具箱，确认列出工具。

![](images/部署教程/media/image1.png)

图 1 添加工具箱的入口

![](images/部署教程/media/image2.png)

图 2 选择 ROISmartToolbox.pyt

![](images/部署教程/media/image3.png)

图 3 加载后列出的工具
