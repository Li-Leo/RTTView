import os
import queue
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from rtt_view.core import (
    Channel, Connection, ReceiveBuffer, ReceiveHistory, SessionWorker, encode_payload,
)
from rtt_view.settings import load_settings, save_settings, settings_path


CONFIG = Connection(12345, "STM32F407VG", "SWD", 4000, 0x20000000)
UP = (Channel(0, "Terminal", 256), Channel(2, "Trace", 256))
DOWN = (Channel(1, "Command", 5),)


class SimulatedLink:
    def __init__(self):
        self.connected = False
        self.opens = 0
        self.closes = 0
        self.found = True
        self.down = DOWN
        self.address = None
        self.up_data = queue.Queue()
        self.write_results = queue.Queue()
        self.writes = bytearray()
        self.attempts = []

    def open_target(self, config):
        self.connected = True
        self.opens += 1

    def start_rtt(self, address):
        self.address = address

    def channels(self):
        return (UP, self.down) if self.found else ((), ())

    def is_connected(self):
        return self.connected

    def read(self, index, count):
        if not self.connected:
            raise ConnectionError("probe removed")
        try:
            return self.up_data.get_nowait()
        except queue.Empty:
            return b""

    def write(self, index, data):
        self.attempts.append((index, data))
        try:
            length = min(len(data), self.write_results.get_nowait())
        except queue.Empty:
            length = len(data)
        self.writes.extend(data[:length])
        return length

    def close(self):
        self.connected = False
        self.closes += 1


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.link = SimulatedLink()
        self.worker = SessionWorker(lambda _: self.link)
        self.worker.WRITE_TIMEOUT = 0.1
        self.worker.SEARCH_TIMEOUT = 0.09
        self.addCleanup(self.stop)

    def stop(self):
        self.worker.shutdown()
        self.wait_for("closed")

    def wait_for(self, *kinds):
        deadline = time.monotonic() + 2
        while True:
            event = self.worker.events.get(timeout=max(0, deadline - time.monotonic()))
            if event[0] in kinds:
                return event[1]

    def connect(self, generation=1):
        self.worker.connect(CONFIG, generation)
        config, up, down = self.wait_for("ready")
        self.assertEqual(config, CONFIG)
        self.assertEqual(self.link.address, CONFIG.address)
        return up, down

    def test_short_write_retries_only_the_unwritten_payload(self):
        self.connect()
        for length in (2, 0, 3):
            self.link.write_results.put(length)
        self.worker.send(1, b"hello!")
        self.assertEqual(self.wait_for("sent"), (6, 6, "发送完成"))
        self.assertEqual(self.link.writes, b"hello!")
        self.assertEqual(self.link.attempts, [(1, b"hell"), (1, b"llo!"), (1, b"llo!"), (1, b"!")])

    def test_full_buffer_reports_partial_send(self):
        self.connect()
        self.link.write_results.put(2)
        for _ in range(20):
            self.link.write_results.put(0)
        self.worker.send(1, b"abcdef")
        self.assertEqual(self.wait_for("sent"), (2, 6, "发送超时"))
        self.assertEqual(self.link.writes, b"ab")

    def test_receive_only_session(self):
        self.link.down = ()
        up, down = self.connect()
        self.assertEqual(up, UP)
        self.assertEqual(down, ())
        self.worker.send(0, b"test")
        self.assertEqual(self.wait_for("sent"), (0, 4, "下行通道不可用"))

    def test_timeout_and_target_loss_release_probe_for_reconnection(self):
        self.link.found = False
        self.worker.connect(CONFIG, 1)
        self.assertEqual(self.wait_for("state")[0], "connecting")
        self.assertEqual(self.wait_for("state")[0], "searching")
        state, detail = self.wait_for("state")
        self.assertEqual(state, "idle")
        self.assertIn("控制块", detail)
        self.assertEqual(self.link.closes, 1)
        self.link.found = True
        self.connect(2)
        self.link.connected = False
        self.assertEqual(self.wait_for("state")[0], "idle")
        self.connect(3)
        self.worker.disconnect()
        self.assertEqual(self.wait_for("state"), ("idle", "已断开"))
        self.assertEqual((self.link.opens, self.link.closes), (3, 3))


class DataTests(unittest.TestCase):
    def test_utf8_across_reads_and_hex_view(self):
        history = ReceiveHistory()
        raw = "你好".encode("utf-8")
        self.assertEqual(history.append(raw[:2], 0, "UTF-8"), ("", False))
        self.assertEqual(history.append(raw[2:4], 0, "UTF-8"), ("你", False))
        self.assertEqual(history.append(raw[4:], 0, "UTF-8"), ("好", False))
        self.assertEqual(history.render("HEX").strip(), raw.hex(" ").upper())
        self.assertEqual(history.render("UTF-8"), "你好")

    def test_overflow_is_bounded_and_discards_stale_channel_data(self):
        pending = ReceiveBuffer(4)
        pending.reset(1)
        pending.append(0, b"old")
        pending.append(1, b"abcde")
        self.assertEqual(pending.drain(), (b"bcde", 8, 1))
        self.assertEqual(pending.drain(), (b"", 8, 0))
        history = ReceiveHistory(4)
        history.append(b"xy", 0, "UTF-8")
        self.assertEqual(history.append(b"bcde", 1, "UTF-8"), ("bcde", True))
        self.assertEqual(history.omitted, 3)

    def test_send_formats_and_invalid_hex(self):
        for invalid in ("", "  ", "FF 0", "0xAA", "ZZ"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                encode_payload(invalid, "HEX", "LF")
        self.assertEqual(encode_payload("00 FE 0a", "HEX", "CRLF"), b"\x00\xfe\n")
        self.assertEqual(encode_payload("你好", "UTF-8", "CRLF"), "你好\r\n".encode())

    def test_settings_round_trip_and_malformed_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"LOCALAPPDATA": folder}):
                path = settings_path()
            self.assertEqual(path, Path(folder) / "RTTView" / "settings.json")
            self.assertIsNone(load_settings(path))
            save_settings(path, CONFIG)
            self.assertEqual(load_settings(path), CONFIG)
            path.write_text("{broken file", encoding="utf-8")
            self.assertIsNone(load_settings(path))


if __name__ == "__main__":
    unittest.main()
