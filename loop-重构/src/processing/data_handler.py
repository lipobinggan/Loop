"""数据解析与落盘工具。

仪器返回的是 KBIO 的原始 data buffer，本模块负责把它转换成上层能直接使用的
Python 字典/DataFrame 字段，包括频率、阻抗、电容、DC 电压电流和时间戳。
"""

import os
import pandas as pd
import numpy as np
import logging
import shutil
import time
from typing import List, Dict, Any, Optional
from queue import Queue, Empty
from threading import Thread

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    PYARROW_AVAILABLE = True
except ImportError:
    PYARROW_AVAILABLE = False
    logging.warning("pyarrow is not installed. Parquet format will not be available.")

try:
    import kbio.kbio_types as KBIO_TYPES
    from kbio.tech_types import TECH_ID
except ImportError as e:
    logging.critical(f"Failed to import kbio package: {e}")
    raise e

GEIS_TECHNIQUE_ID_VAL = TECH_ID.GEIS.value

# --- 异步数据写入线程 ---
class AsyncDataWriter(Thread):
    """
    后台写盘线程。

    设计目标是把磁盘 I/O 从实验控制循环中移出去，避免写 CSV/Parquet 造成采集延迟。
    当前 geis_protocol 仍使用同步写盘；如果后续启用异步模式，可以复用这个类。
    """
    def __init__(self, file_path: str, data_format: str = 'parquet'):
        super().__init__(daemon=True, name="AsyncDataWriter")
        self.data_queue: Queue[Optional[List[Dict[str, Any]]]] = Queue()
        self.file_path = file_path
        self.data_format = data_format
        self.writer: Any = None
        self._stop_event = threading.Event()

    def run(self) -> None:
        """线程主循环：从队列取数据块，写入文件，并刷新绘图副本。"""
        logging.info(f"AsyncDataWriter started for '{self.file_path}' (format: {self.data_format}).")
        
        if self.data_format == 'parquet':
            if PYARROW_AVAILABLE:
                self.writer = ParquetWriter(self.file_path, compression='snappy')
            else:
                logging.error("Parquet format requested, but pyarrow is not installed. Writer will not function.")
                return
        
        while not self._stop_event.is_set():
            try:
                data = self.data_queue.get(timeout=0.5)
                
                if data is None: # None 是停止信号，表示队列后续不会再接收新数据。
                    break
                
                t_start = time.perf_counter()
                if self.data_format == 'parquet' and self.writer:
                    self.writer.write_table(data)
                else:
                    append_to_csv(data, self.file_path)
                
                create_plotting_copy(self.file_path)
                t_end = time.perf_counter()
                
                logging.debug(f"Async write took {(t_end - t_start) * 1000:.2f} ms for {len(data)} points.")

            except Empty:
                continue
            except Exception as e:
                logging.error(f"AsyncDataWriter encountered an error: {e}", exc_info=True)

        if self.writer:
            self.writer.close()
        
        logging.info("AsyncDataWriter has finished processing all data and is stopping.")

    def add_data(self, data: List[Dict[str, Any]]) -> None:
        """把一批新数据点放入写盘队列。"""
        if not self._stop_event.is_set():
            self.data_queue.put(data)

    def stop(self) -> None:
        """请求线程处理完现有队列后退出。"""
        if not self._stop_event.is_set():
            logging.info("Stop signal sent to AsyncDataWriter. Waiting for queue to empty...")
            self.data_queue.put(None)
            self.join() # Wait for the thread to finish completely
            self._stop_event.set()

class ParquetWriter:
    """小型 Parquet 追加写入封装。

    pyarrow 的 ParquetWriter 需要固定 schema。第一次写入时记录 schema，
    后续数据块会按同一 schema cast，保证一个文件内字段类型一致。
    """
    def __init__(self, file_path: str, compression: str = 'snappy'):
        if not PYARROW_AVAILABLE:
            raise ImportError("pyarrow library is required for ParquetWriter.")
        self.file_path = file_path
        self.writer: Any = None
        self.schema: Any = None
        self.compression = compression

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def write_table(self, data: List[Dict[str, Any]]):
        """追加写入一批字典数据。"""
        if not data:
            return
        
        df = pd.DataFrame(data)
        try:
            table = pa.Table.from_pandas(df, preserve_index=False)
        except Exception:
            # 如果某些 object 列类型混杂，先转成字符串，避免 pyarrow 推断失败。
            for col in df.select_dtypes(include=['object']).columns:
                df[col] = df[col].astype(str)
            table = pa.Table.from_pandas(df, preserve_index=False)

        if self.writer is None:
            self.schema = table.schema
            self.writer = pq.ParquetWriter(self.file_path, self.schema, compression=self.compression)
        
        if self.schema != table.schema:
            table = table.cast(self.schema)

        self.writer.write_table(table)

    def close(self):
        if self.writer:
            self.writer.close()
            self.writer = None
            logging.info(f"Parquet file '{self.file_path}' closed.")

def calculate_capacitance(frequency: float, z_imag_ohm: float) -> float:
    """由阻抗虚部计算等效电容：C = -1 / (2*pi*f*Z_imag)。"""
    if frequency > 0 and z_imag_ohm != 0: 
        return -1 / (2 * np.pi * frequency * z_imag_ohm)
    return float('nan')

def parse_data_chunk(
    api: Any, 
    data_info: Any, 
    data_buffer: Any, 
    cycle_num: int, 
    experiment_start_time: float, 
    step_start_time: float, 
    step_type_name: str
) -> List[Dict[str, Any]]:
    """把 KBIO 原始数据块解析成标准数据点列表。

    目前只处理 GEIS technique 的 ProcessIndex == 1 数据行。
    每一行数据在 buffer 中按 NbCols 平铺，需要根据 BioLogic GEIS 数据列约定取字段：
    0=频率，1=电压扰动幅值，2=电流扰动幅值，3=相位，4=DC 电压，5=DC 电流。
    """
    newly_parsed_points = []
    for r in range(data_info.NbRows):
        base_idx = r * data_info.NbCols
        if data_info.TechniqueID == GEIS_TECHNIQUE_ID_VAL and data_info.ProcessIndex == 1 and data_info.NbCols >= 14:
            # KBIO 的数值需要通过 ConvertNumericIntoSingle 转为 Python float。
            freq = api.ConvertNumericIntoSingle(data_buffer[base_idx + 0])
            mod_I = api.ConvertNumericIntoSingle(data_buffer[base_idx + 2])
            phase_rad = api.ConvertNumericIntoSingle(data_buffer[base_idx + 3])
            ewe_dc = api.ConvertNumericIntoSingle(data_buffer[base_idx + 4])
            i_dc = api.ConvertNumericIntoSingle(data_buffer[base_idx + 5])
            
            if mod_I != 0 and np.isfinite(mod_I):
                mod_E = api.ConvertNumericIntoSingle(data_buffer[base_idx + 1])
                mod_Z = mod_E / mod_I
                # GEIS 给出阻抗模值和相位，这里拆成实部/虚部，后续算法主要使用电容。
                z_real = mod_Z * np.cos(phase_rad)
                z_imag = mod_Z * np.sin(phase_rad)
                capacitance = calculate_capacitance(freq, z_imag)
            else:
                z_real = z_imag = capacitance = float('nan')
            
            parsed_row = {
                # TotalTestTime_s 是整场实验时间；TimeInStep_s 是当前 step 内时间。
                'TotalTestTime_s': time.time() - experiment_start_time,
                'Type': step_type_name,
                'CycleNum': cycle_num,
                'TimeInStep_s': time.time() - step_start_time,
                'Frequency_Hz': freq,
                'Z_real_ohm': z_real,
                'Z_imag_ohm': z_imag,
                'Capacitance_F': capacitance,
                'Ewe_V_DC_component': ewe_dc,
                'I_A_DC_component': i_dc,
            }
            newly_parsed_points.append(parsed_row)
    return newly_parsed_points

def append_to_csv(data_list: List[Dict[str, Any]], file_path: str) -> None:
    """把数据追加到 CSV；文件不存在或为空时自动写表头。"""
    if not data_list: 
        return
    try:
        df_to_append = pd.DataFrame(data_list)
        file_is_empty = not os.path.exists(file_path) or os.path.getsize(file_path) == 0
        df_to_append.to_csv(file_path, mode='a', header=file_is_empty, index=False, encoding='utf-8-sig')
    except Exception as e: 
        logging.error(f"Failed to append data to {file_path}: {e}", exc_info=True)

def create_plotting_copy(source_path: str) -> None:
    """生成一个用于实时绘图读取的副本文件。

    绘图程序读取 _copy 文件，可以降低和主写入文件抢占的概率。
    先复制到 .tmp 再原子替换，避免绘图端读到半截文件。
    """
    if not source_path or not os.path.exists(source_path):
        return
    try:
        base, ext = os.path.splitext(source_path)
        plotting_copy_path = base + "_copy" + ext
        temp_plotting_file = plotting_copy_path + ".tmp"

        shutil.copy(source_path, temp_plotting_file)
        os.replace(temp_plotting_file, plotting_copy_path)
    except Exception as e:
        logging.warning(f"Could not create/update copy for plotting: {e}")
