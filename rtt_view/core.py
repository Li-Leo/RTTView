"""RTT session state, byte handling, and the single hardware worker."""

from __future__ import annotations

import codecs
import queue
import re
import threading
import time
from dataclasses import dataclass


RX_LIMIT = 64 * 1024
TX_LIMIT = 64 * 1024
ENDINGS = {"无": b"", "LF": b"\n", "CR": b"\r", "CRLF": b"\r\n"}


@dataclass(frozen=True)
class Connection:
    serial: int
    chip: str
    interface: str
    speed: int
    address: int | None
    dll: str = ""


@dataclass(frozen=True)
class Probe:
    serial: int
    model: str


@dataclass(frozen=True)
class Channel:
    index: int
    name: str
    size: int


@dataclass(frozen=True)
class Catalog:
    version: str
    path: str
    chips: tuple[str, ...]
    probes: tuple[Probe, ...]


@dataclass
class Transfer:
    channel: Channel
    payload: bytes
    deadline: float
    sent: int = 0


def parse_speed(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,5}", value.strip()):
        raise ValueError("速率请输入 5–50000 kHz 的整数。")
    speed = int(value)
    if not 5 <= speed <= 50000:
        raise ValueError("速率请输入 5–50000 kHz 的整数。")
    return speed


def parse_address(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    if not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,8}", value) or int(value, 16) == 0:
        raise ValueError("请输入有效的非零 32 位十六进制 RTT 地址。")
    return int(value, 16)


def encode_payload(value: str, mode: str, ending: str) -> bytes:
    if not value:
        raise ValueError("请输入要发送的数据。")
    if mode == "HEX":
        try:
            data = bytes.fromhex(value)
        except ValueError as exc:
            raise ValueError("HEX 数据需要成对的十六进制数字，例如 01 FF 0A。") from exc
    else:
        data = value.encode("utf-8") + ENDINGS[ending]
    if not data:
        raise ValueError("请输入要发送的数据。")
    if len(data) > TX_LIMIT:
        raise ValueError("单次发送最多 64 KiB。")
    return data


class ReceiveBuffer:
    """Bounded handoff to the UI. Count every read even if the display falls behind."""

    def __init__(self, limit: int = RX_LIMIT):
        self._limit = limit
        self._lock = threading.Lock()
        self._generation = 0
        self._pending = bytearray()
        self._total = 0
        self._omitted = 0

    def reset(self, generation: int, *, reset_total: bool = False) -> None:
        with self._lock:
            self._generation = generation
            self._pending.clear()
            self._omitted = 0
            if reset_total:
                self._total = 0

    def append(self, generation: int, data: bytes) -> None:
        with self._lock:
            self._total += len(data)
            if generation != self._generation:
                return
            self._pending.extend(data)
            overflow = len(self._pending) - self._limit
            if overflow > 0:
                del self._pending[:overflow]
                self._omitted += overflow

    def drain(self) -> tuple[bytes, int, int]:
        with self._lock:
            data = bytes(self._pending), self._total, self._omitted
            self._pending.clear()
            self._omitted = 0
            return data


class ReceiveHistory:
    """Retain raw bytes for switching views and decode UTF-8 across reads."""

    def __init__(self, limit: int = RX_LIMIT):
        self._limit = limit
        self.clear()

    def clear(self) -> None:
        self.raw = bytearray()
        self.omitted = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._column = 0

    def _render(self, data: bytes, mode: str) -> str:
        if mode == "UTF-8":
            return self._decoder.decode(data).replace("\x00", "␀")
        rows = []
        for byte in data:
            rows.append(f"{byte:02X}" + ("\n" if self._column == 15 else " "))
            self._column = (self._column + 1) % 16
        return "".join(rows)

    def render(self, mode: str) -> str:
        self._decoder.reset()
        self._column = 0
        return self._render(self.raw, mode)

    def append(self, data: bytes, omitted: int, mode: str) -> tuple[str, bool]:
        if omitted:
            # A gap makes the retained data on either side discontinuous.
            self.omitted += len(self.raw) + omitted
            self.raw.clear()
        self.raw.extend(data)
        overflow = max(0, len(self.raw) - self._limit)
        if overflow:
            # Trim in batches to avoid rebuilding the widget on every poll.
            trim = min(len(self.raw), max(overflow, self._limit // 4))
            del self.raw[:trim]
            self.omitted += trim
        replace = bool(omitted or overflow)
        return (self.render(mode) if replace else self._render(data, mode)), replace


class SessionWorker:
    POLL_INTERVAL = 0.015
    SEARCH_TIMEOUT = 5.0
    WRITE_TIMEOUT = 2.0

    def __init__(self, backend_factory):
        self.events = queue.SimpleQueue()
        self.received = ReceiveBuffer()
        self._commands = queue.Queue()
        self._cancel = threading.Event()
        self._backend_factory = backend_factory
        self._backend = None
        self._dll = None
        self._opened = False
        self._ready = False
        self._up = ()
        self._down = ()
        self._reading = None
        self._generation = 0
        self._transfer = None
        self._health_due = 0.0
        self._thread = threading.Thread(target=self._run, name="J-Link RTT", daemon=True)
        self._thread.start()

    def discover(self, dll: str) -> None:
        self._commands.put(("discover", dll))

    def connect(self, config: Connection, generation: int) -> None:
        self.received.reset(generation, reset_total=True)
        self._cancel.clear()
        self._commands.put(("connect", (config, generation)))

    def select_up(self, index: int | None, generation: int) -> None:
        self.received.reset(generation)
        self._commands.put(("select", (index, generation)))

    def send(self, channel: int, payload: bytes) -> None:
        self._commands.put(("send", (channel, payload)))

    def disconnect(self) -> None:
        self._cancel.set()
        self._commands.put(("disconnect", None))

    def shutdown(self) -> None:
        self._cancel.set()
        self._commands.put(("shutdown", None))

    def _emit(self, kind: str, value=None) -> None:
        self.events.put((kind, value))

    def _load(self, dll: str):
        if self._backend is None or self._dll != dll:
            self._backend = self._backend_factory(dll)
            self._dll = dll
        return self._backend

    def _connect(self, config: Connection, generation: int) -> None:
        self._emit("state", ("connecting", "正在连接 J-Link…"))
        backend = self._load(config.dll)
        if self._cancel.is_set():
            return
        self._opened = True
        backend.open_target(config)
        if self._cancel.is_set():
            return
        self._emit("state", ("searching", "目标已连接，正在查找 RTT 控制块…"))
        deadline = time.monotonic() + self.SEARCH_TIMEOUT
        backend.start_rtt(config.address)

        while not self._cancel.is_set():
            up, down = backend.channels()
            if self._cancel.is_set():
                return
            if up or down:
                self._up, self._down = up, down
                self._reading = up[0].index if up else None
                self._generation = generation
                self._health_due = time.monotonic() + 0.5
                self._ready = True
                self._emit("ready", (config, up, down))
                return
            if not backend.is_connected():
                raise ConnectionError("查找 RTT 控制块期间，J-Link 或目标芯片已断开。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("未找到可用的 RTT 通道。请确认目标固件已初始化 RTT，或填写控制块地址。")
            self._cancel.wait(min(0.06, remaining))

    def _begin_send(self, index: int, data: bytes) -> None:
        channel = next((item for item in self._down if item.index == index), None)
        if not self._ready or self._cancel.is_set() or channel is None:
            self._emit("sent", (0, len(data), "下行通道不可用"))
            return
        self._transfer = Transfer(channel, data, time.monotonic() + self.WRITE_TIMEOUT)

    def _finish_send(self, message: str) -> None:
        if self._transfer is not None:
            transfer = self._transfer
            self._transfer = None
            self._emit("sent", (transfer.sent, len(transfer.payload), message))

    def _disconnect(self, message: str) -> None:
        self._finish_send("连接已结束")
        self._ready = False
        self._up = self._down = ()
        self._reading = None
        if self._opened:
            self._opened = False
            try:
                self._backend.close()
            except Exception as exc:
                message = f"{message} 释放 J-Link 时发生错误（{exc}）。"
                self._backend = None
        self._emit("state", ("idle", message))

    def _poll(self) -> None:
        if not self._ready or self._cancel.is_set():
            return
        backend = self._backend
        now = time.monotonic()
        if now >= self._health_due:
            if not backend.is_connected():
                raise ConnectionError("J-Link 或目标芯片已断开。")
            self._health_due = now + 0.5
        if self._reading is not None:
            data = backend.read(self._reading, 8192)
            if data:
                self.received.append(self._generation, data)

        transfer = self._transfer
        if transfer is None or self._cancel.is_set():
            return
        if time.monotonic() >= transfer.deadline:
            self._finish_send("发送超时")
            return
        length = min(4096, transfer.channel.size - 1)
        part = transfer.payload[transfer.sent:transfer.sent + length]
        written = backend.write(transfer.channel.index, part)
        if not 0 <= written <= len(part):
            raise OSError(f"J-Link 返回无效的写入长度（{written}）。")
        transfer.sent += written
        if transfer.sent == len(transfer.payload):
            self._finish_send("发送完成")

    def _run(self) -> None:
        while True:
            command = None
            try:
                command, value = self._commands.get(
                    timeout=self.POLL_INTERVAL if self._ready else None,
                )
            except queue.Empty:
                pass

            try:
                if command == "shutdown":
                    self._disconnect("已断开")
                    self._emit("closed")
                    return
                if command == "discover":
                    try:
                        self._emit("catalog", self._load(value).catalog())
                    except Exception as exc:
                        self._emit("discover_failed", str(exc))
                elif command == "connect":
                    self._connect(*value)
                elif command == "select":
                    self._reading, self._generation = value
                elif command == "send":
                    self._begin_send(*value)
                elif command == "disconnect":
                    self._disconnect("已断开")
                self._poll()
            except Exception as exc:
                label = "连接失败" if command == "connect" else "会话已断开"
                self._disconnect(f"{label}：{exc}")
