"""全局配置和 BioLogic 技术参数模板。

这里不直接运行实验，只保存“业务参数名 -> BioLogic .ecc 参数名”的映射。
协议层会根据这些模板把普通 Python 字典转换成 KBIO API 能识别的参数对象。
"""



import kbio.kbio_types as KBIO_TYPES
from kbio.kbio_tech import ECC_parm

# EC-Lab Development Package 是 BioLogic 官方 SDK，里面包含 EClib DLL、固件和 .ecc 技术文件。
# DeviceManager 会先尝试这些常见安装目录；找不到时再弹窗让用户手动选择。
EC_LAB_CANDIDATE_PATHS = [
    "D:/Software/EC-Lab Development Package/EC-Lab Development Package/",
    "C:/Software/EC-Lab Development Package/EC-Lab Development Package/",
]

# GEIS 技术参数模板。
# key 是本项目内部使用的易读参数名，ECC_parm(...) 里的是 .ecc 文件要求的原始字段名和类型。
# run_geis_scan 只会发送出现在这个模板里的参数，避免把 GUI/业务字段误传给仪器。
GEIS_parms_template = {
    "vs_initial": ECC_parm("vs_initial", bool),
    "vs_final": ECC_parm("vs_final", bool),
    "initial_I": ECC_parm("Initial_Current_step", float),
    "final_I": ECC_parm("Final_Current_step", float),
    "duration_step": ECC_parm("Duration_step", float),
    "step_nb": ECC_parm("Step_number", int),
    "record_dt": ECC_parm("Record_every_dT", float),
    "record_dE": ECC_parm("Record_every_dE", float),
    "final_freq": ECC_parm("Final_frequency", float),
    "initial_freq": ECC_parm("Initial_frequency", float),
    "sweep_type": ECC_parm("sweep", bool),
    "amplitude_I": ECC_parm("Amplitude_Current", float),
    "freq_points_total": ECC_parm("Frequency_number", int),
    "average_N": ECC_parm("Average_N_times", int),
    "correction_mode": ECC_parm("Correction", bool),
    "wait_steady": ECC_parm("Wait_for_steady", float),
    "I_range_val": ECC_parm("I_Range", int),
    "E_range_val": ECC_parm("E_Range", int),
    "bandwidth_val": ECC_parm("Bandwidth", int),
}

# LOOP 技术参数模板。
# 当前 GEIS step 会加载 “GEIS + LOOP” 两个 technique，让仪器持续重复扫频，
# Python 侧再根据电压、容量、时间或算法判断主动 StopChannel。
LOOP_parms_template = {
    "loop_N_times": ECC_parm("loop_N_times", int),
    "protocol_number": ECC_parm("protocol_number", int),
}

# GEIS step 的固定默认值。
# 用户通常只需要改电流、频率范围、频点数和量程；其余字段保持稳定，减少 GUI 暴露参数。
fixed_geis_params = {
    "vs_initial": False,
    "vs_final": False,
    "duration_step": 0.0,
    "step_nb": 0,
    "record_dt": 0.0,
    "record_dE": 0.0,
    "sweep_type": False,
    "correction_mode": False,
    "average_N": 2,
    "wait_steady": 0.02,
    "E_range_val": KBIO_TYPES.E_RANGE.E_RANGE_10V.value,
    "bandwidth_val": KBIO_TYPES.BANDWIDTH.BW_5.value,
}

# LOOP 默认无限循环，由 Python 监控逻辑决定何时停止。
loop_values = {"loop_N_times": -1, "protocol_number": 0}
