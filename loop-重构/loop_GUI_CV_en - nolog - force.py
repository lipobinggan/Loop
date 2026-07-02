""" 
GUI v1.7_en
    - (Internationalization) Translated all user interface elements to English.
    - (debug) Capacity

GUI v1.7
    - (Feature) Added "Cutoff Capacity (mAh)" as a new termination condition in both regular and regulation parameters.
    - (Feature) Implemented runtime capacity accumulation to stop the step when the cutoff capacity is reached.
    - (Feature) Implemented "incremental capacity" logic for regulation steps to ensure the total target capacity is met.
    - (Usability) Updated the main interface's parameter summary to display the capacity cutoff condition.
"""
import sys
import time
import os
import array
import pandas as pd
import numpy as np
import logging
import threading
import json
from sklearn.linear_model import LinearRegression
import tkinter as tk
from tkinter import ttk, filedialog, scrolledtext, messagebox
import copy
from queue import Queue, Empty
import shutil
import matplotlib.pyplot as plt
import base64
import requests
import concurrent.futures
import re
import tempfile
# ----------------

try:
    from kbio.kbio_api import KBIO_api
    import kbio.kbio_types as KBIO_TYPES
    from kbio.kbio_tech import ECC_parm, make_ecc_parm, make_ecc_parms
    from kbio.tech_types import TECH_ID
except ImportError as e:
    print(f"CRITICAL ERROR: Failed to import kbio package: {e}")
    sys.exit(1)

#------------------------------------------------------------------------------#
# --- Global Configuration ---
EC_LAB_DEV_PKG_PATH = "D:/Software/EC-Lab Development Package/EC-Lab Development Package/"
ECLIB_DLL_NAME = "EClib64.dll" if KBIO_TYPES.c_is_64b else "EClib.dll"
BLFIND_DLL_NAME = "blfind64.dll" if KBIO_TYPES.c_is_64b else "blfind.dll"
KERNEL_BIN_NAME = "kernel.bin"
XLX_FILE_NAME = "Vmp_ii_0437_a6.xlx"
GEIS_ECC_FILENAME_ONLY = "geis.ecc"
LOOP_ECC_FILENAME_ONLY = "loop.ecc"
CA_ECC_FILENAME_ONLY = "ca.ecc"

ECLIB_FULL_PATH = os.path.join(EC_LAB_DEV_PKG_PATH, ECLIB_DLL_NAME)
BLFIND_FULL_PATH = os.path.join(EC_LAB_DEV_PKG_PATH, BLFIND_DLL_NAME)
KERNEL_BIN_FULL_PATH = os.path.join(EC_LAB_DEV_PKG_PATH, KERNEL_BIN_NAME)
XLX_FILE_FULL_PATH = os.path.join(EC_LAB_DEV_PKG_PATH, XLX_FILE_NAME)

GEIS_TECHNIQUE_ID_VAL = TECH_ID.GEIS.value
CA_TECHNIQUE_ID_VAL = TECH_ID.CA.value
target_usb_index = 0
# --- LLM 配置 ---
GEMINI_API_KEY = "sk-gZ8NVw28b0FIJ6MrwPOonOXIrUFOcj6MvyDwmnv4FgRXBpal"  
LLM_TIMEOUT = 60  # 设置全局超时时间
# ----------------

# --- GEIS Parameters ---
GEIS_parms_template = {
    'vs_initial':      ECC_parm("vs_initial", bool), 
    'vs_final':        ECC_parm("vs_final", bool),
    'initial_I':       ECC_parm("Initial_Current_step", float), 
    'final_I':         ECC_parm("Final_Current_step", float),
    'duration_step':   ECC_parm("Duration_step", float), 
    'step_nb':         ECC_parm("Step_number", int),
    'record_dt':       ECC_parm("Record_every_dT", float), 
    'record_dE':       ECC_parm("Record_every_dE", float),
    'final_freq':      ECC_parm("Final_frequency", float), 
    'initial_freq':    ECC_parm("Initial_frequency", float),
    'sweep_type':      ECC_parm("sweep", bool), 
    'amplitude_I':     ECC_parm("Amplitude_Current", float),
    'freq_points_total':ECC_parm("Frequency_number", int), 
    'average_N':       ECC_parm("Average_N_times", int),
    'correction_mode': ECC_parm("Correction", bool), 
    'wait_steady':     ECC_parm("Wait_for_steady", float),
    'I_range_val':     ECC_parm("I_Range", int), 
    'E_range_val':     ECC_parm("E_Range", int),
    'bandwidth_val':   ECC_parm("Bandwidth", int)
}

CA_parms_template = {
    'Voltage_step':    ECC_parm("Voltage_step", float),
    'Duration_step':   ECC_parm("Duration_step", float),
    'Step_number':     ECC_parm("Step_number", int),
    'Record_every_dT': ECC_parm("Record_every_dT", float),
    'Record_every_dI': ECC_parm("Record_every_dI", float),
    'vs_initial':      ECC_parm("vs_initial", bool),
    'N_Cycles':        ECC_parm("N_Cycles", int),
    'I_range_val':     ECC_parm("I_Range", int), 
    'E_range_val':     ECC_parm("E_Range", int),
    'bandwidth_val':   ECC_parm("Bandwidth", int)
}

LOOP_parms_template = {
    'loop_N_times':    ECC_parm("loop_N_times", int),
    'protocol_number': ECC_parm("protocol_number", int)
}

fixed_geis_params = {
    'vs_initial': False, 
    'vs_final': False, 
    'duration_step': 0.0, 
    'step_nb': 0,
    'record_dt': 0.0, 
    'record_dE': 0.0, 
    'sweep_type': False,
    'correction_mode': False, 
    'average_N': 2, 
    'wait_steady': 0.02,
    'E_range_val': KBIO_TYPES.E_RANGE.E_RANGE_10V.value,
    'bandwidth_val': KBIO_TYPES.BANDWIDTH.BW_5.value,
}

loop_values ={
    'loop_N_times': -1,
    'protocol_number': 0
}

# ─────────────────────────────────────────────────────────────────────────────
# Helper functions
# ─────────────────────────────────────────────────────────────────────────────
def smooth_cs(Cs: np.ndarray, average_window_size: int) -> np.ndarray:
    return pd.Series(Cs).rolling(window=average_window_size, 
                                 min_periods=1, 
                                 center=False).mean().to_numpy()

def compute_slope(x: np.ndarray, y: np.ndarray, diff_n: int) -> np.ndarray:
    slopes = np.full_like(y, fill_value=np.nan, dtype=float)
    model = LinearRegression()
    for i in range(diff_n, len(y) + 1):
        xi = x[i-diff_n:i].reshape(-1, 1)
        yi = y[i-diff_n:i]
        model.fit(xi, yi)
        slopes[i-1] = model.coef_[0]
    return slopes

def get_boxplot_upper(arr: np.ndarray, factor: float = 1) -> float:
    q1, q3 = np.percentile(arr, [25, 75])
    return q3 + factor * (q3 - q1)

# ─────────────────────────────────────────────────────────────────────────────
# Detector returns three masks
# ─────────────────────────────────────────────────────────────────────────────
class ElbowDetector:
    def __init__(self, time_threshold=None, max_time_threshold=600.0, diff_n=5,
                 average_window_size=1, change_threshold_pct=10, min_seq_len=5):
        self.time_threshold = time_threshold
        self.max_time_threshold = max_time_threshold
        self.diff_n = diff_n
        self.average_window_size = average_window_size
        self.change_threshold_pct = change_threshold_pct
        self.min_seq_len = min_seq_len
        logging.info(f"ElbowDetector initialized with: diff_n={self.diff_n}, min_seq_len={self.min_seq_len}")

    def detect(self, data: np.ndarray) -> dict:
        times  = data[:, 0]
        Cs_raw = data[:, 1]

        if np.all(times < self.max_time_threshold):
            return self._empty()

        mask      = (times >= self.time_threshold)
        t_all     = times[mask]
        Cs_all    = Cs_raw[mask]
        if len(Cs_all) < self.diff_n:
            return self._empty()

        order     = np.argsort(t_all)
        t_all     = t_all[order]
        Cs_all    = Cs_all[order]

        Cs_smooth   = smooth_cs(Cs_all, self.average_window_size)
        Cs_clamped  = Cs_smooth.copy()
        for i in range(self.diff_n, len(Cs_clamped)):
            delta = (Cs_smooth[i] - Cs_smooth[i-self.diff_n]) / Cs_smooth[i-self.diff_n]
            delta = np.clip(delta, -self.change_threshold_pct, self.change_threshold_pct)
            Cs_clamped[i] = Cs_clamped[i-self.diff_n] * (1 + delta)

        first_deriv  = compute_slope(t_all, Cs_clamped, self.diff_n)
        second_deriv = compute_slope(t_all, np.nan_to_num(first_deriv), self.diff_n)

        box_mask = (t_all <= self.max_time_threshold)
        f_valid  = first_deriv[box_mask]
        s_valid  = second_deriv[box_mask]
        f_valid  = f_valid[~np.isnan(f_valid)]
        s_valid  = s_valid[~np.isnan(s_valid)]
        if len(f_valid) == 0 or len(s_valid) == 0:
            return self._empty()

        upper_f = get_boxplot_upper(f_valid)
        upper_s = get_boxplot_upper(s_valid)

        mask_f = first_deriv  > upper_f
        mask_s = second_deriv > upper_s

        raw_mb = mask_f.copy() 
        mask_both = np.zeros_like(raw_mb, dtype=bool)
        run = 0
        for i, flag in enumerate(raw_mb):
            if flag:
                run += 1
            else:
                if run >= self.min_seq_len:
                    mask_both[i-run : i] = True
                run = 0
        if run >= self.min_seq_len:
            mask_both[len(raw_mb)-run : ] = True

        max_run = run = 0
        for flag in mask_both:
            if flag:
                run += 1
                if run > max_run:
                    max_run = run
            else:
                run = 0

        first_time = last_time = False
        for idx in range(len(mask_both) - self.min_seq_len + 1):
            if mask_both[idx:idx + self.min_seq_len].all():
                if not first_time:
                    first_time = t_all[idx]
                j = idx + self.min_seq_len
                while j < len(mask_both) and mask_both[j]:
                    j += 1
                last_time = t_all[j - 1]

        logging.info(f"First elbow at {first_time:.2f} s, last elbow at {last_time:.2f} s")

        return {
            't_all':        t_all,
            'Cs_clamped':   Cs_clamped,
            'first_deriv':  first_deriv,
            'second_deriv': second_deriv,
            'upper_f':      upper_f,
            'upper_s':      upper_s,
            'mask_f':       mask_f,
            'mask_s':       mask_s,
            'mask_both':    mask_both,
            'run_exceed':   max_run>=self.min_seq_len
        }

    def _empty(self):
        return {k: None for k in (
            't_all','Cs_clamped','first_deriv','second_deriv',
            'upper_f','upper_s','mask_f','mask_s','mask_both','run_exceed')}

# ─────────────────────────────────────────────────────────────────────────────
# LLM 视觉分析模块 (Fallback)
# ─────────────────────────────────────────────────────────────────────────────
def generate_llm_input_image(times: np.ndarray, cs: np.ndarray, cycle_num: int, max_time: float, save_path: str):
    plt.figure(figsize=(8, 6))
    plt.plot(times, cs, color='blue', linewidth=2, label='Capacitance (Cs)')
    plt.title(f'Cycle {cycle_num} - Capacitance vs Time (0-{max_time}s)', fontsize=14)
    plt.xlabel('Time (s)', fontsize=12)
    plt.ylabel('Capacitance (F)', fontsize=12)
    plt.grid(True, linestyle='--', alpha=0.7)
    plt.legend(loc='lower right')
    plt.tight_layout()
    plt.savefig(save_path, dpi=150)
    plt.close()

def call_vision_api(image_path: str, prompt: str) -> str:
    with open(image_path, "rb") as image_file:
        base64_image = base64.b64encode(image_file.read()).decode('utf-8')

    url = f"https://api.zetatechs.com/v1beta/models/gemini-3.1-pro-preview:generateContent?key={GEMINI_API_KEY}"
    headers = {'Content-Type': 'application/json'}

    payload = {
        "contents": [{
            "parts":[
                {"text": prompt},
                {
                    "inline_data": {
                        "mime_type": "image/png",
                        "data": base64_image
                    }
                }
            ]
        }],
        "generationConfig": {
            "temperature": 0.1, 
        }
    }

    response = requests.post(url, headers=headers, json=payload, timeout=LLM_TIMEOUT - 5)
    response.raise_for_status() 
    data = response.json()
    
    try:
        result_text = data["candidates"][0]["content"]["parts"][0]["text"]
        return result_text
    except (KeyError, IndexError):
        raise ValueError("API 响应格式异常")

def nlp_baseline_solution(image_path: str, cycle_num: int) -> float:
    """当 R2 < 0.97 时触发的 LLM 兜底方案。"""
    prompt = (
        "Check whether the curve develops a nearly straight-line region toward the end. "
        "Identify the time at which the end segment begins to appear approximately linear. "
        "Ignore small local fluctuations, noise, or minor dips near the end, and base the "
        "judgment on the overall end-trend rather than subtle local changes. "
        "Return a single estimated start time for the near-linear region. ONLY return a number."
    )
    
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(call_vision_api, image_path, prompt)
        try:
            llm_response_text = future.result(timeout=LLM_TIMEOUT)
            logging.info(f"  [LLM] 原始回复: '{llm_response_text.strip()}'")
            
            match = re.search(r'\d+\.?\d*', llm_response_text)
            if match:
                result_time = float(match.group())
                logging.info(f"  [LLM] 成功解析出基线时间: {result_time}s")
                return result_time
            else:
                logging.warning("  [LLM] 无法从回复中解析出数字，使用默认值 200.0s。")
                return 200.0
                
        except concurrent.futures.TimeoutError:
            logging.warning(f"  [LLM] 请求超时 ({LLM_TIMEOUT}s)，使用默认值 200.0s。")
            return 200.0
        except requests.exceptions.RequestException as e:
            logging.error(f"  [LLM] 网络请求失败: {e}")
            return 200.0
        except Exception as e:
            logging.error(f"  [LLM] 发生未知错误: {e}，使用默认值 200.0s。")
            return 200.0

def _calculate_dynamic_time_threshold(x: np.ndarray, y: np.ndarray, cycle_num: int, max_time: float) -> float:
    """使用二段拟合计算最佳分割点作为 time_threshold"""
    y = smooth_cs(y,5)
    
    # 内部闭包：处理图片生成、LLM调用和临时文件清理
    def trigger_llm():
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            img_path = tmp.name
        try:
            generate_llm_input_image(x, y, cycle_num, max_time, img_path)
            return nlp_baseline_solution(img_path, cycle_num)
        finally:
            if os.path.exists(img_path):
                os.remove(img_path) # 确保阅后即焚，不留垃圾文件
    
    if len(x) < 10:
        return 200
        
    best_sse = float('inf')
    best_bp = -1
    
    sst = np.sum((y - np.mean(y)) ** 2)
    if sst == 0:
        return 200

    for bp in range(5, len(x) - 5):
        x1, y1 = x[:bp], y[:bp]
        x2, y2 = x[bp:], y[bp:]

        c1 = np.polyfit(x1, y1, 2)
        c2 = np.polyfit(x2, y2, 1)

        pred1 = np.polyval(c1, x1)
        pred2 = np.polyval(c2, x2)

        sse = np.sum((y1 - pred1) ** 2) + np.sum((y2 - pred2) ** 2)
        
        if sse < best_sse:
            best_sse = sse
            best_bp = bp
            
    r2 = 1 - (best_sse / sst)
    
    if r2 < 0.97 or best_bp == -1:
        logging.warning(f"Dynamic fit R2 ({r2:.4f}) below 0.97. Falling back to LLM.")
        return trigger_llm()
        
    dynamic_time = x[best_bp]
    logging.info(f"Dynamic time_threshold successfully calculated: {dynamic_time:.2f}s (R2={r2:.4f})")
    return dynamic_time
    
def judge_battery_state_wrapper(data_df: pd.DataFrame, detector: ElbowDetector) -> bool:
    if data_df.empty or not all(col in data_df.columns for col in ['Time_s', 'Capacitance_F', 'CycleNum']):
        logging.warning("  [Judge] empty or malformed input for detector")
        return False

     # 1. 检查是否需要动态计算 time_threshold
    if getattr(detector, 'time_threshold', None) is None:
        times = data_df['Time_s'].to_numpy(dtype=float)
        # 只有当数据时间达到了 max_time_threshold 时，才进行拟合计算
        if np.max(times) >= detector.max_time_threshold:
            # 截取 max_time_threshold 之前的数据进行拟合 (使用原始电容)
            mask = times <= detector.max_time_threshold
            x_fit = times[mask]
            y_fit = data_df['Capacitance_F'].to_numpy(dtype=float)[mask]
            cycle_num = int(data_df['CycleNum'].iloc[0])
            
            dynamic_th = _calculate_dynamic_time_threshold(x_fit, y_fit, cycle_num, detector.max_time_threshold)
            detector.time_threshold = dynamic_th
        else:
            # 数据还不够 max_time_threshold，无法计算阈值，自然也无法判断拐点
            return False
        
    data_np = data_df[['Time_s', 'Capacitance_F']].values
    analysis_result = detector.detect(data_np)

    trigger = bool(analysis_result.get('run_exceed', False))

    if trigger:
        logging.warning("  [Judge] TRIGGER! ElbowDetector run_exceed is True.")
    return trigger

def calculate_capacitance(frequency, z_imag_ohm):
    if frequency > 0: 
        return -1 / (2 * np.pi * frequency * z_imag_ohm)
    return float('nan')

def append_to_csv(data_list, file_path):
    if not data_list: 
        return
    
    try:
        df_to_append = pd.DataFrame(data_list)
        file_is_empty = not os.path.exists(file_path) or os.path.getsize(file_path) == 0
        df_to_append.to_csv(file_path, mode='a', header=file_is_empty, index=False, encoding='utf-8-sig')
    except Exception as e: 
        logging.error(f"Failed to append data to {file_path}: {e}", exc_info=True)

def process_and_store_data(api: KBIO_api, cv: KBIO_TYPES.CurrentValues, di: KBIO_TYPES.DataInfo, db: array.array,
                           cycle_info: dict, experiment_start_time: float, step_start_time: float,
                           live_data_csv_path: str):
    status_name = KBIO_TYPES.PROG_STATE(cv.State).name
    tech_name = TECH_ID(di.TechniqueID).name
    # logging.debug(f"  CH{cycle_info['channel']} - Processing Data ({cycle_info['type']} Cycle {cycle_info['num']}): Status={status_name}, Rows={di.NbRows}")
    
    newly_parsed_points = []
    for r in range(di.NbRows):
        base_idx = r * di.NbCols
        if di.TechniqueID == GEIS_TECHNIQUE_ID_VAL and di.ProcessIndex == 1 and di.NbCols >= 15:
            freq = api.ConvertNumericIntoSingle(db[base_idx + 0])
            mod_I = api.ConvertNumericIntoSingle(db[base_idx + 2])
            phase_rad = api.ConvertNumericIntoSingle(db[base_idx + 3])
            ewe_dc = api.ConvertNumericIntoSingle(db[base_idx + 4])
            i_dc = api.ConvertNumericIntoSingle(db[base_idx + 5])
            
            if mod_I != 0 and np.isfinite(mod_I):
                mod_E = api.ConvertNumericIntoSingle(db[base_idx + 1])
                mod_Z = mod_E / mod_I
                z_real = mod_Z * np.cos(phase_rad)
                z_imag = mod_Z * np.sin(phase_rad)
                capacitance = calculate_capacitance(freq, z_imag)
            else:
                z_real = z_imag = capacitance = float('nan')
            
            parsed_row = {
                'TotalTestTime_s': time.time() - experiment_start_time,
                'Type': cycle_info['type'],
                'CycleNum': cycle_info['num'],
                'TimeInStep_s': time.time() - step_start_time,
                'Frequency_Hz': freq,
                'Z_real_ohm': z_real,
                'Z_imag_ohm': z_imag,
                'Capacitance_F': capacitance,
                'Ewe_V_DC_component': ewe_dc,
                'I_A_DC_component': i_dc,
            }
            newly_parsed_points.append(parsed_row)
        
        elif di.TechniqueID == CA_TECHNIQUE_ID_VAL and di.NbCols >=3:
            ewe_dc = api.ConvertNumericIntoSingle(db[base_idx + 2])
            i_dc = api.ConvertNumericIntoSingle(db[base_idx + 3])

            parsed_row = {
                'TotalTestTime_s': time.time() - experiment_start_time,
                'Type': cycle_info['type'],
                'CycleNum': cycle_info['num'],
                'TimeInStep_s': time.time() - step_start_time,
                # Fill AC specific fields with NaN to keep CSV schema consistent
                'Frequency_Hz': float('nan'),
                'Z_real_ohm': float('nan'),
                'Z_imag_ohm': float('nan'),
                'Capacitance_F': float('nan'),
                'Ewe_V_DC_component': ewe_dc,
                'I_A_DC_component': i_dc,
            }
            newly_parsed_points.append(parsed_row)

    
    if newly_parsed_points:
        append_to_csv(newly_parsed_points, live_data_csv_path)

        try:
            base, ext = os.path.splitext(live_data_csv_path)
            plotting_copy_csv_path = base + "_copy" + ext
            temp_plotting_file = plotting_copy_csv_path + ".tmp"

            shutil.copy(live_data_csv_path, temp_plotting_file)
            os.replace(temp_plotting_file, plotting_copy_csv_path)
        except Exception as e:
            logging.warning(f"Could not create/update copy for plotting: {e}")

    return newly_parsed_points

def run_single_geis_scan(api: KBIO_api, conn_id: int, channel: int, params_to_use: dict, templates: dict,
                         cycle_info: dict, experiment_start_time: float,
                         step_maxtime_s: float, voltage_cutoff_check: tuple,
                         cutoff_capacity_mah: float = 0.0,
                         judgment_func_info: dict = None, live_data_csv_path: str = None, 
                         judgment_data_csv_path: str = None, judgment_data_buffer: list = None):
    try:
        kbio_params_list = [make_ecc_parm(api, templates[k], v, 0) for k, v in params_to_use.items() if k in templates]
        loop_parms_list = [make_ecc_parm(api, LOOP_parms_template[k], v) for k, v in loop_values.items()]
        ecc_params = make_ecc_parms(api, *kbio_params_list)
        loop_ecc_params = make_ecc_parms(api, *loop_parms_list)
        api.LoadTechnique(conn_id, channel, GEIS_ECC_FILENAME_ONLY, ecc_params, first=True, last=False, display=False)
        api.LoadTechnique(conn_id, channel, LOOP_ECC_FILENAME_ONLY, loop_ecc_params, first=False, last= True, display=False)
        logging.info(f"  CH{channel} - Technique loaded for scan ({cycle_info['type']} Cycle {cycle_info['num']}).")
    except Exception as e: 
        logging.error(f"  CH{channel} - Failed to build/load technique: {e}", exc_info=True)
        return "ERROR", [], 0.0
    
    try:
        step_start_time = time.time()
        api.StartChannel(conn_id, channel)
        logging.info(f"  CH{channel} - Scan started.")
    except Exception as e: 
        logging.error(f"  CH{channel} - Failed to start scan: {e}", exc_info=True)
        return "ERROR", [], 0.0
    
    this_scan_ac_data = []
    total_charge_passed_As = 0.0
    initial_I = params_to_use['initial_I']
    
    while True:
        cv, di, db = api.GetData(conn_id, channel)
        if di and di.NbRows > 0:
            new_points = process_and_store_data(api, cv, di, db, cycle_info, experiment_start_time, step_start_time, live_data_csv_path)
            this_scan_ac_data.extend(new_points)
            
            if judgment_func_info:
                df_scan = pd.DataFrame(new_points)
                char_freq = judgment_func_info['freq_Hz']
                candidates = df_scan[(df_scan['Frequency_Hz'] >= char_freq - 1.0) & (df_scan['Frequency_Hz'] <= char_freq + 1.0)]
                    
                if not candidates.empty:
                    closest = candidates.iloc[(candidates['Frequency_Hz'] - char_freq).abs().argsort()[:1]].iloc[0]
                    new_jp = {
                        'CycleNum': closest['CycleNum'], 
                        'Time_s': closest['TimeInStep_s'], 
                        'Capacitance_F': closest['Capacitance_F']
                    }
                    
                    judgment_data_buffer.append(new_jp)
                    df_for_judgment = pd.DataFrame(judgment_data_buffer)
                    logging.debug(f"CH{channel} - [DEBUG] judge buffer:{df_for_judgment}")

                    logging.info(f"  CH{channel} - [DEBUG] Judgment buffer has {len(df_for_judgment)} points")

                    if judgment_func_info['func'](df_for_judgment, judgment_func_info['detector']):
                        logging.info(f"  CH{channel} - Judgment function returned True. Stopping scan for regulation.")
                        api.StopChannel(conn_id, channel)
                        
                        judgment_data_buffer.clear()

                        return "JUDGMENT_TRIGGERED", this_scan_ac_data, total_charge_passed_As/3.6
                    else: 
                        logging.info(f"  CH{channel} - judgment return false {new_jp['Time_s']:.3f}s, cycle {new_jp['CycleNum']}")
        
        live_cv = api.GetCurrentValues(conn_id, channel)
        if not live_cv: 
            logging.error("Failed to get current values.")
            api.StopChannel(conn_id, channel)
            return "ERROR", this_scan_ac_data, total_charge_passed_As/3.6
        # logging.debug(f"  [Live Status] Ewe: {live_cv.Ewe:.4f} V, I: {live_cv.I:.4e} A, State: {KBIO_TYPES.PROG_STATE(live_cv.State).name}")

        total_charge_passed_As = abs(initial_I) * (time.time() - step_start_time)

        cutoff_As = cutoff_capacity_mah * 3.6
        if total_charge_passed_As >= cutoff_As:
            charge_passed_mah = total_charge_passed_As / 3.6
            logging.info(f"  CH{channel} - Capacity cutoff met ({charge_passed_mah:.2f} mAh >= {cutoff_capacity_mah:.2f} mAh). Stopping scan.")
            api.StopChannel(conn_id, channel)
            return "CAPACITY_CUTOFF", this_scan_ac_data, charge_passed_mah

        if len(this_scan_ac_data) > 0:
            if this_scan_ac_data[-1]['TimeInStep_s'] > step_maxtime_s:
                logging.warning(f"GEIS Step max time ({step_maxtime_s}s) reached. Stopping channel.")
                api.StopChannel(conn_id, channel)
                return "TIMEOUT", this_scan_ac_data, total_charge_passed_As/3.6
            
            op, val = voltage_cutoff_check
            if (op == '>=' and this_scan_ac_data[-1]['Ewe_V_DC_component'] >= val) or (op == '<=' and (this_scan_ac_data[-1]['Ewe_V_DC_component'] <= val and this_scan_ac_data[-1]['Ewe_V_DC_component'] > 1.5)):
                logging.info(f"GEIS Voltage cutoff met ({this_scan_ac_data[-1]['Ewe_V_DC_component']:.4f}V {op} {val}V). Stopping scan.")
                api.StopChannel(conn_id, channel)
                return "VOLTAGE_CUTOFF", this_scan_ac_data, total_charge_passed_As/3.6
                
        if live_cv.State == KBIO_TYPES.PROG_STATE.STOP.value:
            logging.info(f"  CH{channel} - Scan completed normally (instrument reported STOP).")
            return "COMPLETED_SINGLE_SCAN", this_scan_ac_data, total_charge_passed_As/3.6

def run_single_cv_scan(api: KBIO_api, conn_id: int, channel: int, params_to_use: dict,
                       cycle_info: dict, experiment_start_time: float, cutoff_I: float,
                       step_maxtime_s: float, live_data_csv_path: str):
    """
    Executes a single Constant Voltage (CA) scan.
    Stops ONLY when the absolute current drops below cutoff_I.
    """
    try:
        # Load CA parameters
        kbio_params_list = [make_ecc_parm(api, CA_parms_template[k], v, 0) for k, v in params_to_use.items() if k in CA_parms_template]
        ecc_params = make_ecc_parms(api, *kbio_params_list)
        
        api.LoadTechnique(conn_id, channel, CA_ECC_FILENAME_ONLY, ecc_params, first=True, last=True, display=False)
        logging.info(f"  CH{channel} - Technique loaded for CV Regulation (Cycle {cycle_info['num']}).")
    except Exception as e: 
        logging.error(f"  CH{channel} - Failed to build/load CA technique: {e}", exc_info=True)
        return "ERROR"
    
    try:
        step_start_time = time.time()
        api.StartChannel(conn_id, channel)
        logging.info(f"  CH{channel} - CV Scan started. Target Cutoff Current: {cutoff_I:.4e} A")
    except Exception as e: 
        logging.error(f"  CH{channel} - Failed to start CV scan: {e}", exc_info=True)
        return "ERROR"
    
    while True:
        cv, di, db = api.GetData(conn_id, channel)
        if di and di.NbRows > 0:
            process_and_store_data(api, cv, di, db, cycle_info, experiment_start_time, step_start_time, live_data_csv_path)
            
        live_cv = api.GetCurrentValues(conn_id, channel)
        if not live_cv: 
            api.StopChannel(conn_id, channel)
            return "ERROR"
            
        current_time = time.time()

        # --- V1.7_cv_en NEW: CV Cutoff Logic (Current Based) ---
        time_elapsed = current_time - step_start_time
        # 5-second Grace Period to ignore initial capacitive current spikes or zeroes
        if time_elapsed > 5.0:
            if abs(live_cv.I) <= abs(cutoff_I):
                logging.info(f"  CH{channel} - CV Current Cutoff met (|{live_cv.I:.4e}A| <= {cutoff_I:.4e}A). Stopping CV.")
                api.StopChannel(conn_id, channel)
                return "CURRENT_CUTOFF"
        
        if time_elapsed > step_maxtime_s:
            logging.warning(f"  CH{channel} - CV Step max time ({step_maxtime_s}s) reached. Stopping channel.")
            api.StopChannel(conn_id, channel)
            return "TIMEOUT"
                
        if live_cv.State == KBIO_TYPES.PROG_STATE.STOP.value:
            logging.info(f"  CH{channel} - CV Scan completed (instrument reported STOP).")
            return "COMPLETED_SINGLE_SCAN"
            
        time.sleep(0.1) # Fast polling for current check

class StepParameterEditor(tk.Toplevel):
    def __init__(self, parent, step_data, step_type, battery_capacity_mah):
        super().__init__(parent)
        self.transient(parent)
        self.title(f"Edit {step_type} Parameters")
        self.result = None
        self.step_data = copy.deepcopy(step_data)
        self.battery_capacity_mah = battery_capacity_mah

        self.main_frame = ttk.Frame(self, padding="10")
        self.main_frame.pack(expand=True, fill="both")
        
        self.entries = {}
        
        if step_type in ["Charge", "Discharge"]:
            left_frame = ttk.LabelFrame(self.main_frame, text="General Parameters", padding=5)
            left_frame.grid(row=0, column=0, sticky="nsew")
            
            ttk.Label(left_frame, text="Enable Elbow Detection").grid(row=0, column=0, sticky="w", pady=2)
            judge_var = tk.BooleanVar(value=self.step_data.get('judge', False))
            judge_chk = ttk.Checkbutton(left_frame, variable=judge_var, command=self.toggle_regulation_params)
            judge_chk.grid(row=0, column=1, sticky="w")
            self.entries['judge'] = judge_var

            ttk.Label(left_frame, text="Cutoff Voltage (V)").grid(row=1, column=0, sticky="w", pady=2)
            cutoff_v_var = tk.StringVar(value=self.step_data.get('cutoff_V', ""))
            ttk.Entry(left_frame, textvariable=cutoff_v_var).grid(row=1, column=1, sticky="ew")
            self.entries['cutoff_V'] = cutoff_v_var

            ttk.Label(left_frame, text="Cutoff Time (s)").grid(row=2, column=0, sticky="w", pady=2)
            maxtime_s_var = tk.StringVar(value=self.step_data.get('maxtime_s', ""))
            ttk.Entry(left_frame, textvariable=maxtime_s_var).grid(row=2, column=1, sticky="ew")
            self.entries['maxtime_s'] = maxtime_s_var

            ttk.Label(left_frame, text="Cutoff Capacity (mAh)").grid(row=3, column=0, sticky="w", pady=2)
            capacity_var = tk.StringVar(value=self.step_data.get('cutoff_capacity_mah', ""))
            ttk.Entry(left_frame, textvariable=capacity_var).grid(row=3, column=1, sticky="ew")
            self.entries['cutoff_capacity_mah'] = capacity_var

            self._create_current_input(left_frame, row=4, label_text="DC Current", base_key="initial_I", is_dc=True)
            self._create_current_input(left_frame, row=5, label_text="AC Current (Amplitude)", base_key="amplitude_I")

            ttk.Label(left_frame, text="Initial Frequency (Hz)").grid(row=6, column=0, sticky="w", pady=2)
            if_var = tk.StringVar(value=self.step_data.get('initial_freq', ""))
            ttk.Entry(left_frame, textvariable=if_var).grid(row=6, column=1, sticky="ew")
            self.entries['initial_freq'] = if_var

            ttk.Label(left_frame, text="Final Frequency (Hz)").grid(row=7, column=0, sticky="w", pady=2)
            ff_var = tk.StringVar(value=self.step_data.get('final_freq', ""))
            ttk.Entry(left_frame, textvariable=ff_var).grid(row=7, column=1, sticky="ew")
            self.entries['final_freq'] = ff_var

            ttk.Label(left_frame, text="Number of Frequencies").grid(row=8, column=0, sticky="w", pady=2)
            fp_var = tk.StringVar(value=self.step_data.get('freq_points_total', ""))
            ttk.Entry(left_frame, textvariable=fp_var).grid(row=8, column=1, sticky="ew")
            self.entries['freq_points_total'] = fp_var

            ttk.Label(left_frame, text="Current Range").grid(row=9, column=0, sticky="w", pady=2)
            ir_var = tk.StringVar(value=self.step_data.get('I_range_val', "I_RANGE_100mA"))
            ir_combo = ttk.Combobox(left_frame, textvariable=ir_var, values=[e.name for e in KBIO_TYPES.I_RANGE if e.value >= 0])
            ir_combo.grid(row=9, column=1, sticky="ew")
            self.entries['I_range_val'] = ir_var
            
            self.regulation_params_frame = ttk.LabelFrame(self.main_frame, text="Regulation Parameters", padding=5)
            self.regulation_params_frame.grid(row=0, column=1, sticky="nsew", padx=10)
            
            self.algorithm_params_frame = ttk.LabelFrame(self.main_frame, text="Algorithm Parameters", padding=5)
            self.algorithm_params_frame.grid(row=0, column=2, sticky="nsew")

            self.main_frame.columnconfigure(0, weight=1)
            self.main_frame.columnconfigure(1, weight=1)
            self.main_frame.columnconfigure(2, weight=1)

            self.toggle_regulation_params()
        
        elif step_type == "Loop":
            params = [("Go to Step #", "target_step_idx", "entry"), ("Number of Loops", "count", "entry")]
            for i, (label, key, _) in enumerate(params):
                ttk.Label(self.main_frame, text=label).grid(row=i, column=0, sticky="w", pady=2)
                var = tk.StringVar(value=self.step_data.get(key, ""))
                entry = ttk.Entry(self.main_frame, textvariable=var)
                entry.grid(row=i, column=1, sticky="ew")
                self.entries[key] = var

        btn_frame = ttk.Frame(self.main_frame)
        btn_frame.grid(row=2, column=0, columnspan=3, pady=10)
        ttk.Button(btn_frame, text="OK", command=self.on_ok).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="Cancel", command=self.destroy).pack(side="left", padx=5)

        self.grab_set()
        self.wait_window()
    
    def _create_current_input(self, parent, row, label_text, base_key, is_dc=False):
        ttk.Label(parent, text=label_text).grid(row=row, column=0, sticky="w", pady=2)
        
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=1, sticky="ew")
        frame.columnconfigure(0, weight=2)
        frame.columnconfigure(1, weight=1)

        value_var = tk.StringVar(value=self.step_data.get(f"{base_key}_value", ""))
        unit_var = tk.StringVar(value=self.step_data.get(f"{base_key}_unit", "C"))
        
        ttk.Entry(frame, textvariable=value_var).grid(row=0, column=0, sticky="ew")
        ttk.Combobox(frame, textvariable=unit_var, values=["C", "A", "mA"], width=4).grid(row=0, column=1, sticky="ew", padx=(2,0))

        self.entries[f"{base_key}_value"] = value_var
        self.entries[f"{base_key}_unit"] = unit_var

        if is_dc:
            value_var.trace_add("write", self._update_maxtime)
            unit_var.trace_add("write", self._update_maxtime)

    def _update_maxtime(self, *args):
        dc_val_str = self.entries.get("initial_I_value", tk.StringVar()).get()
        dc_unit = self.entries.get("initial_I_unit", tk.StringVar()).get()
        
        if dc_unit == "C":
            try:
                c_rate = float(dc_val_str)
                if c_rate > 0:
                    time_s = 3600 / c_rate
                    self.entries['maxtime_s'].set(f"{time_s:.0f}")
            except (ValueError, TypeError):
                pass

    def toggle_regulation_params(self):
        for frame in [self.regulation_params_frame, self.algorithm_params_frame]:
            for widget in frame.winfo_children():
                widget.destroy()
        
        if self.entries['judge'].get():
            force_reg_frame = ttk.Frame(self.regulation_params_frame)
            force_reg_frame.pack(fill="x", pady=2)
            
            ttk.Label(force_reg_frame, text="Force Regulation").pack(side="left")
            force_reg_var = tk.BooleanVar(value=self.step_data.get('force_regulation', False))
            ttk.Checkbutton(force_reg_frame, variable=force_reg_var).pack(side="left", padx=5)
            self.entries['force_regulation'] = force_reg_var
            # --- V1.7_cv_en NEW: Dynamic UI for Regulation Mode ---
            mode_frame = ttk.Frame(self.regulation_params_frame)
            mode_frame.pack(fill="x", pady=2)
            ttk.Label(mode_frame, text="Regulation Mode:").pack(side="left")
            mode_var = tk.StringVar(value=self.step_data.get('reg_mode', 'GEIS'))
            mode_combo = ttk.Combobox(mode_frame, textvariable=mode_var, values=['GEIS', 'CV'], state='readonly', width=10)
            mode_combo.pack(side="left", padx=5)
            self.entries['reg_mode'] = mode_var

            self.reg_dynamic_frame = ttk.Frame(self.regulation_params_frame)
            self.reg_dynamic_frame.pack(fill="both", expand=True)

            def build_dynamic_reg_ui(*args):
                for widget in self.reg_dynamic_frame.winfo_children(): widget.destroy()
                row_off = 0
                
                if mode_var.get() == 'GEIS':
                    # Old GEIS Fields
                    ttk.Label(self.reg_dynamic_frame, text="Characteristic Freq. (Hz)").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    cf_var = tk.StringVar(value=self.step_data.get('reg_char_freq_Hz', 100.0))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=cf_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_char_freq_Hz'] = cf_var

                    ttk.Label(self.reg_dynamic_frame, text="Cutoff Voltage (V)").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rcv_var = tk.StringVar(value=self.step_data.get('reg_cutoff_V', self.step_data.get('cutoff_V', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=rcv_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_cutoff_V'] = rcv_var

                    ttk.Label(self.reg_dynamic_frame, text="Cutoff Time (s)").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rmt_var = tk.StringVar(value=self.step_data.get('reg_maxtime_s', self.step_data.get('maxtime_s', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=rmt_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_maxtime_s'] = rmt_var

                    ttk.Label(self.reg_dynamic_frame, text="Cutoff Capacity (mAh)").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rcap_var = tk.StringVar(value=self.step_data.get('reg_cutoff_capacity_mah', self.step_data.get('cutoff_capacity_mah', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=rcap_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_cutoff_capacity_mah'] = rcap_var

                    self._create_current_input(self.reg_dynamic_frame, row=row_off, label_text="DC Current", base_key="reg_initial_I"); row_off += 1
                    self._create_current_input(self.reg_dynamic_frame, row=row_off, label_text="AC Current (Amplitude)", base_key="reg_amplitude_I"); row_off += 1

                    ttk.Label(self.reg_dynamic_frame, text="Initial Frequency (Hz)").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rif_var = tk.StringVar(value=self.step_data.get('reg_initial_freq', self.step_data.get('initial_freq', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=rif_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_initial_freq'] = rif_var

                    ttk.Label(self.reg_dynamic_frame, text="Final Frequency (Hz)").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rff_var = tk.StringVar(value=self.step_data.get('reg_final_freq', self.step_data.get('final_freq', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=rff_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_final_freq'] = rff_var

                    ttk.Label(self.reg_dynamic_frame, text="Number of Frequencies").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rfp_var = tk.StringVar(value=self.step_data.get('reg_freq_points_total', self.step_data.get('freq_points_total', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=rfp_var).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_freq_points_total'] = rfp_var

                    ttk.Label(self.reg_dynamic_frame, text="Current Range").grid(row=row_off, column=0, sticky="w", pady=2); row_off += 1
                    rir_var = tk.StringVar(value=self.step_data.get('reg_I_range_val', self.step_data.get('I_range_val', '')))
                    ttk.Combobox(self.reg_dynamic_frame, textvariable=rir_var, values=[e.name for e in KBIO_TYPES.I_RANGE if e.value >= 0]).grid(row=row_off-1, column=1, sticky="ew")
                    self.entries['reg_I_range_val'] = rir_var
                    
                else:
                    # New CV Fields
                    ttk.Label(self.reg_dynamic_frame, text="Target Voltage (V)").grid(row=row_off, column=0, sticky="w", pady=2)
                    cv_v_var = tk.StringVar(value=self.step_data.get('reg_cv_voltage', self.step_data.get('cutoff_V', '')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=cv_v_var).grid(row=row_off, column=1, sticky="ew")
                    self.entries['reg_cv_voltage'] = cv_v_var
                    row_off += 1
                    
                    ttk.Label(self.reg_dynamic_frame, text="Max Duration (s)").grid(row=row_off, column=0, sticky="w", pady=2)
                    cv_dur_var = tk.StringVar(value=self.step_data.get('reg_cv_duration_s', self.step_data.get('maxtime_s', '36000')))
                    ttk.Entry(self.reg_dynamic_frame, textvariable=cv_dur_var).grid(row=row_off, column=1, sticky="ew")
                    self.entries['reg_cv_duration_s'] = cv_dur_var
                    row_off += 1

                    self._create_current_input(self.reg_dynamic_frame, row=row_off, label_text="Cutoff Current", base_key="reg_cv_cutoff_I")

            mode_var.trace_add('write', build_dynamic_reg_ui)
            build_dynamic_reg_ui() # Initialize immediately

            # Algorithm params (Right Column)
            algo_params =[
                ("Max Time Threshold (s)", "max_time_threshold", 600.0),
                ("Derivative Points (n)", "diff_n", 5), ("Smoothing Window", "average_window_size", 1),
                ("Change Threshold (%)", "change_threshold_pct", 10), ("Min. Sequence Length", "min_seq_len", 5),
            ]
            for i, (label, key, default) in enumerate(algo_params):
                ttk.Label(self.algorithm_params_frame, text=label).grid(row=i, column=0, sticky="w", pady=2)
                val = self.step_data.get(key, default)
                var = tk.StringVar(value=str(val))
                entry = ttk.Entry(self.algorithm_params_frame, textvariable=var)
                entry.grid(row=i, column=1, sticky="ew")
                self.entries[key] = var
        else:
            ttk.Label(self.regulation_params_frame, text="Elbow detection not enabled.").pack()
            ttk.Label(self.algorithm_params_frame, text="Not enabled.").pack()
       
    def on_ok(self):
        for key, var in self.entries.items():
            if '_value' in key or '_unit' in key: continue
            try:
                val = var.get()
                if not val and ('capacity_mah' in key):
                    self.step_data[key] = 0.0
                    continue
                
                if isinstance(var, tk.StringVar):
                    if 'I_range_val' in key: self.step_data[key] = val
                    elif 'mode' in key: self.step_data[key] = val 
                    elif '.' in val: self.step_data[key] = float(val)
                    else: self.step_data[key] = int(val)
                else: self.step_data[key] = val
            except (ValueError, TypeError) as e:
                messagebox.showerror("Input Error", f"Invalid value for parameter '{key}': {val}\n{e}")
                return
        
        # --- V1.7_cv_en FIX: Only convert required current fields based on mode ---
        current_keys = ["initial_I", "amplitude_I"]
        if self.entries.get('reg_mode'):
            if self.entries['reg_mode'].get() == 'GEIS':
                current_keys.extend(["reg_initial_I", "reg_amplitude_I"])
            elif self.entries['reg_mode'].get() == 'CV':
                current_keys.append("reg_cv_cutoff_I")

        for base_key in current_keys:
            value_key = f"{base_key}_value"
            unit_key = f"{base_key}_unit"
            if value_key in self.entries:
                try:
                    value_str = self.entries[value_key].get()
                    unit = self.entries[unit_key].get()
                    
                    if not value_str.strip():
                        if base_key in self.step_data: del self.step_data[base_key]
                        continue

                    value = float(value_str)
                    
                    self.step_data[value_key] = value
                    self.step_data[unit_key] = unit

                    final_amps = 0.0
                    if unit == "A":
                        final_amps = value
                    elif unit == "mA":
                        final_amps = value / 1000.0
                    elif unit == "C":
                        if self.battery_capacity_mah > 0:
                            final_amps = value * (self.battery_capacity_mah / 1000.0)
                        else:
                            messagebox.showerror("Input Error", f"Cannot calculate C-rate for '{base_key}'.\nPlease set a battery capacity > 0 (mAh) on the main window for this channel.")
                            return
                    
                    self.step_data[base_key] = final_amps

                except (ValueError, TypeError):
                    messagebox.showerror("Input Error", f"Invalid value for current parameter '{base_key}': {self.entries[value_key].get()}")
                    return

        self.result = self.step_data
        self.destroy()

class ScrolledTextHandler(logging.Handler):
    def __init__(self, text_widget):
        super().__init__()
        self.widget = text_widget
    def emit(self, record):
        msg = self.format(record)
        self.widget.master.after(0, self._insert_text, msg)
    def _insert_text(self, msg):
        self.widget.configure(state='normal')
        self.widget.insert(tk.END, msg + '\n')
        self.widget.see(tk.END)
        self.widget.configure(state='disabled')

class MainApplication(tk.Frame):
    def __init__(self, master=None, app_ref=None):
        super().__init__(master)
        self.app_ref = app_ref
        self.master = master
        self.master.title("Closed-Loop Battery Test System v1.7_en (SP-50e/SP-150e)")
        self.master.geometry("1200x800")
        self.pack(fill="both", expand=True)

        self.api_main = None
        self.conn_id = None
        self.base_filename = ""
        self.channel_controllers = {}
        self.process_steps = {}
        self.log_queue = Queue()
        self.step_clipboard = []
        self.channel_capacities = {}

        self.create_widgets()
        self.update_button_states()
        self.master.after(100, self.process_log_queue)

    def create_widgets(self):
        top_frame = ttk.Frame(self, padding=5)
        top_frame.pack(side="top", fill="x")
        main_frame = ttk.Frame(self, padding=5)
        main_frame.pack(side="top", fill="both", expand=True)
        left_pane = ttk.Frame(main_frame)
        left_pane.pack(side="left", fill="both", expand=True, padx=5)
        right_pane = ttk.Frame(main_frame)
        right_pane.pack(side="right", fill="both", expand=True, padx=5)
        ttk.Label(top_frame, text="Device Connection:").pack(side="left", padx=5)
        self.connect_button = ttk.Button(top_frame, text="Connect", command=self.connect_device)
        self.connect_button.pack(side="left")
        self.disconnect_button = ttk.Button(top_frame, text="Disconnect", command=self.app_ref.disconnect_device, state="disabled")
        self.disconnect_button.pack(side="left", padx=5)
        self.connection_status = tk.StringVar(value="Not Connected")
        ttk.Label(top_frame, textvariable=self.connection_status, foreground="red").pack(side="left", padx=10)
        ttk.Button(top_frame, text="Save Process", command=self.save_process_to_file).pack(side="right", padx=5)
        ttk.Button(top_frame, text="Load Process", command=self.load_process_from_file).pack(side="right")
        proc_frame = ttk.LabelFrame(left_pane, text="Process Editor", padding=5)
        proc_frame.pack(fill="both", expand=True)

        ch_select_frame = ttk.Frame(proc_frame)
        ch_select_frame.pack(fill="x", pady=5)
        ttk.Label(ch_select_frame, text="Target Channel:").pack(side="left")
        self.channel_var = tk.IntVar(value=1)
        self.channel_selector = ttk.Combobox(ch_select_frame, textvariable=self.channel_var, state="readonly")
        self.channel_selector.pack(side="left", padx=(5,0))
        self.channel_selector.bind("<<ComboboxSelected>>", self.on_channel_select)

        ttk.Label(ch_select_frame, text="Battery Capacity (mAh):").pack(side="left", padx=(10, 5))
        self.capacity_var = tk.StringVar()
        self.capacity_entry = ttk.Entry(ch_select_frame, textvariable=self.capacity_var, width=10)
        self.capacity_entry.pack(side="left")
        self.capacity_entry.bind("<FocusOut>", self.on_capacity_change)
        self.capacity_entry.bind("<Return>", self.on_capacity_change)
        
        self.tree = ttk.Treeview(proc_frame, columns=("Step", "Type", "Details"), show="headings", selectmode="extended")
        self.tree.heading("Step", text="Step")
        self.tree.heading("Type", text="Type")
        self.tree.heading("Details", text="Parameter Summary")
        self.tree.column("Step", width=40, anchor="center", stretch=False)
        self.tree.column("Type", width=80, anchor="center", stretch=False)
        self.tree.column("Details", width=400)
        self.tree.pack(fill="both", expand=True, pady=5)
        self.tree.bind("<Double-1>", self.on_edit_step)

        btn_bar = ttk.Frame(proc_frame); btn_bar.pack(fill="x")
        ttk.Button(btn_bar, text="+ Charge", command=lambda: self.add_step("Charge")).pack(side="left")
        ttk.Button(btn_bar, text="+ Discharge", command=lambda: self.add_step("Discharge")).pack(side="left")
        ttk.Button(btn_bar, text="+ Loop", command=lambda: self.add_step("Loop")).pack(side="left")
        ttk.Button(btn_bar, text="- Delete", command=self.remove_step).pack(side="right")
        ttk.Button(btn_bar, text="↓ Move Down", command=lambda: self.move_step(1)).pack(side="right")
        ttk.Button(btn_bar, text="↑ Move Up", command=lambda: self.move_step(-1)).pack(side="right")
        ttk.Button(btn_bar, text="Paste", command=self.paste_step).pack(side="right")
        ttk.Button(btn_bar, text="Copy", command=self.copy_step).pack(side="right")
        
        start_stop_frame = ttk.Frame(left_pane)
        start_stop_frame.pack(fill="x", pady=10)
        self.start_channel_button = ttk.Button(start_stop_frame, text="Start Channel Task", command=self.start_channel_task, state="disabled")
        self.start_channel_button.pack(side="left", expand=True, fill="x", padx=5)
        self.stop_channel_button = ttk.Button(start_stop_frame, text="Stop Channel Task", command=self.stop_channel_task, state="disabled")
        self.stop_channel_button.pack(side="left", expand=True, fill="x", padx=5)
        log_frame = ttk.LabelFrame(right_pane, text="Log", padding=5)
        log_frame.pack(fill="both", expand=True)
        self.log_text = scrolledtext.ScrolledText(log_frame, wrap=tk.WORD, state="disabled")
        self.log_text.pack(fill="both", expand=True)
        log_handler = ScrolledTextHandler(self.log_text)
        log_handler.setLevel(logging.INFO)
        logging.getLogger().addHandler(log_handler)
        

    def process_log_queue(self):
        try:
            while True:
                level, message = self.log_queue.get_nowait()
                self.log_text.configure(state='normal')
                self.log_text.insert(tk.END, message + '\n')
                self.log_text.see(tk.END)
                self.log_text.configure(state='disabled')
                self.log_text.update_idletasks()
        except Empty:
            pass
        finally:
            self.master.after(100, self.process_log_queue)

    def connect_device(self):
        pass

    def on_channel_select(self, event=None):
        ch = self.channel_var.get()
        capacity = self.channel_capacities.get(ch, "")
        self.capacity_var.set(str(capacity))
        self.update_treeview()
        self.update_button_states()

    def on_capacity_change(self, event=None):
        ch = self.channel_var.get()
        try:
            capacity = float(self.capacity_var.get())
            if capacity > 0:
                self.channel_capacities[ch] = capacity
                logging.info(f"Set capacity for Channel {ch} to {capacity} mAh.")
                self.update_treeview()
            else:
                logging.warning(f"Capacity for Channel {ch} must be positive.")
        except (ValueError, TypeError):
            logging.warning(f"Invalid capacity input for Channel {ch}.")

    def update_treeview(self):
        selected_iids = self.tree.selection()
        
        self.tree.delete(*self.tree.get_children())
        ch = self.channel_var.get()
        steps = self.process_steps.get(ch, [])
        
        def format_freq(f):
            try:
                f_num = float(f)
                if f_num >= 1_000_000: return f"{f_num/1_000_000:.1f}M"
                if f_num >= 1_000: return f"{f_num/1_000:.0f}k"
                return f"{f_num:.1f}"
            except (ValueError, TypeError):
                return "N/A"
            
        for i, step in enumerate(steps):
            step_num = i + 1
            step_type = step.get('type', 'Unknown')
            details = ""
            if step_type in ["Charge", "Discharge"]:
                i_val = step.get('initial_I_value', 'N/A')
                i_unit = step.get('initial_I_unit', '')
                dc_current_str = f"I={i_val}{i_unit}"
                
                ac_val = step.get('amplitude_I_value', 'N/A')
                ac_unit = step.get('amplitude_I_unit', '')
                ac_current_str = f"AC={ac_val}{ac_unit}"

                range_str_raw = step.get('I_range_val', 'N/A').replace('I_RANGE_', '')
                range_str = f"Range={range_str_raw}"
                part1 = f"{dc_current_str}, {ac_current_str}, {range_str}"

                v_cut = step.get('cutoff_V', 'N/A')
                t_cut = step.get('maxtime_s', 'N/A')
                q_cut = step.get('cutoff_capacity_mah')
                q_cut_str = f", Qcut={q_cut}mAh" if q_cut else ""
                part2 = f"Vcut={v_cut}V, tcut={t_cut}s{q_cut_str}"

                f_low = step.get('final_freq', 'N/A')
                f_high = step.get('initial_freq', 'N/A')
                part3 = f"F: {format_freq(f_low)}-{format_freq(f_high)}Hz"

                # --- V1.7_cv_en MODIFICATION: UI Summary for Regulation Mode ---
                if step.get('judge'):
                    reg_mode = step.get('reg_mode', 'GEIS')
                    if reg_mode == 'CV':
                        cv_v = step.get('reg_cv_voltage', 'N/A')
                        cv_i = step.get('reg_cv_cutoff_I_value', 'N/A')
                        cv_unit = step.get('reg_cv_cutoff_I_unit', 'A')
                        part4 = f"Judge: Yes[CV: {cv_v}V, I_cut={cv_i}{cv_unit}]"
                    else:
                        part4 = f"Judge: Yes [GEIS]"
                else:
                    part4 = "Judge: No"

                details = f"{part1} | {part2} | {part3} | {part4}"

            elif step_type == "Loop":
                details = f"Count={step.get('count', 'N/A')}, Goto Step {step.get('target_step_idx', 'N/A')}"
            
            self.tree.insert("", "end", iid=str(i), values=(step_num, step_type, details))
        
        if selected_iids:
            self.tree.selection_set(selected_iids)
        self.update_button_states()

    def add_step(self, step_type):
        ch = self.channel_var.get()
        if ch not in self.process_steps: self.process_steps[ch] = []
        
        new_step = {'type': step_type}
        if step_type in ["Charge", "Discharge"]:
            new_step.update({
                'judge': False, 
                'reg_mode': 'GEIS',
                'force_regulation': False,
                'reg_cv_duration_s': 36000,
                'reg_cv_cutoff_I_value': 0.02,
                'reg_cv_cutoff_I_unit': 'C',
                'cutoff_V': 4.2 if step_type == "Charge" else 2.5, 
                'maxtime_s': 1800,
                'cutoff_capacity_mah': 0.0,
                'initial_I_value': 2.0, 'initial_I_unit': 'C',
                'amplitude_I_value': 0.1, 'amplitude_I_unit': 'C',
                'initial_freq': 100000.0,
                'final_freq': 1, 
                'freq_points_total': 31, 
                'I_range_val': "I_RANGE_10mA"
            })
        elif step_type == "Loop":
            new_step.update({'target_step_idx': 1, 'count': 10})
            
        self.process_steps[ch].append(new_step)
        self.update_treeview()

    def remove_step(self):
        selected_items = self.tree.selection()
        if not selected_items: return
        ch = self.channel_var.get()
        indices_to_remove = sorted([int(item) for item in selected_items], reverse=True)
        for index in indices_to_remove:
            if 0 <= index < len(self.process_steps[ch]):
                del self.process_steps[ch][index]
        self.update_treeview()
        
    def move_step(self, direction):
        selected_items = self.tree.selection()
        if not selected_items: return
        
        ch = self.channel_var.get()
        steps = self.process_steps.get(ch, [])
        if not steps: return

        indices = sorted([int(iid) for iid in selected_items])
        
        if direction == -1 and indices[0] == 0: return
        if direction == 1 and indices[-1] == len(steps) - 1: return

        if direction == -1:
            swap_index = indices[0] - 1
            item_to_move = steps.pop(swap_index)
            steps.insert(indices[-1], item_to_move)
        elif direction == 1:
            swap_index = indices[-1] + 1
            item_to_move = steps.pop(swap_index)
            steps.insert(indices[0], item_to_move)

        new_selected_iids = [str(i + direction) for i in indices]
        
        self.update_treeview()
        self.tree.selection_set(new_selected_iids)

    def copy_step(self):
        selected_items = self.tree.selection()
        if not selected_items: return
        
        ch = self.channel_var.get()
        steps = self.process_steps.get(ch, [])
        if not steps: return

        indices = sorted([int(iid) for iid in selected_items])
        self.step_clipboard = [copy.deepcopy(steps[i]) for i in indices]
        logging.info(f"Copied {len(self.step_clipboard)} step(s) to clipboard.")

    def paste_step(self):
        if not self.step_clipboard:
            logging.warning("Paste attempted but clipboard is empty.")
            return
            
        ch = self.channel_var.get()
        if ch not in self.process_steps: self.process_steps[ch] = []
        steps = self.process_steps[ch]

        selected_items = self.tree.selection()
        if selected_items:
            insert_index = int(selected_items[-1]) + 1
        else:
            insert_index = len(steps)
        
        for step_data in reversed(self.step_clipboard):
            steps.insert(insert_index, copy.deepcopy(step_data))
        
        logging.info(f"Pasted {len(self.step_clipboard)} step(s) at index {insert_index}.")
        self.update_treeview()

    def on_edit_step(self, event):
        selected_item = self.tree.selection()
        if not selected_item: return
        item_id = int(selected_item[0])
        ch = self.channel_var.get()
        
        step_data = self.process_steps[ch][item_id]
        capacity = self.channel_capacities.get(ch, 0)

        editor = StepParameterEditor(self, step_data, step_data['type'], capacity)
        if editor.result:
            self.process_steps[ch][item_id] = editor.result
            self.update_treeview()

    def start_channel_task(self):
        pass

    def stop_channel_task(self):
        pass

    def update_button_states(self):
        app = self.app_ref
        ch = self.channel_var.get()
        is_connected = app.api_main is not None and app.conn_id is not None
        is_running = ch in app.channel_controllers and app.channel_controllers[ch].is_alive()
        has_steps = bool(self.process_steps.get(ch))

        self.connect_button.config(state="disabled" if is_connected else "normal")
        self.disconnect_button.config(state="normal" if is_connected and not is_running else "disabled")
        
        self.start_channel_button.config(state="normal" if is_connected and not is_running and has_steps else "disabled")
        self.stop_channel_button.config(state="normal" if is_running else "disabled")

    def load_process_from_file(self, filepath=None):
        if not filepath:
            filepath = filedialog.askopenfilename(
                title="Load Process Configuration File",
                defaultextension=".json",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
            )
        if not filepath or not os.path.exists(filepath): return
        
        try:
            with open(filepath, 'r') as f:
                data = json.load(f)
            self.process_steps = {int(k): v for k, v in data.get("steps", {}).items()}
            self.channel_capacities = {int(k): v for k, v in data.get("capacities", {}).items()}
            self.on_channel_select()
            logging.info(f"Process loaded from {filepath}")
        except Exception as e:
            messagebox.showerror("Load Failed", f"Could not load process file:\n{e}")

    def save_process_to_file(self):
        filepath = filedialog.asksaveasfilename(
            title="Save Process Configuration File",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )
        if not filepath: return
        
        try:
            data_to_save = {
                "capacities": self.channel_capacities,
                "steps": self.process_steps
            }
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(data_to_save, f, indent=4, ensure_ascii=False)
            logging.info(f"Process saved to {filepath}")
        except Exception as e:
            messagebox.showerror("Save Failed", f"Could not save process file:\n{e}")

class ChannelController(threading.Thread):
    def __init__(self, api: KBIO_api, conn_id: int, channel_num: int,
                 process_steps: list, global_settings: dict, base_filename: str,
                 log_queue: Queue):
        super().__init__(name=f"Channel-{channel_num}", daemon=True)
        self.api = api
        self.conn_id = conn_id
        self.channel = channel_num
        self.process_steps = copy.deepcopy(process_steps)
        self.global_settings = global_settings
        self.base_filename = base_filename
        self.log_queue = log_queue
        self.stop_event = threading.Event()

        self.live_data_csv = f"{self.base_filename}_ch{self.channel}_full_data.csv"
        self.judgment_data_csv = f"{self.base_filename}_ch{self.channel}_judgment_data.csv"
        self.judgment_points_buffer = []

        if os.path.exists(self.live_data_csv): os.remove(self.live_data_csv)
        if os.path.exists(self.judgment_data_csv): os.remove(self.judgment_data_csv)
        pd.DataFrame(columns=['CycleNum', 'Time_s', 'Capacitance_F']).to_csv(self.judgment_data_csv, index=False)
        self.log(f"Initialized CSV files.")

    def log(self, message, level=logging.INFO):
        self.log_queue.put((level, f"CH{self.channel} - {message}"))

    def run(self):
        self.log("Controller thread started.")
        try:
            experiment_start_time = time.time()
            
            program_counter = 0
            loop_counters = {}

            logical_cycle_num = 1

            while 0 <= program_counter < len(self.process_steps):
                if self.stop_event.is_set():
                    self.log("Stop event received. Terminating process.")
                    break
                
                step = self.process_steps[program_counter]
                step_type = step.get('type')
                self.log(f"Executing Step {program_counter + 1}: {step_type}")

                if step_type in ["Charge", "Discharge"]:
                    params = fixed_geis_params.copy()
                    params.update(step)
                    params['I_range_val'] = getattr(KBIO_TYPES.I_RANGE, params['I_range_val']).value
                    
                    if step_type == "Charge":
                        step_type_en = "Default Charge"
                        params['initial_I'] = abs(params['initial_I'])
                        cutoff_check = ('>=', params['cutoff_V'])
                    else:
                        step_type_en = "Default Discharge"
                        params['initial_I'] = -abs(params['initial_I'])
                        cutoff_check = ('<=', params['cutoff_V'])
                    
                    judgment_info = None
                    if step.get('judge', False):
                        elbow_detector = ElbowDetector(
                            time_threshold=None,
                            max_time_threshold=step.get('max_time_threshold', 600.0),
                            diff_n=step.get('diff_n', 5),
                            average_window_size=step.get('average_window_size', 1),
                            change_threshold_pct=step.get('change_threshold_pct', 10),
                            min_seq_len=step.get('min_seq_len', 5)
                        )
                        judgment_info = {
                            'detector': elbow_detector,
                            'freq_Hz': step.get('reg_char_freq_Hz', 100),
                            'func': judge_battery_state_wrapper
                        }

                    step_result, _, charge_passed_mah_part1 = run_single_geis_scan(
                        api=self.api, conn_id=self.conn_id, channel=self.channel,
                        params_to_use=params, templates=GEIS_parms_template,
                        step_maxtime_s=params['maxtime_s'],
                        cycle_info={'channel': self.channel, 'num': logical_cycle_num, 'type': step_type_en},
                        experiment_start_time=experiment_start_time,
                        voltage_cutoff_check=cutoff_check,
                        cutoff_capacity_mah= step.get('cutoff_capacity_mah', 0.0),
                        judgment_func_info=judgment_info,
                        live_data_csv_path=self.live_data_csv,
                        judgment_data_csv_path=self.judgment_data_csv,
                        judgment_data_buffer=self.judgment_points_buffer
                    )
                    self.judgment_points_buffer.clear()

                    # --- V1.7_cv_en MODIFICATION: Route Regulation Mode (GEIS vs CV) ---
                    should_regulate = False
                    if step_result == "JUDGMENT_TRIGGERED":
                        should_regulate = True
                        self.log("Elbow detected! Preparing for regulation...", logging.WARNING)
                    elif step.get('force_regulation', False) and step_result in["TIMEOUT", "VOLTAGE_CUTOFF", "CAPACITY_CUTOFF", "COMPLETED_SINGLE_SCAN", "CURRENT_CUTOFF"]:
                        should_regulate = True
                        self.log(f"Step ended with {step_result}. Force regulation enabled. Preparing for regulation...", logging.WARNING)

                    if should_regulate:
                        reg_mode = step.get('reg_mode', 'GEIS')
                        
                        self.log("--- Starting Regulation Charge Step ---")

                        target_cap_mah = step.get('reg_cutoff_capacity_mah', 0.0)
                        remaining_cap_mah = 0.0
                        if target_cap_mah > 0:
                            remaining_cap_mah = max(0.0, target_cap_mah - charge_passed_mah_part1)
                            logging.info(f"  CH{self.channel} - Target capacity: {target_cap_mah:.2f} mAh, Part1 passed: {charge_passed_mah_part1:.2f} mAh. Remaining capacity for regulation: {remaining_cap_mah:.2f} mAh.")
                        
                        if reg_mode == 'GEIS':
                            self.log("--- Starting Regulation Charge (GEIS) ---")
                            reg_geis_params = fixed_geis_params.copy()
                            reg_geis_params.update({
                                'initial_I': abs(step.get('reg_initial_I')), 'amplitude_I': step.get('reg_amplitude_I'),
                                'initial_freq': step.get('reg_initial_freq'), 'final_freq': step.get('reg_final_freq'),
                                'freq_points_total': step.get('reg_freq_points_total'),
                                'I_range_val': getattr(KBIO_TYPES.I_RANGE, step.get('reg_I_range_val')).value
                            })
                            run_single_geis_scan(
                                api=self.api, conn_id=self.conn_id, channel=self.channel, params_to_use=reg_geis_params, templates=GEIS_parms_template,
                                step_maxtime_s=step.get('reg_maxtime_s'), 
                                cycle_info={'channel': self.channel, 'num': logical_cycle_num, 'type': 'RegulationCharge(GEIS)'},
                                experiment_start_time=experiment_start_time, 
                                voltage_cutoff_check=('>=', step.get('reg_cutoff_V')), 
                                cutoff_capacity_mah=remaining_cap_mah,
                                judgment_func_info=None, 
                                live_data_csv_path=self.live_data_csv,
                                judgment_data_csv_path=self.judgment_data_csv
                            )
                        elif reg_mode == 'CV':
                            self.log("--- Starting Regulation Charge (CV) ---")
                            cv_params = {
                                'Voltage_step': float(step.get('reg_cv_voltage', step.get('cutoff_V', 4.2))),
                                'Duration_step': float(step.get('reg_cv_duration_s', 36000.0)),
                                'Step_number': 1,
                                'Record_every_dT': 1, # 0.5s recording interval requested
                                'Record_every_dI': 0.001,
                                'vs_initial': False,
                                'N_Cycles': 0,
                                'E_range_val': KBIO_TYPES.E_RANGE.E_RANGE_10V.value,
                                'I_range_val': KBIO_TYPES.I_RANGE.I_RANGE_AUTO.value,
                                'bandwidth_val': KBIO_TYPES.BANDWIDTH.BW_5.value
                            }
                            cv_cutoff_I = float(step.get('reg_cv_cutoff_I', 0.02)) # Converted Amps
                            
                            run_single_cv_scan(
                                api=self.api, conn_id=self.conn_id, channel=self.channel, params_to_use=cv_params,
                                cycle_info={'channel': self.channel, 'num': logical_cycle_num, 'type': 'RegulationCharge(CV)'},
                                experiment_start_time=experiment_start_time, cutoff_I=cv_cutoff_I,
                                step_maxtime_s=cv_params['Duration_step'],
                                live_data_csv_path=self.live_data_csv
                            )

                    program_counter += 1
                    logical_cycle_num += 1

                elif step_type == "Loop":
                    loop_index_str = str(program_counter)
                    if loop_index_str not in loop_counters:
                        loop_counters[loop_index_str] = 0
                    
                    loop_counters[loop_index_str] += 1
                    self.log(f"Loop at step {program_counter + 1}: iteration {loop_counters[loop_index_str]}/{step['count']}")
                    
                    if loop_counters[loop_index_str] <= step['count']:
                        program_counter = step['target_step_idx'] - 1
                        if not (0 <= program_counter < len(self.process_steps)):
                            self.log(f"Invalid loop target index: {step['target_step_idx']}. Stopping.", logging.ERROR)
                            break
                    else:
                        self.log(f"Loop at step {program_counter + 1} finished.")
                        loop_counters[loop_index_str] = 0
                        program_counter += 1
                else:
                    self.log(f"Unknown step type: {step_type}. Skipping.", logging.ERROR)
                    program_counter += 1

            self.log("Process sequence completed.")
        except Exception as e:
            self.log(f"Unhandled exception in run loop: {e}", logging.CRITICAL)
            import traceback
            self.log(traceback.format_exc(), logging.ERROR)
        finally:
            self.log("Controller thread finished.")
            self.log_queue.put(("THREAD_FINISHED", self.channel))

    def stop(self):
        self.stop_event.set()
        self.log("Stop signal sent to thread.")

class App:
    def __init__(self, master):
        self.master = master
        self.api_main = None
        self.conn_id = None
        self.base_filename = ""
        self.channel_controllers = {}
        self.log_queue = Queue()
        self.process_steps = {}

        self.gui = MainApplication(master, app_ref=self)
        self.gui.connect_button.config(command=self.connect_device)
        self.gui.start_channel_button.config(command=self.start_channel_task)
        self.gui.stop_channel_button.config(command=self.stop_channel_task)
        
        self.master.after(100, self.process_log_queue)

    def process_log_queue(self):
        try:
            while True:
                level, message = self.log_queue.get_nowait()
                if level == "THREAD_FINISHED":
                    ch = message
                    if ch in self.channel_controllers:
                        del self.channel_controllers[ch]
                    self.gui.update_button_states()
                else:
                    self.gui.log_text.configure(state='normal')
                    self.gui.log_text.insert(tk.END, message + '\n')
                    self.gui.log_text.see(tk.END)
                    self.gui.log_text.configure(state='disabled')
                    self.gui.log_text.update_idletasks()
        except Empty:
            pass
        finally:
            self.master.after(100, self.process_log_queue)

    def connect_device(self):
        try:
            logging.info(f"Initializing KBIO API with EClib: {ECLIB_FULL_PATH}")
            self.api_main = KBIO_api(eclib_file=ECLIB_FULL_PATH, blfind_file=BLFIND_FULL_PATH)
            logging.info(f"> EcLib version: {self.api_main.GetLibVersion()}")
            
            logging.info(f"\n# Connecting to instrument (USB index {target_usb_index})...")
            usb_devices_list = self.api_main.FindEChemUsbDev()
            if not usb_devices_list: 
                raise RuntimeError("No USB EC-Lab devices found.")
            target_addr = None
            for dev in usb_devices_list:
                if dev.index == target_usb_index: 
                    target_addr = dev.address
                    break
            if not target_addr: 
                raise RuntimeError(f"USB device at index {target_usb_index} not found.")
            
            self.conn_id, dev_info = self.api_main.Connect(target_addr)
            logging.info(f"> Connected to: {dev_info.model} (ID: {self.conn_id})")
            
            plugged_channels = list(self.api_main.PluggedChannels(self.conn_id))
            logging.info(f"> Plugged channels: {plugged_channels}")
            self.gui.channel_selector['values'] = plugged_channels
            if plugged_channels:
                self.gui.channel_var.set(plugged_channels[0])
            
            logging.info(f"\n# Loading Kernel Firmware for all plugged channels: {plugged_channels}...")
            channels_to_load_fw = []
            for ch in plugged_channels:
                ch_info = self.api_main.GetChannelInfo(self.conn_id, ch)
                if not ch_info.is_kernel_loaded:
                    channels_to_load_fw.append(ch)
                else:
                    logging.info(f"> Channel {ch} kernel already loaded.")
            
            if channels_to_load_fw:
                logging.info(f"> Loading firmware on channels: {channels_to_load_fw}")
                if not os.path.exists(KERNEL_BIN_FULL_PATH): raise FileNotFoundError(f"Kernel binary not found: {KERNEL_BIN_FULL_PATH}")
                fpga_path = XLX_FILE_FULL_PATH if os.path.exists(XLX_FILE_FULL_PATH) else None
                channel_map = self.api_main.channel_map(channels_to_load_fw)
                self.api_main.LoadFirmware(self.conn_id, channel_map, firmware=KERNEL_BIN_FULL_PATH, fpga=fpga_path, force=True)
                time.sleep(1)
                for ch in channels_to_load_fw:
                    ch_info_after = self.api_main.GetChannelInfo(self.conn_id, ch)
                    if not ch_info_after.is_kernel_loaded:
                        raise RuntimeError(f"Kernel firmware failed to load on channel {ch}.")
                logging.info("> Kernel firmware loaded successfully on all required channels.")

            self.gui.connection_status.set(f"Connected: {dev_info.model} (ID: {self.conn_id})")
            self.gui.connect_button.config(state="disabled")
            self.gui.update_button_states()
            
        except Exception as e:
            messagebox.showerror("Connection Failed", f"Error connecting to device:\n{e}")
            self.api_main = None
            self.conn_id = None
            self.gui.connection_status.set("Connection Failed")
            self.gui.update_button_states()

    def disconnect_device(self):
        if not self.api_main or self.conn_id is None:
            logging.warning("Attempted to disconnect when not connected.")
            return
        
        logging.info("Disconnecting from instrument...")
        try:
            self.api_main.Disconnect(self.conn_id)
            logging.info("Successfully disconnected.")
            self.gui.connection_status.set("Not Connected")
        except Exception as e:
            logging.error(f"Error during disconnect: {e}", exc_info=True)
            messagebox.showerror("Disconnection Failed", f"Error during disconnection:\n{e}")
        finally:
            self.api_main = None
            self.conn_id = None
            self.gui.update_button_states()

    def start_channel_task(self):
        ch = self.gui.channel_var.get()
        if not ch:
            messagebox.showwarning("No Channel Selected", "Please select a channel to start.")
            return
        if ch in self.channel_controllers and self.channel_controllers[ch].is_alive():
            messagebox.showwarning("Already Running", f"Channel {ch} is already running a task.")
            return
        
        steps = self.gui.process_steps.get(ch, [])
        if not steps:
            messagebox.showwarning("No Task", f"The process for channel {ch} is empty.")
            return

        base_filepath = filedialog.asksaveasfilename(
            title=f"Select data save location and filename for Channel {ch}",
            initialdir=os.getcwd(),
            filetypes=[("All files", "*.*")]
        )
        if not base_filepath: return
        self.base_filename, _ = os.path.splitext(base_filepath)

        try:
            controller = ChannelController(
                api=self.api_main, conn_id=self.conn_id, channel_num=ch,
                process_steps=steps,
                global_settings={'characteristic_frequency_Hz': 100.0},
                base_filename=self.base_filename,
                log_queue=self.log_queue
            )
            self.channel_controllers[ch] = controller
            controller.start()
            self.gui.update_button_states()

        except Exception as e:
            messagebox.showerror("Start Failed", f"Failed to start task on channel {ch}:\n{e}")
            logging.error(f"Failed to start channel {ch}", exc_info=True)
            if ch in self.channel_controllers: 
                del self.channel_controllers[ch]
            self.gui.update_button_states()

    def stop_channel_task(self):
        ch = self.gui.channel_var.get()
        if ch in self.channel_controllers and self.channel_controllers[ch].is_alive():
            logging.info(f"Sending stop signal to Channel {ch} controller...")
            self.api_main.StopChannel(self.conn_id, ch)
            self.channel_controllers[ch].stop()
        else:
            messagebox.showinfo("Information", f"Channel {ch} is not running.")
        self.gui.update_button_states()

    def load_process_from_file(self, filepath="config.json"):
        if not os.path.exists(filepath):
            logging.warning(f"Config file '{filepath}' not found. Starting with empty process.")
            self.process_steps = {}
            return
        try:
            with open(filepath, 'r') as f:
                data = json.load(f)
            self.process_steps = {int(k): v for k, v in data.items()}
            self.gui.on_channel_select()
            logging.info(f"Process loaded from {filepath}")
        except Exception as e:
            messagebox.showerror("Load Failed", f"Could not load process file '{filepath}':\n{e}")

    def save_process_to_file(self, filepath="config.json"):
        try:
            with open(filepath, 'w') as f:
                json.dump(self.gui.process_steps, f, indent=4)
            logging.info(f"Process saved to {filepath}")
            messagebox.showinfo("Success", f"Process saved to {filepath}")
        except Exception as e:
            messagebox.showerror("Save Failed", f"Could not save process file:\n{e}")

    def on_closing(self):
        if messagebox.askokcancel("Exit", "Are you sure you want to exit? All running experiments will be stopped."):
            for ch, controller in self.channel_controllers.items():
                if controller.is_alive():
                    self.api_main.StopChannel(self.conn_id, ch)
                    controller.stop()
            
            time.sleep(1)

            if self.api_main and self.conn_id is not None:
                self.disconnect_device()
            self.master.destroy()

if __name__ == '__main__':
    root_for_dialog = tk.Tk()
    root_for_dialog.withdraw()
    base_filepath = filedialog.askdirectory(
        title="Select Folder to Save Log File",
        initialdir=os.getcwd()
    )
    root_for_dialog.destroy()

    if not base_filepath:
        print("Operation cancelled by user. Exiting script.")
        sys.exit(0)
    
    LOG_FILE_PATH = os.path.join(base_filepath,f"log{time.time()}.txt")
    
    for handler in logging.root.handlers[:]:
        logging.root.removeHandler(handler)
    
    logging.basicConfig(level=logging.DEBUG,
                        format='%(asctime)s - %(levelname)s - [%(threadName)s] - %(message)s',
                        handlers=[logging.FileHandler(LOG_FILE_PATH, mode='w', encoding='utf-8'),
                                  logging.StreamHandler()])
    
    logging.info(f"Log file will be saved to: {LOG_FILE_PATH}")
    logging.info("Logger configured. File logger will capture DEBUG level and above. GUI will show INFO and above.")
    
    try:
        os.chdir(base_filepath)
        logging.info(f"Working directory changed to: {os.getcwd()}")
    except FileNotFoundError:
        print(f"CRITICAL ERROR: EC-Lab package path not found: {base_filepath}")
        sys.exit(1)

    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    root.mainloop()