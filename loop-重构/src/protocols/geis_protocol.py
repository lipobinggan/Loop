"""GEIS 协议执行逻辑。

本模块负责“单个 GEIS step”的完整生命周期：
加载 GEIS + LOOP technique、启动通道、轮询数据、实时保存、算法判断和截止条件检查。
这里保持过程式写法，方便和仪器实时状态一一对应。
"""

import time
import logging
import pandas as pd
from typing import Dict, Any, Tuple, List, Optional

# 项目内部分层：DeviceManager 负责设备，data_handler 负责解析/写盘，config 负责参数模板。
from src.hardware.manager import DeviceManager
from src.processing.data_handler import parse_data_chunk, append_to_csv, create_plotting_copy, ParquetWriter
from src.config import GEIS_parms_template, LOOP_parms_template, loop_values

try:
    import kbio.kbio_types as KBIO_TYPES
    from kbio.kbio_tech import make_ecc_parm
    from loguru import logger
except ImportError as e:
    logging.critical(f"Failed to import a required module (kbio or loguru): {e}")
    raise e

def run_geis_scan(
    # Required arguments
    dm: DeviceManager, 
    channel: int, 
    params_to_use: Dict[str, Any],
    cycle_num: int,
    step_type_name: str,
    experiment_start_time: float,
    max_duration_s: float, 
    voltage_cutoff: Tuple[str, float],
    # Optional arguments
    capacity_cutoff_mah: float = 0.0,
    judgment_info: Optional[Dict[str, Any]] = None,
    live_data_filepath: Optional[str] = None,
    data_format: str = 'parquet'
) -> Tuple[str, float]:
    """
    执行一个 GEIS 扫描 step。

    停止条件包括：
    - 仪器主动报告 STOP。
    - 达到最大运行时间。
    - 达到电压截止条件。
    - 达到容量截止条件。
    - 算法判断触发拐点。

    返回值为 (停止原因, 本 step 通过的容量 mAh)。
    """
    # 每个充电/放电 step 都重新学习自己的动态 time_threshold，避免沿用上一轮状态。
    if judgment_info and judgment_info.get("detector") and hasattr(judgment_info["detector"], "reset_for_new_cycle"):
        judgment_info["detector"].reset_for_new_cycle()

    # 1. 加载 technique。
    # GEIS 负责一次扫频；LOOP 负责让仪器不断重复 GEIS，直到 Python 侧主动停止。
    try:
        if not dm.api or not dm.device_plugin:
            raise RuntimeError("DeviceManager is not properly connected or initialized.")
            
        # 只把 GEIS_parms_template 认识的字段传给仪器，业务字段留在 Python 侧使用。
        geis_params = [make_ecc_parm(dm.api, GEIS_parms_template[k], v, 0) for k, v in params_to_use.items() if k in GEIS_parms_template]
        loop_params = [make_ecc_parm(dm.api, LOOP_parms_template[k], v) for k, v in loop_values.items()]
        
        dm.load_technique(channel, dm.device_plugin.geis_ecc_filename, geis_params, is_first=True, is_last=False)
        dm.load_technique(channel, dm.device_plugin.loop_ecc_filename, loop_params, is_first=False, is_last=True)
        logger.info(f"CH{channel} - Technique loaded for {step_type_name} (Cycle {cycle_num}).")
    except Exception as e:
        logger.error(f"CH{channel} - Failed to build/load technique: {e}", exc_info=True)
        return "ERROR", 0.0

    # 2. 启动通道。step_start_time 用于计算 TimeInStep_s 和容量。
    step_start_time = time.time()
    if not dm.start_channel(channel):
        return "ERROR", 0.0

    # 3. 准备实时监控循环。
    # this_scan_ac_data 保存当前 step 已解析的数据点，用于取最新电压/时间做截止判断。
    this_scan_ac_data: List[Dict[str, Any]] = []
    capacity_passed_mah = 0.0
    
    writer: Optional[ParquetWriter] = None
    if live_data_filepath:
        if data_format == 'parquet':
            # ParquetWriter 会在第一次写入时根据 DataFrame 推断 schema。
            writer = ParquetWriter(live_data_filepath)
        elif data_format != 'csv':
            logger.warning(f"Unknown data_format '{data_format}'. Defaulting to CSV.")

    try:
        while True:
            t_cycle_start = time.perf_counter()

            # --- T3: 数据采集与解析 ---
            # GetData 返回 KBIO 原始缓冲区；parse_data_chunk 只提取 GEIS 有效行。
            _, di, db = dm.get_data(channel)
            t_after_get_data = time.perf_counter()
            
            new_points: List[Dict[str, Any]] = []
            if di and di.NbRows > 0:
                new_points = parse_data_chunk(dm.api, di, db, cycle_num, experiment_start_time, step_start_time, step_type_name)
            t_after_parse = time.perf_counter()

            # --- T4: 数据后处理与写盘 ---
            if new_points:
                # 使用恒定 DC 电流估算本 step 容量，单位换算：
                # A * s = C，1 mAh = 3.6 C，因此除以 3.6。
                dc_current_A = abs(params_to_use.get('initial_I', 0.0))
                for point in new_points:
                    time_in_step = point.get('TimeInStep_s', 0.0)
                    point['StepCapacity_mAh'] = (dc_current_A * time_in_step) / 3.6
                
                this_scan_ac_data.extend(new_points)

                if live_data_filepath:
                    # 实时数据既可写 Parquet，也可写 CSV；同时生成 _copy 文件供绘图程序读取。
                    if data_format == 'parquet' and writer:
                        writer.write_table(new_points)
                    else:
                        append_to_csv(new_points, live_data_filepath)
                    create_plotting_copy(live_data_filepath)
            t_after_storage = time.perf_counter()

            # --- T5: 算法判断 ---
            if judgment_info and new_points:
                detector = judgment_info['detector']
                df_scan = pd.DataFrame(new_points)
                char_freq = judgment_info['freq_Hz']
                # 一次 GEIS 扫频会产生多个频率点。算法只看接近特征频率的电容序列，
                # 这样不同扫频循环之间形成 “时间-电容” 曲线。
                candidates = df_scan[df_scan['Frequency_Hz'].between(char_freq - 1.0, char_freq + 1.0)]

                if not candidates.empty:
                    # 如果窗口内有多个点，选离目标特征频率最近的那一个。
                    closest = candidates.iloc[(candidates['Frequency_Hz'] - char_freq).abs().argsort()[:1]].iloc[0]
                    if detector.add_point(closest['TimeInStep_s'], closest['Capacitance_F'], cycle_num=cycle_num):
                        logger.info(f"CH{channel} - Judgment function returned True. Stopping scan.")
                        dm.stop_channel(channel)
                        return "JUDGMENT_TRIGGERED", capacity_passed_mah
                
            t_after_judgment = time.perf_counter()

            # --- 性能日志 ---
            # 这些字段会进入 loguru 的结构化日志，后续可用于定位采集/写盘/算法耗时。
            logger.bind(perf={
                "t3_get_data_ms": (t_after_get_data - t_cycle_start) * 1000,
                "t3_parse_ms": (t_after_parse - t_after_get_data) * 1000,
                "t4_storage_ms": (t_after_storage - t_after_parse) * 1000,
                "t5_judgment_ms": (t_after_judgment - t_after_storage) * 1000,
                "total_cycle_ms": (t_after_judgment - t_cycle_start) * 1000,
                "num_points": len(new_points)
            }).debug("Protocol cycle performance metrics.")

            # --- 实时状态与截止条件检查 ---
            live_cv = dm.get_current_values(channel)
            if not live_cv: 
                logger.error(f"CH{channel} - Failed to get current values.")
                dm.stop_channel(channel)
                return "ERROR", capacity_passed_mah
            
            # 这里的容量是按恒流近似估算的运行容量，用于在线截止判断。
            capacity_passed_mah = (abs(params_to_use.get('initial_I', 0.0)) * (time.time() - step_start_time)) / 3.6

            if live_cv.State == KBIO_TYPES.PROG_STATE.STOP.value:
                logger.info(f"CH{channel} - Scan completed normally (instrument reported STOP).")
                return "COMPLETED", capacity_passed_mah

            if capacity_cutoff_mah > 0 and capacity_passed_mah >= capacity_cutoff_mah:
                logger.info(f"CH{channel} - Capacity cutoff met ({capacity_passed_mah:.2f} mAh >= {capacity_cutoff_mah:.2f} mAh). Stopping.")
                dm.stop_channel(channel)
                return "CAPACITY_CUTOFF", capacity_passed_mah

            if len(this_scan_ac_data) > 0:
                latest_point = this_scan_ac_data[-1]
                
                if max_duration_s > 0 and latest_point['TimeInStep_s'] > max_duration_s:
                    logger.warning(f"CH{channel} - Max duration ({max_duration_s}s) reached. Stopping.")
                    dm.stop_channel(channel)
                    return "TIMEOUT", capacity_passed_mah

                op, val = voltage_cutoff
                if voltage_cutoff != ('=', 0.0):
                    # 电压截止使用最新解析出的 GEIS DC 分量，而不是 CurrentValues 中的瞬时值。
                    ewe = latest_point['Ewe_V_DC_component']
                    if (op == '>=' and ewe >= val) or (op == '<=' and ewe <= val):
                        logger.info(f"CH{channel} - Voltage cutoff met ({ewe:.4f}V {op} {val}V). Stopping.")
                        dm.stop_channel(channel)
                        return "VOLTAGE_CUTOFF", capacity_passed_mah
            
            # 轮询间隔不要太短，否则 Python 侧会浪费 CPU；也不能太长，否则停止条件响应变慢。
            time.sleep(0.1)

    except Exception as e:
        logger.error(f"An unhandled exception occurred in protocol loop: {e}", exc_info=True)
        dm.stop_channel(channel)
        return "ERROR", capacity_passed_mah
    finally:
        # Parquet 文件必须 close 才能写出完整 footer，否则后续读取会失败。
        if writer:
            writer.close()
