"""示例入口脚本。

这个文件展示了当前重构后系统的典型调用方式：
1. 选择数据和日志保存目录。
2. 连接 BioLogic 电化学工作站并加载固件。
3. 配置一段 GEIS 充电和一段 GEIS 放电。
4. 在指定特征频率处计算电容，并用增量拐点检测决定是否提前停止。

后续如果要做 GUI 或批处理，建议复用这里的调用结构，而不是直接复制旧版大脚本。
"""

import logging
import time
import sys
import os
import tkinter as tk
from tkinter import filedialog

# 本项目自己的分层接口：硬件连接、协议执行、算法判断、日志配置分别放在不同模块。
from src.hardware.manager import DeviceManager
from src.protocols.geis_protocol import run_geis_scan
from src.algorithms.incremental_detector import IncrementalElbowDetector
from src.config import fixed_geis_params
from src.utils.logger import setup_logger

def main() -> None:
    # 1. --- 基础准备：让用户选择输出目录，并在同一目录下创建结构化日志文件。 ---
    root_for_dialog = tk.Tk()
    root_for_dialog.withdraw()
    base_filepath = filedialog.askdirectory(title="Select Folder to Save Log and Data Files", initialdir=os.getcwd())
    root_for_dialog.destroy()
    if not base_filepath:
        print("Operation cancelled. Exiting.")
        return

    log_file = os.path.join(base_filepath, f"performance_test_{int(time.time())}.log.json")
    setup_logger(log_file)
    
    # 2. --- 设备连接：DeviceManager 会负责查找 EC-Lab SDK、发现设备、连接并加载固件。 ---
    dm = None
    try:
        dm = DeviceManager()
        if not dm.setup_and_connect():
            logging.error("Failed to setup and connect to the device. Exiting.")
            return
    except (FileNotFoundError, RuntimeError, ImportError) as e:
        logging.critical(e, exc_info=True)
        sys.exit(1)
    except Exception as e:
        logging.critical(f"An unexpected error occurred during device setup: {e}", exc_info=True)
        sys.exit(1)

    # 3. --- 实验定义：当前示例默认使用第一个已插入通道。 ---
    if not dm.plugged_channels:
        logging.error("No channels are plugged into the device.")
        dm.disconnect()
        return
        
    channel_to_test = dm.plugged_channels[0]
    
    from kbio.kbio_types import I_RANGE

    # --- 通用 GEIS 参数 ---
    # 这些参数会和 fixed_geis_params 合并，再映射到 BioLogic 的 .ecc 技术参数。
    common_params = {
        'amplitude_I': 0.007, # 交流扰动电流幅值（1/10直流）
        'initial_freq': 100000.0,
        'final_freq': 1,
        'freq_points_total': 31,
        'I_range_val': getattr(I_RANGE, "I_RANGE_100mA").value # 电流量程需要覆盖 DC + AC 电流
    }

    # --- 充电参数：正电流表示充电。 ---
    charge_params = fixed_geis_params.copy()
    charge_params.update(common_params)
    charge_params['initial_I'] = 0.07 # 70mA DC charge current

    # --- 放电参数：负电流表示放电。 ---
    discharge_params = fixed_geis_params.copy()
    discharge_params.update(common_params)
    discharge_params['initial_I'] = -0.07 # -70mA DC discharge current

    def make_judgment_info() -> dict:
        """为每个充放电 step 创建独立判断器。

        time_threshold=None 表示每个 step 都会先学习到 max_time_threshold，
        然后动态计算本轮自己的 time_threshold；这样充电和放电不会共享上一轮阈值。
        """
        return {
            'detector': IncrementalElbowDetector(
                time_threshold=None,
                max_time_threshold=1000,
                diff_n=5,
                min_seq_len=5
            ),
            'freq_Hz': 100.0
        }

    # 4. --- 执行协议：run_geis_scan 内部会轮询仪器数据、实时写盘并检查停止条件。 ---
    try:
        # --- 第 1 段：充电，数据写入 Parquet，并启用拐点判断。 ---
        logging.info("--- Starting Test 1: Charge to Parquet with Judgment ---")
        parquet_filepath = os.path.join(base_filepath, f"ch{channel_to_test}_charge_data.parquet")
        
        stop_reason_charge, capacity_charge = run_geis_scan(
            dm=dm,
            channel=channel_to_test,
            params_to_use=charge_params,
            cycle_num=1,
            step_type_name="Charge_Parquet",
            experiment_start_time=time.time(),
            max_duration_s=36000,
            voltage_cutoff=('>=', 4.2),
            capacity_cutoff_mah=70,
            live_data_filepath=parquet_filepath,
            data_format='parquet',
            judgment_info=make_judgment_info(),
        )
        logging.info(f"Charge test finished. Reason: {stop_reason_charge}, Capacity: {capacity_charge:.2f} mAh")

        # 两个 step 之间稍作等待，给仪器状态和文件写入留出缓冲。
        logging.info("Waiting for 5 seconds before starting discharge...")
        time.sleep(5)

        # --- 第 2 段：放电，数据写入 CSV，并重新创建 detector 动态计算阈值。 ---
        logging.info("\n--- Starting Test 2: Discharge to CSV with Judgment ---")
        csv_filepath = os.path.join(base_filepath, f"ch{channel_to_test}_discharge_data.csv")


        stop_reason_discharge, capacity_discharge = run_geis_scan(
            dm=dm,
            channel=channel_to_test,
            params_to_use=discharge_params,
            cycle_num=2,
            step_type_name="Discharge_CSV",
            experiment_start_time=time.time(),
            max_duration_s=36000,
            voltage_cutoff=('<=', 2.5),
            capacity_cutoff_mah=70,
            live_data_filepath=csv_filepath,
            data_format='csv',
            judgment_info=make_judgment_info(),
        )
        logging.info(f"Discharge test finished. Reason: {stop_reason_discharge}, Capacity: {capacity_discharge:.2f} mAh")

    except KeyboardInterrupt:
        logging.info("Keyboard interrupt received. Stopping experiment.")
    except Exception as e:
        logging.error(f"An error occurred during the protocol run: {e}", exc_info=True)
    finally:
        # 5. --- 清理：无论正常结束、异常还是 Ctrl+C，都尽量停止通道并断开设备。 ---
        if dm:
            dm.disconnect()
        logging.info("Experiment finished.")

if __name__ == "__main__":
    main()
