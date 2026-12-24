"""PyLink adapter. All native calls run on the session worker."""

from __future__ import annotations

import winreg
from ctypes.util import find_library
from pathlib import Path

import pylink
from pylink.enums import JLinkInterfaces, JLinkRTTErrors
from pylink.errors import JLinkRTTException

from .core import Catalog, Channel, Connection, Probe


class _Link(pylink.JLink):
    def get_device_index(self, chip_name: str) -> int:
        # PyLink 1.7 also rejects zero, the index of the first supported device.
        if self.num_supported_devices():
            first = self.supported_device(0).name
            if first and first.casefold() == chip_name.casefold():
                return 0
        return super().get_device_index(chip_name)


def installed_dlls():
    name = "JLink_x64.dll"
    for registry_view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\SEGGER\J-Link", 0,
                winreg.KEY_READ | registry_view,
            ) as key:
                install_dir, _ = winreg.QueryValueEx(key, "InstallPath")
        except OSError:
            continue
        yield Path(install_dir) / name
    yield from map(Path, pylink.Library.find_library_windows())
    if sdk := find_library("JLink_x64"):
        yield Path(sdk)


class JLinkBackend:
    def __init__(self, dll: str):
        self._link = None
        self._rtt_started = False
        self._chips = None
        self._library, self.path = self._load_library(dll)

    @staticmethod
    def _load_library(dll: str) -> tuple[pylink.Library, str]:
        candidates = (Path(dll).expanduser(),) if dll else installed_dlls()
        errors = []
        for path in dict.fromkeys(candidates):
            if not path.is_file():
                if dll:
                    raise FileNotFoundError(f"DLL 文件不存在（{path}）。")
                continue
            path = path.resolve()
            try:
                library = pylink.Library(str(path), use_tmpcpy=False)
                # A loadable DLL may belong to another component of the software pack.
                check = pylink.JLink(lib=library)
                if not check.version:
                    raise ValueError("无法读取 J-Link DLL 版本。")
                return library, str(path)
            except (OSError, AttributeError, ValueError) as exc:
                errors.append(f"{path.name}：{exc}")
        if errors:
            raise OSError(f"无法加载 64 位 J-Link DLL。{errors[0]}")
        raise FileNotFoundError("未找到 JLink_x64.dll。请安装 SEGGER J-Link 软件包或手动选择 DLL。")

    def catalog(self) -> Catalog:
        link = pylink.JLink(lib=self._library)
        if self._chips is None:
            names = {link.supported_device(i).name for i in range(link.num_supported_devices())}
            self._chips = tuple(sorted(filter(None, names), key=str.casefold))
        probes = tuple(
            Probe(item.SerialNumber, item.acProduct.decode("utf-8", "replace") or "J-Link")
            for item in sorted(link.connected_emulators(), key=lambda item: item.SerialNumber)
        )
        return Catalog(link.version, self.path, self._chips, probes)

    def open_target(self, config: Connection) -> None:
        self._link = _Link(lib=self._library)
        self._link.open(serial_no=config.serial)
        interface = getattr(JLinkInterfaces, config.interface)
        if not self._link.set_tif(interface):
            raise ConnectionError(f"无法将探针切换到 {config.interface}。")
        self._link.connect(config.chip, speed=config.speed)
        if not self.is_connected():
            raise ConnectionError("未能连接目标。请检查芯片型号、供电和调试引脚。")

    def start_rtt(self, address: int | None) -> None:
        self._link.rtt_start(block_address=address)
        self._rtt_started = True

    def channels(self) -> tuple[tuple[Channel, ...], tuple[Channel, ...]]:
        try:
            up = self._descriptors(self._link.rtt_get_num_up_buffers(), up=True)
            down = self._descriptors(self._link.rtt_get_num_down_buffers(), up=False)
            return up, down
        except JLinkRTTException as exc:
            if exc.code == JLinkRTTErrors.RTT_ERROR_CONTROL_BLOCK_NOT_FOUND:
                return (), ()
            raise

    def _descriptors(self, count: int, *, up: bool) -> tuple[Channel, ...]:
        if not 0 <= count <= 1024:
            raise OSError(f"RTT 控制块的通道数量无效（{count}）。")
        channels = []
        for index in range(count):
            item = self._link.rtt_get_buf_descriptor(index, up)
            if item.SizeOfBuffer > 1:
                channels.append(
                    Channel(index, item.acName.decode("utf-8", "replace"), item.SizeOfBuffer),
                )
        return tuple(channels)

    def is_connected(self) -> bool:
        return bool(self._link and self._link.target_connected())

    def read(self, index: int, count: int) -> bytes:
        return bytes(self._link.rtt_read(index, count))

    def write(self, index: int, value: bytes) -> int:
        return self._link.rtt_write(index, value)

    def close(self) -> None:
        link, self._link = self._link, None
        if link is not None:
            try:
                if self._rtt_started:
                    link.rtt_stop()
            finally:
                self._rtt_started = False
                link.close()
