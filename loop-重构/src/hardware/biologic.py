"""BioLogic 设备族插件。

不同 BioLogic 型号使用的固件文件、FPGA 文件和 .ecc technique 文件名并不完全相同。
这些差异集中在本文件，上层 DeviceManager 只需要调用统一的 load_firmware/load_technique。
"""

import logging
import os
import time
from typing import Any, List

from .base import AbstractDevice

try:
    from kbio.kbio_tech import make_ecc_parms
except ImportError as e:
    logging.critical(f"Failed to import kbio package: {e}")
    raise e


class BioLogicVMP3Device(AbstractDevice):
    """
    BioLogic VMP3 设备族实现。

    VMP3 系列通常使用 kernel.bin、Vmp_ii_0437_a6.xlx、geis.ecc 和 loop.ecc。
    """

    def __init__(self, ec_lab_path: str) -> None:
        # 固件和 FPGA 文件都来自 EC-Lab Development Package 安装目录。
        self.kernel_bin_full_path = os.path.join(ec_lab_path, "kernel.bin")
        self.xlx_file_full_path = os.path.join(ec_lab_path, "Vmp_ii_0437_a6.xlx")
        self._geis_ecc = "geis.ecc"
        self._loop_ecc = "loop.ecc"
        logging.debug("BioLogicVMP3Device plugin initialized.")

    def load_firmware(self, api: Any, conn_id: int, channels: List[int]) -> bool:
        """加载 VMP3 系列固件，并逐通道验证 kernel 是否真的加载成功。"""
        logging.info(f"> Loading VMP3 family firmware on channels: {channels}")
        if not os.path.exists(self.kernel_bin_full_path):
            raise FileNotFoundError(f"VMP3 kernel binary not found: {self.kernel_bin_full_path}")

        fpga_path = self.xlx_file_full_path if os.path.exists(self.xlx_file_full_path) else None
        channel_map = api.channel_map(channels)
        api.LoadFirmware(conn_id, channel_map, firmware=self.kernel_bin_full_path, fpga=fpga_path, force=True)
        time.sleep(1)  # 给仪器一点时间完成固件切换，避免紧接着读取状态时不稳定。

        # 固件加载失败时不要继续实验，否则后续 LoadTechnique/StartChannel 会更难排查。
        for ch in channels:
            ch_info_after = api.GetChannelInfo(conn_id, ch)
            if not ch_info_after.is_kernel_loaded:
                raise RuntimeError(f"Kernel firmware failed to load on channel {ch}.")
        logging.info("> VMP3 kernel firmware loaded successfully.")
        return True

    def load_technique(
        self, api: Any, conn_id: int, channel: int, technique_file: str, params: list, is_first: bool, is_last: bool
    ) -> bool:
        """把 Python 参数列表转换成 KBIO 参数结构，并加载到指定通道。"""
        kbio_params = make_ecc_parms(api, *params)
        api.LoadTechnique(conn_id, channel, technique_file, kbio_params, first=is_first, last=is_last, display=False)
        return True

    @property
    def geis_ecc_filename(self) -> str:
        return self._geis_ecc

    @property
    def loop_ecc_filename(self) -> str:
        return self._loop_ecc


class BioLogicVMP300Device(AbstractDevice):
    """
    BioLogic VMP-300 设备族实现。

    VMP-300 系列使用 kernel4.bin、vmp_iv_0395_aa.xlx，以及带 4 后缀的 technique 文件。
    """

    def __init__(self, ec_lab_path: str) -> None:
        self.kernel_bin_full_path = os.path.join(ec_lab_path, "kernel4.bin")
        self.xlx_file_full_path = os.path.join(ec_lab_path, "vmp_iv_0395_aa.xlx")
        self._geis_ecc = "geis4.ecc"
        self._loop_ecc = "loop4.ecc"
        logging.debug("BioLogicVMP300Device plugin initialized.")

    def load_firmware(self, api: Any, conn_id: int, channels: List[int]) -> bool:
        """加载 VMP-300 系列固件，并验证每个通道的 kernel 状态。"""
        logging.info(f"> Loading VMP-300 family firmware on channels: {channels}")
        if not os.path.exists(self.kernel_bin_full_path):
            raise FileNotFoundError(f"VMP-300 kernel binary not found: {self.kernel_bin_full_path}")

        fpga_path = self.xlx_file_full_path if os.path.exists(self.xlx_file_full_path) else None
        channel_map = api.channel_map(channels)
        api.LoadFirmware(conn_id, channel_map, firmware=self.kernel_bin_full_path, fpga=fpga_path, force=True)
        time.sleep(1)  # 给仪器一点时间完成固件切换。

        # 逐通道确认，避免部分通道固件加载失败却继续运行。
        for ch in channels:
            ch_info_after = api.GetChannelInfo(conn_id, ch)
            if not ch_info_after.is_kernel_loaded:
                raise RuntimeError(f"Kernel firmware failed to load on channel {ch}.")
        logging.info("> VMP-300 kernel firmware loaded successfully.")
        return True

    def load_technique(
        self, api: Any, conn_id: int, channel: int, technique_file: str, params: list, is_first: bool, is_last: bool
    ) -> bool:
        """加载 VMP-300 对应的 .ecc technique。"""
        kbio_params = make_ecc_parms(api, *params)
        api.LoadTechnique(conn_id, channel, technique_file, kbio_params, first=is_first, last=is_last, display=False)
        return True

    @property
    def geis_ecc_filename(self) -> str:
        return self._geis_ecc

    @property
    def loop_ecc_filename(self) -> str:
        return self._loop_ecc
