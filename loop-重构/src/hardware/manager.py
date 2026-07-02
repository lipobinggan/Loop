"""设备管理层。

DeviceManager 是上层协议代码和 BioLogic KBIO API 之间的门面：
上层只关心“连接、加载技术、启动、停止、取数据”，不直接处理 DLL 路径、
设备族差异、固件文件名和 USB/网口设备地址。
"""

import logging
import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Any, List, Optional, Tuple

try:
    import kbio.kbio_types as KBIO_TYPES
    from kbio.kbio_api import KBIO_api
    from kbio.kbio_types import VMP3_FAMILY, VMP300_FAMILY
    from src.config import EC_LAB_CANDIDATE_PATHS

    from .base import AbstractDevice
    from .biologic import BioLogicVMP3Device, BioLogicVMP300Device
except ImportError as e:
    logging.critical(f"Failed to import a required module: {e}")
    raise e


def _find_ec_lab_path() -> Optional[str]:
    """
    自动定位 EC-Lab Development Package。

    这个目录必须包含 EClib DLL、blfind DLL、固件和 .ecc 技术文件。
    如果常见路径找不到，就弹出目录选择框，方便在不同电脑上部署。
    """
    for path in EC_LAB_CANDIDATE_PATHS:
        if os.path.isdir(path):
            logging.info(f"Found EC-Lab Development Package at: {path}")
            return path

    root_for_dialog = tk.Tk()
    root_for_dialog.withdraw()
    messagebox.showwarning(
        "EC-Lab Path Not Found",
        "Could not automatically find the 'EC-Lab Development Package' directory.\n"
        "Please locate it manually in the next step.",
    )
    user_path = filedialog.askdirectory(title="Please select the 'EC-Lab Development Package' folder")
    root_for_dialog.destroy()

    if os.path.isdir(user_path):
        logging.info(f"User selected EC-Lab Development Package at: {user_path}")
        return user_path
    return None


class DeviceManager:
    """
    管理电化学工作站连接、配置和通信。

    设计意图：
    - 协议层不直接依赖 BioLogic DLL 的细节。
    - 不同设备族的固件和 .ecc 文件名交给 device_plugin 处理。
    - 所有通道启停和数据读取都统一从这里进入，便于以后替换硬件或做模拟设备。
    """

    def __init__(self) -> None:
        self.EC_LAB_DEV_PKG_PATH = _find_ec_lab_path()
        if not self.EC_LAB_DEV_PKG_PATH:
            raise FileNotFoundError("EC-Lab Development Package path was not found or provided.")

        self.api: Optional[KBIO_api] = None
        self.conn_id: Optional[int] = None
        self.device_info: Any = None
        self.plugged_channels: List[int] = []
        self.device_plugin: Optional[AbstractDevice] = None

    def setup_and_connect(self) -> bool:
        """
        一键完成 API 初始化、设备发现、连接和固件加载。

        返回 True 表示设备已经可以加载 technique 并开始实验。
        """
        logging.info("--- Starting Full Device Setup ---")
        if not self.initialize_api():
            return False
        if not self.connect():
            return False
        if not self.load_firmware():
            self.disconnect()
            return False
        logging.info("--- Device Setup Successful ---")
        return True

    def initialize_api(self) -> bool:
        """初始化 KBIO API，并根据系统位数选择 32/64 位 DLL。"""
        if self.api:
            return True
        try:
            eclib_dll = "EClib64.dll" if KBIO_TYPES.c_is_64b else "EClib.dll"
            blfind_dll = "blfind64.dll" if KBIO_TYPES.c_is_64b else "blfind.dll"
            eclib_full_path = os.path.join(self.EC_LAB_DEV_PKG_PATH, eclib_dll)
            blfind_full_path = os.path.join(self.EC_LAB_DEV_PKG_PATH, blfind_dll)
            self.api = KBIO_api(eclib_file=eclib_full_path, blfind_file=blfind_full_path)
            logging.info(f"> EcLib version: {self.api.GetLibVersion()}")
            return True
        except Exception as e:
            logging.critical(f"Failed to initialize KBIO API: {e}", exc_info=True)
            self.api = None
            return False

    def find_devices(self) -> List[Any]:
        """扫描 USB 和 Ethernet 上可用的 BioLogic 设备。"""
        if not self.api and not self.initialize_api():
            return []
        try:
            logging.info("\n# Discovering all connected devices (USB & Ethernet)...")
            return self.api.FindEChemDev()
        except Exception as e:
            logging.error(f"Failed to find devices: {e}", exc_info=True)
            return []

    def connect(self, device: Optional[Any] = None) -> bool:
        """连接指定设备；如果没有传入设备，则默认连接扫描到的第一个设备。"""
        if not self.api:
            logging.error("API not initialized. Cannot connect.")
            return False

        if device is None:
            devices = self.find_devices()
            if not devices:
                logging.error("No devices found to connect to.")
                return False
            if len(devices) > 1:
                logging.warning(f"Multiple devices ({len(devices)}) found. Automatically connecting to the first one.")
            device = devices[0]

        try:
            # KBIO API 对 USB 和 Ethernet 设备使用不同地址字段，这里统一抽象成 target_addr。
            if isinstance(device, KBIO_TYPES.USB_device):
                target_addr = device.address
            elif isinstance(device, KBIO_TYPES.Ethernet_device):
                target_addr = device.config[0]
            else:
                raise TypeError(f"Unknown device type: {type(device)}")

            self.conn_id, self.device_info = self.api.Connect(target_addr)
            logging.info(f"> Connected to: {self.device_info.model} (ID: {self.conn_id}) at {target_addr}")

            self._create_device_plugin()

            # plugged_channels 只包含实际插入/可用的通道，上层示例默认选第一个通道运行。
            self.plugged_channels = list(self.api.PluggedChannels(self.conn_id))
            logging.info(f"> Plugged channels: {self.plugged_channels}")
            return True
        except Exception as e:
            logging.error(f"Failed to connect to device: {e}", exc_info=True)
            self.conn_id = None
            self.device_info = None
            self.device_plugin = None
            return False

    def _create_device_plugin(self) -> None:
        """根据仪器型号选择对应设备插件，隐藏固件和 technique 文件名差异。"""
        model_name = self.device_info.model.strip()
        if model_name in VMP3_FAMILY:
            self.device_plugin = BioLogicVMP3Device(self.EC_LAB_DEV_PKG_PATH)
        elif model_name in VMP300_FAMILY:
            self.device_plugin = BioLogicVMP300Device(self.EC_LAB_DEV_PKG_PATH)
        else:
            raise NotImplementedError(f"Unsupported device model: '{model_name}'. No matching device plugin found.")

    def load_firmware(self) -> bool:
        """只给尚未加载 kernel 的通道加载固件，避免重复操作浪费时间。"""
        if not self.conn_id or not self.api or not self.device_plugin:
            logging.error("Not connected or no device plugin created. Cannot load firmware.")
            return False
        try:
            channels_to_load = [
                ch for ch in self.plugged_channels if not self.api.GetChannelInfo(self.conn_id, ch).is_kernel_loaded
            ]
            if not channels_to_load:
                logging.info("Firmware already loaded on all plugged channels.")
                return True
            return self.device_plugin.load_firmware(self.api, self.conn_id, channels_to_load)
        except Exception as e:
            logging.error(f"Failed to load firmware: {e}", exc_info=True)
            return False

    def disconnect(self) -> None:
        """断开设备前先尝试停止所有通道，降低仪器留在运行态的风险。"""
        if self.api and self.conn_id is not None:
            try:
                logging.info("Stopping all plugged channels before disconnecting...")
                for ch in self.plugged_channels:
                    self.stop_channel(ch)
                time.sleep(0.5)
                logging.info("Disconnecting from instrument...")
                self.api.Disconnect(self.conn_id)
                logging.info("Successfully disconnected.")
            except Exception as e:
                logging.error(f"Error during disconnect: {e}", exc_info=True)
            finally:
                self.conn_id = None
                self.device_info = None
                self.plugged_channels = []
                self.device_plugin = None

    def load_technique(
        self, channel: int, technique_file: str, params: list, is_first: bool = True, is_last: bool = True
    ) -> bool:
        """把 technique 加载请求委托给当前设备族插件。"""
        if not self.device_plugin or not self.api or self.conn_id is None:
            return False
        try:
            return self.device_plugin.load_technique(
                self.api, self.conn_id, channel, technique_file, params, is_first, is_last
            )
        except Exception as e:
            logging.error(f"CH{channel} - Failed to delegate technique loading: {e}", exc_info=True)
            return False

    def start_channel(self, channel: int) -> bool:
        """启动指定通道上已经加载好的 technique 队列。"""
        if not self.api or self.conn_id is None:
            return False
        try:
            self.api.StartChannel(self.conn_id, channel)
            logging.info(f"CH{channel} - Started.")
            return True
        except Exception as e:
            logging.error(f"CH{channel} - Failed to start: {e}", exc_info=True)
            return False

    def stop_channel(self, channel: int) -> None:
        """停止指定通道；如果仪器已停止则不重复发送 StopChannel。"""
        if not self.api or self.conn_id is None:
            return
        try:
            cv = self.get_current_values(channel)
            if cv and cv.State != KBIO_TYPES.PROG_STATE.STOP.value:
                self.api.StopChannel(self.conn_id, channel)
                logging.info(f"CH{channel} - Stop command sent.")
            else:
                logging.debug(f"CH{channel} - Already stopped or no values retrieved.")
        except Exception as e:
            logging.error(f"CH{channel} - Failed to send stop command: {e}", exc_info=True)

    def get_data(self, channel: int) -> Tuple[Any, Any, Any]:
        """读取通道数据缓冲区，返回 KBIO 原始的 current values/data info/data buffer 三元组。"""
        if not self.api or self.conn_id is None:
            return (None, None, None)
        return self.api.GetData(self.conn_id, channel)

    def get_current_values(self, channel: int) -> Any:
        """读取通道实时状态，如运行/停止状态、电压电流等仪器当前值。"""
        if not self.api or self.conn_id is None:
            return None
        return self.api.GetCurrentValues(self.conn_id, channel)
