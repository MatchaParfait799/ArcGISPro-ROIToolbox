# ROI 智能采集与精修工具箱 · 开发文档

## 1 对问题的理解

### 1.1 业务背景：遥感信息提取的第一步是取样本

遥感影像信息提取的第一步，往往不是“分类”，而是“取样本”。无论是监督分类、深度学习样本标注，还是把某一地物的分布范围提交给业务系统，都需要先在影像上圈出一块块感兴趣区（Region of Interest，ROI）。人工判读阶段，一栋楼要沿墙描一圈、一片水面要绕岸线画一圈，一个县级行政区内的水体可能有上千处——这项工作占据了大半时间。

在 ENVI 中，有专门的 ROI Tool 支撑整套“取样本”工作流：几何绘制、区域生长、阈值法提取、ROI 统计、可分性诊断、跨影像复用。而在 ArcGIS Pro 中，等价能力分散在多个入口，且各有门槛。本工具箱要解决的，正是把这套能力以轻量、免费许可、可批处理的方式带回 ArcGIS Pro。

### 1.2 ArcGIS Pro 的现状与真实缺口

ArcGIS Pro 并非没有 ROI 功能，它有三个入口：影像分类的训练样本管理器、深度学习样本标注、影像分类向导。但它们存在三重限制，导致“只想快速取一批样本”这一最常见场景反而走不通：

| 限制 | 具体表现 | 来源 |
| --- | --- | --- |
| 许可门槛 | 训练样本管理器需同时具备 Image Analyst 与 Spatial Analyst 许可 | Esri 官方帮助「使用训练样本管理器」 |
| 数据与界面限制 | 活动地图为 3D 场景、或输入不是多波段影像时，分类工具菜单直接不可用 | 同上 |
| 流程强耦合 | 训练样本与监督分类工作流绑定，脱离分类流程无法作为独立采样工具使用 | 同上 |

表 1-1 ArcGIS Pro 原生 ROI 入口的三重限制

与 ENVI ROI Tool 逐项对比，ArcGIS Pro 还缺两类核心交互式算法——区域生长与光谱/指数阈值提取。本工具箱与两者的能力对照如下：

| 能力 | ENVI ROI Tool | Pro 训练样本管理器 | 本工具箱 |
| --- | --- | --- | --- |
| 多边形/矩形/圆/点绘制 | ✔ | ✔ | 复用 Pro 原生编辑工具 |
| 区域生长 | ✔ | ✘ | ✔（工具 2） |
| 光谱阈值 / 指数法提取 | ✔ | ✘ | ✔（工具 3） |
| ROI 统计（均值/标准差/极值） | ✔ | ✔（直方图） | ✔（工具 4） |
| 类别可分性 | ✔ | 弱（目视散点图） | ✔（工具 4） |
| 脱离分类流程独立使用 | ✔ | ✘ | ✔ |
| 扩展许可要求 | 无 | 双许可 | 无（Basic 即可） |

表 1-2 ENVI ROI Tool、ArcGIS Pro 与本工具箱能力对照

结论：缺口不在“有没有 ROI”，而在“轻量、独立、可生长、免许可”这个组合上。本工具箱正是针对这一组合设计。

### 1.3 需要多种工具联合解决的批量问题

本设计选取的问题表述为：“给定一多光谱影像，需要快速提取若干类地物的分布范围，形成带面积字段的 ROI 面要素，并判断这些样本是否足以支撑后续分类。”

这个问题天然需要多个工具串联：单靠绘制无法覆盖上千处地物，需要区域生长/阈值提取自动生成；生成的面存在大量碎屑与伪边界，需要面积过滤与矢量化；样本和类别好坏的判断，需要统计与可分性诊断；结果要批量交付到多景影像。四个环节缺一不可。

## 2 设计思路

### 2.1 总体设计原则

界面与逻辑分层：.pyt 只写参数定义、联动、校验、消息；具体计算放在 modules 目录。

中间结果不落用户目录：一律写到 Pro 管理的 scratch.gdb / in_memory。

零扩展依赖：多边形栅格化、分区统计、形态学运算全部自行实现，只需 ArcGIS Pro Basic 许可。

### 2.2 分层架构

工具箱由四层加一个可选外部进程组成，界面层只负责参数与消息，算法层保持纯净：

![](images/开发文档/media/image1.png)

图 2-1 ROI 智能采集与精修工具箱分层架构

### 2.3 数据处理流程

完整的数据处理流程：工具 1 完成自检与 ROI 结构初始化；工具 2 或工具 3 负责把影像转成二值掩膜；掩膜经矢量化、面积过滤后写入同一个 ROI 要素类；工具 4 对结果做统计与可分性诊断；若 J-M 不达标则回到采样环节增补样本，达标后由工具 5 批量应用。

![](images/开发文档/media/image2.png)

图 2-2 ROI 智能采集总体数据处理流程

| 中间结果 | 生成时机 | 存放位置 | 回收方式 |
| --- | --- | --- | --- |
| 二值掩膜栅格 | 工具 2/3 运行时 | scratch.gdb（或 in_memory） | 工具结束前 Delete |
| 临时面要素类 | 掩膜转面时创建 | scratch.gdb | 同上 |
| 种子要素副本 | 工具 2 运行时从要素集复制 | scratch.gdb | 名称带序号，进程结束自动清 |
| 逐ROI读取的窗口 | 运行时从原影像现读 | 内存 | 随函数结束释放 |

表 2-1 中间结果的生成时机与回收

### 2.4 核心算法：多波段区域生长

工具 2 的算法是整个工具箱的核心。其思路是：先把用户点选的种子膨胀一圈，得到有意义的均值与标准差；再逐轮把边界上满足判据的像元并入区域，直到没有新像元、达到像元上限或迭代上限。

![](images/开发文档/media/image3.png)

图 2-3 多波段区域生长算法流程

### 2.5 类别可分性指标

工具 4 用 J-M 距离与变换离散度（TD）衡量类别是否可分。二者都归一到 0~2。

| J-M 区间 | 结论 | 建议 |
| --- | --- | --- |
| ≥ 1.9 | 优 | 可直接用于分类 |
| 1.8 ~ 1.9 | 良 | 基本可用，建议再补样本 |
| 1.0 ~ 1.8 | 差 | 编辑或增补样本 |
| \< 1.0 | 极差 | 建议合并为同一类别 |

表 2-3 可分性判读标准（与 ENVI 一致）

### 2.6 地理处理函数调用清单

本工具箱实际调用 10 个：

|  | 函数 | 用途 | 位置 |
| --- | --- | --- | --- |
| 1 | management.CreateFeatureclass | 创建 ROI 面要素类 | 工具 1 |
| 2 | management.AddField | 添加 9 个标准字段 | 工具 1 |
| 3 | management.AddSpatialIndex | 建空间索引 | 工具 1 |
| 4 | management.CopyFeatures | 种子要素集落地为临时要素类 | 工具 2 |
| 5 | management.GetCount | 统计要素数 | 工具 2/3/4 |
| 6 | management.Delete | 清理临时数据 | — |
| 7 | conversion.RasterToPolygon | 二值掩膜矢量化 | 工具 2/3 |
| 8 | management.CalculateGeometryAttributes | 计算面积 | 工具 2/3 |
| 9 | analysis.Statistics | 要素类字段分组统计 | 工具 4 |
| 10 | management.CompositeBands | 多波段裁剪结果合成 | 工具 5 |

表 2-4 调用的地理处理函数清单

## 3 ModelBuilder 模型设计

### 模型结构

![](images/开发文档/media/image4.png)

图 3-1 ModelBuilder 模型结构：变量、5 个工具节点、连线与前提条件

图中黄色椭圆为变量，蓝色矩形为工具节点，灰色椭圆为输出，虚线为前提条件。四个带 P 标记的变量（输入影像、ROI 要素类、种子、输出文件夹）已设为模型参数，模型工具化后用户可在对话框里修改。

## 4 用户界面设计

### 4.1 设计原则

每个工具的参数面板按“输入 → 方法 → 结果”三段排列，与处理逻辑一致，降低填错概率：

| 设计点 | 做法 |
| --- | --- |
| 参数分组 | 输入项在前、算法参数居中、输出项在最后 |
| 默认值 | 给出推荐默认值 |
| 值列表 | 判据、邻域、操作类型用下拉列表 |
| 参数联动 | 未画种子时后续参数置灰；单波段模式时波段 B 置灰 |
| 实时校验 | 波段越界、阈值 ≤0、文件不存在等情况发生时，参数框变红并提示 |
| 单位标注 | 显示名写明单位 |

表 4-1 对话框设计

![](images/开发文档/media/image5.png)

图 4-1 工具 2 参数面板设计（输入 → 方法 → 结果三段式）

### 4.2 参数联动与实时校验的实现

参数联动通过 Python Toolbox 中的 updateParameters / updateMessages 实现。例如：

工具 1：输入影像一旦选定，updateMessages立即检测坐标系类型，若为地理坐标系则给出“面积将失去物理意义”的警告；30 m 影像上 min_area 小于单像元面积时也会在参数下方给出黄字提示。

工具 2：updateParameters判断种子要素是否为空，为空则无法填写后续参数。

工具 3：选择“单波段区间”时自动禁用“波段 B”；波段 A 与波段 B 相同则报错。

### 4.3 参数总览

| 工具 | 参数数量 | 必需 | 可选 | 输出 |
| --- | --- | --- | --- | --- |
| 数据自检与初始化 | 4 | 2 | 2 | 1 要素类 + 1 文本 |
| 区域生长提取 | 15 | 9 | 6 | ROI 更新 + 1 栅格 |
| 阈值/指数提取 | 15 | 7 | 8 | ROI 更新 + 1 栅格 |
| 统计与诊断 | 8 | 5 | 3 | 3 表 + 1 文本 |
| 批量应用 | 6 | 4 | 2 | 文件夹产物 + 1 表 |
| 合计 | 56 | 34 | 22 |  |

表 4-2 六个工具的参数统计

## 5 类与函数介绍

### 5.1 界面层类（ROISmartToolbox.pyt）

| 类 | 说明 | 关键方法 |
| --- | --- | --- |
| Toolbox | 工具箱入口，声明 label / alias / 工具列表 | \_\_init\_\_ |
| \_RoiToolBase | 所有工具基类：统一异常捕获与中文错误输出，提供输入校验小工具 | execute / \_run / \_require_raster / \_require_fc |
| ToolInitROI | 工具 1：数据自检 + 建 ROI 结构 | getParameterInfo / updateMessages / \_run |
| ToolGrowROI | 工具 2：区域生长提取 | getParameterInfo / updateParameters / updateMessages / \_run |
| ToolThresholdROI | 工具 3：阈值/指数提取 | 同上 |
| ToolROIStats | 工具 4：统计与可分性 | getParameterInfo / \_run |
| ToolApplyROI | 工具 5：批量应用 | getParameterInfo / updateParameters / \_run |

表 5-1 界面层类清单

### 5.2 公共层（roi_common.py）

| 函数 / 类 | 签名要点 | 作用 |
| --- | --- | --- |
| msg / warn / error | (text) | 封装 arcpy.AddMessage 等，统一输出出口 |
| msg_block | (title, lines) | 带分隔线的成段输出，用于自检与诊断结论 |
| SteppedProgress | 上下文管理器，step(i, msg) | 步进进度条；异常时自动 ResetProgressor |
| check_extension | (name) → (ok, 说明) | 检查并检出扩展许可，内部做界面名→编码名映射 |
| release_extension | (name) | 已标记为不可用（CheckInExtension 会引发崩溃） |
| raster_info | (path) → dict | 一次取全栅格元信息：波段/位深/像元大小/坐标系/NoData |
| min_area_warning | (info, min_area) → str/None | min_area 小于单像元面积时返回警告文本 |
| bit_depth_of | (pixel_type) → int | U8→8，F32→32 等位深换算 |
| raster_report_lines | (info, roi_fc=None) → \[str\] | 生成自检报告文本，含 7 类风险提示 |
| temp_workspace / mem_name | () → str / (base) → str | 临时工作空间与唯一命名（替代 CreateUniqueName） |
| now_str / ensure_parent_dir / is_geodatabase_path / is_memory_path / unique_name / safe_text | — | 时间、路径与文本的辅助处理 |
| Stopwatch | 上下文管理器 | 记录各步骤耗时并输出到消息窗口 |

表 5-2 公共层函数与类

### 5.3 算法层（roi_algo.py）

| 函数 | 签名要点 | 作用 |
| --- | --- | --- |
| dilate / erode | (mask, connectivity=8) | 二值膨胀/腐蚀，向量化实现 |
| morph_open | (mask, iterations=1, connectivity=8) | 开运算：先腐蚀后膨胀，去掉 1 像元毛刺 |
| seed_statistics | (img, seed_mask) → (mean, std) | 忽略 NaN 计算种子各波段均值与标准差 |
| \_safe_sigma | (std, img) | 标准差为 0 时的兜底，下限取动态范围的百万分之一 |
| region_grow | (img, seed_mask, k, strategy, connectivity, max_pixels, max_iter, search_radius, seed_buffer, allowed=None) → (mask, report) | 核心算法：多波段区域生长，allowed 为可选生长范围掩膜 |
| normalized_difference | (img, band_a, band_b) → ndarray | (A−B)/(A+B)，分母为 0 置 NaN |
| range_mask | (values, low, high, ...) | 区间筛选，默认左闭右开 |
| combine_masks | (\*masks) | 多掩膜取交 |
| zonal_stats | (img, mask) → dict | 单 ROI 多波段统计：mean/std/min/max/count |
| jm_distance | (mean1, std1, mean2, std2) → float | J-M 距离，0~2 |
| transformed_divergence | 同上 → float | 变换离散度 TD，0~2 |
| quality_level | (jm_value) → str | 把数值翻译成中文结论 |
| pairwise_separability | (class_stats) → \[dict\] | 两两类别计算 J-M 与 TD，返回带结论的列表 |

表 5-3 算法层函数

### 5.4 I/O 层（roi_iotools.py）

| 函数 | 签名要点 | 作用 |
| --- | --- | --- |
| create_roi_fc | (path, spatial_reference, overwrite=False) | 建标准 9 字段 ROI 面要素类 + 空间索引 |
| ensure_roi_schema / next_roi_id / spatial_reference_of | (fc) / (fc) / (fc) | 补字段、取下一个 roi_id、取坐标系 |
| band_objects / parse_band_list | (raster_path) / (text, band_count) | 取波段对象；解析“1 2 3”/“1-4”写法 |
| read_bands | (raster_path, band_indices, info, window) → (img, meta) | 栅格窗口读取，处理行方向与 NoData→NaN |
| read_mask_window | (mask_path, meta) | 按窗口几何读二值掩膜 |
| window_to_rc / geometry_window / rc_of_point | — | 地图范围/几何/点 → 行列下标 |
| array_to_raster / array_to_multiband | (arr, meta, out_path, ...) | 数组 → 带地理参考栅格；0 设为 NoData |
| mask_to_polygons | (mask, meta, out_fc, simplify, min_area) | 掩膜 → 面，含碎屑删除 |
| drop_small_polygons | (fc, min_area) → int | 用 UpdateCursor 直接删行 |
| \_shape_rings / \_fill_rings | (shape) / (rings, mask, meta) | 面拆环（优先 shape.JSON 以保留内环）；自研扫描线栅格化 |
| rasterize_geometry / rasterize_features | (shape\|features, meta, buffer_pixels) | 几何/要素类 → 布尔掩膜 |
| append_polygons_as_roi | (roi_fc, polygon_fc, class_name, ...) | 把面写成 ROI 记录，回填面积与像元数 |
| calculate_area / fill_pixel_count | (fc, ...) / (fc, raster) | 投影用 AREA、地理用 AREA_GEODESIC；回填像元数 |
| field_statistics | (fc, statistics_fields, case_field, out_table) | 调 analysis.Statistics 做字段分组统计 |
| table_to_records / create_table | — | 读表成字典、按列定义建空表 |

表 5-4 I/O 层函数

### 5.5 定标识别模块（roi_calib.py）

| 函数 | 签名要点 | 作用 |
| --- | --- | --- |
| detect_calibration | (raster_path) → dict | 判断指数计算前是否需要 DN→反射率换算；按（路径, mtime, size）缓存 |
| \_detect | (raster_path) → dict | 实际检测逻辑：先读 TIFF 标签，读不到才按位深与抽样量级低置信推断 |
| \_norm_key / \_md_get / \_md_get_prefix / \_to_float | — | 元数据键名归一化与数值解析 |
| \_empty_result | (status, reason_lines, warning, product, source) | 构造统一的结果字典 |
| \_formula_text | (gain, offset) → str | 生成“ρ = DN × 2.75e-05 − 0.2”形式的公式文本 |
| describe_calibration_gain_offset | (gain, offset) → str | 生成增益/偏置说明文本 |

表 5-5 定标识别模块函数
