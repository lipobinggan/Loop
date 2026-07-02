# src/hardware/base.py

from abc import ABC, abstractmethod
from typing import Any, List


class AbstractDevice(ABC):
    """
    An abstract base class that defines the common interface for all supported
    electrochemical workstations.

    This acts as a contract, ensuring that any device-specific plugin
    provides a consistent set of functionalities for the DeviceManager to use.
    """

    @abstractmethod
    def load_firmware(self, api: Any, conn_id: int, channels: List[int]) -> bool:
        """
        Loads the necessary firmware onto the device for the specified channels.

        :param api: The active KBIO_api instance.
        :param conn_id: The connection ID for the device.
        :param channels: A list of channel numbers to load firmware onto.
        :return: True if successful, False otherwise.
        """

    @abstractmethod
    def load_technique(
        self, api: Any, conn_id: int, channel: int, technique_file: str, params: list, is_first: bool, is_last: bool
    ) -> bool:
        """
        Loads a technique file with its parameters onto a specific channel.

        :param api: The active KBIO_api instance.
        :param conn_id: The connection ID for the device.
        :param channel: The target channel number.
        :param technique_file: The filename of the .ecc technique file.
        :param params: A list of kbio-formatted parameters for the technique.
        :param is_first: Boolean flag if this is the first technique in a sequence.
        :param is_last: Boolean flag if this is the last technique in a sequence.
        :return: True if successful, False otherwise.
        """

    @property
    @abstractmethod
    def geis_ecc_filename(self) -> str:
        """Returns the specific GEIS technique filename for this device family."""

    @property
    @abstractmethod
    def loop_ecc_filename(self) -> str:
        """Returns the specific LOOP technique filename for this device family."""
