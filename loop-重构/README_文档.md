# 系统说明

## 1. 项目基础

当前目录是从旧版大脚本 `loop_GUI_CV_en - nolog - force.py` 拆分出来的重构版本。旧脚本把 GUI、硬件连接、协议执行、数据解析、算法判断和 LLM 调用都写在一个文件里；现在的版本把这些职责拆成多个模块，方便协作开发和后续扩展。

当前示例入口是：

```text
example_script.py
```

它会执行两段测试：

1. GEIS 充电，数据写入 Parquet。
2. GEIS 放电，数据写入 CSV。

两段都会启用增量式电容拐点检测。

## 2. 代码结构

```text
loop-重构/
├── example_script.py                  # 示例入口：连接设备并运行一充一放
├── kbio/                              # BioLogic KBIO API Python 封装
└── src/
    ├── config.py                      # GEIS/LOOP 参数模板和默认值
    ├── hardware/
    │   ├── base.py                    # 设备插件抽象接口
    │   ├── biologic.py                # VMP3/VMP300 设备族差异
    │   └── manager.py                 # 设备连接、固件、通道启停门面
    ├── protocols/
    │   └── geis_protocol.py           # 单个 GEIS step 的实时执行循环
    ├── processing/
    │   └── data_handler.py            # 原始数据解析、阻抗/电容计算、写盘
    ├── algorithms/
    │   └── incremental_detector.py    # 动态 time_threshold + LLM 兜底 + 拐点检测
    └── utils/
        └── logger.py                  # loguru 日志配置
```

## 3. 运行前准备

运行机器需要安装或准备：

- BioLogic EC-Lab Development Package。
- 可访问的 BioLogic 设备，例如 VMP3 或 VMP300 系列。
- Python 依赖：`numpy`、`pandas`、`loguru`、`matplotlib`、`requests`、`pyarrow` 等。
- 如果需要写 Parquet，必须安装 `pyarrow`。
- 如果需要 LLM 兜底，必须能访问 `https://api.zetatechs.com/v1beta` 或通过环境变量配置其他 base URL。

`src/config.py` 中默认查找以下 EC-Lab SDK 路径：

```text
D:/Software/EC-Lab Development Package/EC-Lab Development Package/
C:/Software/EC-Lab Development Package/EC-Lab Development Package/
```

如果找不到，会弹窗让用户手动选择目录。

## 4. 运行方式

在当前目录运行：

```powershell
& 'C:\Users\24331\AppData\Local\Programs\Python\Python310\python.exe' .\example_script.py
```

程序启动后会弹出目录选择框，用于选择日志和数据文件保存位置。

运行过程中会：

1. 初始化日志。
2. 查找 EC-Lab Development Package。
3. 初始化 KBIO API。
4. 搜索并连接第一个可用设备。
5. 加载设备固件。
6. 选择第一个已插入通道。
7. 运行充电 GEIS step。
8. 等待 5 秒。
9. 运行放电 GEIS step。
10. 停止通道并断开设备。

## 5. GEIS step 执行流程

核心函数是：

```python
run_geis_scan(...)
```

位置：

```text
src/protocols/geis_protocol.py
```

每个 GEIS step 的流程如下：

1. 重置判断器状态。
2. 根据 `GEIS_parms_template` 把 Python 参数转换为 KBIO 参数。
3. 加载 GEIS technique。
4. 加载 LOOP technique。
5. 启动通道。
6. 循环调用 `GetData()` 获取新数据。
7. 解析 GEIS 数据点。
8. 追加写入 CSV 或 Parquet。
9. 取特征频率附近的电容点输入算法。
10. 检查仪器 STOP、容量截止、时间截止、电压截止和算法触发。
11. 满足任意条件后停止当前通道并返回停止原因。

这里使用 `GEIS + LOOP` 的原因是：GEIS 负责一次扫频，LOOP 让仪器持续重复扫频。Python 侧实时监控数据，并决定何时主动停止。

## 6. 参数配置说明

GEIS 参数分两类：

### 6.1 固定默认参数

位置：

```text
src/config.py
```

变量：

```python
fixed_geis_params
```

这些参数通常不需要用户频繁修改，例如：

- 是否 vs initial/final。
- 记录时间间隔。
- 电压记录阈值。
- 平均次数。
- E range。
- 带宽。

### 6.2 每个 step 的业务参数

在 `example_script.py` 中定义，例如：

```python
common_params = {
    "amplitude_I": 0.0001,
    "initial_freq": 100000.0,
    "final_freq": 1,
    "freq_points_total": 31,
    "I_range_val": getattr(I_RANGE, "I_RANGE_10mA").value,
}
```

充电时：

```python
initial_I = 正值
```

放电时：

```python
initial_I = 负值
```

## 7. 数据解析与文件输出

数据解析在：

```text
src/processing/data_handler.py
```

主要函数：

```python
parse_data_chunk(...)
```

目前只解析 GEIS 数据，并读取以下字段：

- `Frequency_Hz`
- `Z_real_ohm`
- `Z_imag_ohm`
- `Capacitance_F`
- `Ewe_V_DC_component`
- `I_A_DC_component`
- `TimeInStep_s`
- `TotalTestTime_s`
- `CycleNum`
- `Type`

电容计算公式：

```text
C = -1 / (2 * pi * f * Z_imag)
```

文件输出支持：

- CSV：通过 `append_to_csv(...)` 追加写入。
- Parquet：通过 `ParquetWriter` 写入。

每次写入后会生成一个 `_copy` 文件，供实时绘图或外部程序读取，降低读取主文件时发生冲突的概率。

## 8. 拐点检测算法

算法位于：

```text
src/algorithms/incremental_detector.py
```

类名：

```python
IncrementalElbowDetector
```

算法输入不是完整阻抗谱，而是每次 GEIS 扫频中接近指定特征频率的电容点。例如当前示例使用：

```python
freq_Hz = 100.0
```

每次扫频会提取最接近 100 Hz 的点。随着时间推进，这些点组成：

```text
TimeInStep_s - Capacitance_F
```

曲线。

### 8.1 学习期

在时间达到 `max_time_threshold` 之前，算法只积累数据，不会触发停止。

示例：

```python
max_time_threshold=1000
```

表示前 1000 秒用于学习当前 step 的基线形态。

### 8.2 动态 time_threshold

如果初始化时：

```python
time_threshold=None
```

则每个充电/放电 step 都会动态计算自己的 `time_threshold`。

动态计算方式：

1. 截取 `0 ~ max_time_threshold` 的电容曲线。
2. 对曲线做简单平滑。
3. 尝试每一个可能分割点。
4. 分割点前用二次曲线拟合。
5. 分割点后用直线拟合。
6. 选择总误差最小的分割点。
7. 如果拟合 R2 达标，则分割点对应时间就是 `time_threshold`。

默认 R2 阈值：

```python
dynamic_min_r2=0.97
```

### 8.3 LLM 兜底

如果二段拟合不可靠，例如 R2 小于 0.97，会走视觉 LLM 兜底：

1. 把当前电容-时间曲线保存成临时图片。
2. 调用视觉模型。
3. 让模型判断末端近线性区域从什么时候开始。
4. 从模型回复中解析数字作为 `time_threshold`。
5. 如果请求失败、超时或解析失败，使用默认值 `200.0s`。

API key 当前支持三种来源：

1. 环境变量 `GEMINI_API_KEY`。
2. 环境变量 `ZETATECHS_API_KEY`。
3. 代码内置默认 key。

可选环境变量：

```text
GEMINI_VISION_MODEL
GEMINI_API_BASE
```

### 8.4 判断期

动态或固定 `time_threshold` 确定后，算法会使用：

```text
[time_threshold, max_time_threshold]
```

之间的一阶导数分布，计算箱线图上界作为触发阈值。

后续如果一阶导数连续超过该阈值 `min_seq_len` 次，就触发拐点：

```python
min_seq_len=5
```

触发后，`run_geis_scan(...)` 会停止当前通道，并返回：

```text
JUDGMENT_TRIGGERED
```

## 9. 每次充放电循环都会重新计算阈值

这一点很重要。

当前实现中，`run_geis_scan(...)` 开始时会自动调用：

```python
detector.reset_for_new_cycle()
```

如果 detector 初始化时 `time_threshold=None`，reset 后会恢复为 `None`。因此每个新的充电或放电 step 都会重新动态计算 `time_threshold`，不会沿用上一轮的阈值。

示例脚本里也进一步做了隔离：

```python
def make_judgment_info() -> dict:
    return {
        "detector": IncrementalElbowDetector(...),
        "freq_Hz": 100.0,
    }
```

充电和放电分别调用 `make_judgment_info()`，因此二者拥有独立 detector。

## 10. 停止原因

`run_geis_scan(...)` 可能返回以下停止原因：

```text
COMPLETED
TIMEOUT
VOLTAGE_CUTOFF
CAPACITY_CUTOFF
JUDGMENT_TRIGGERED
ERROR
```

含义：

- `COMPLETED`：仪器自己报告 STOP。
- `TIMEOUT`：超过 `max_duration_s`。
- `VOLTAGE_CUTOFF`：达到电压截止条件。
- `CAPACITY_CUTOFF`：达到容量截止条件。
- `JUDGMENT_TRIGGERED`：算法判断触发拐点。
- `ERROR`：连接、加载、采集或解析过程中发生错误。