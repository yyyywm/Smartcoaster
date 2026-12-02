import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from coaster_app.transport import DemoFeed, SerialFeed, available_ports


class FakePort:
    def __init__(self):
        self.writes = []
        self.written = threading.Event()
        self.write_at = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def write(self, data):
        self.writes.append(data)
        self.write_at = time.monotonic()
        self.written.set()

    def read_until(self, *_args):
        time.sleep(0.01)
        return b'{"status":{"weight_g":350,"state":"stable"}}\n'


class TransportTests(unittest.TestCase):
    def test_colored_firmware_sensor_timeout_is_logged_without_forwarding_it(self):
        port = FakePort()
        frames = iter([b"\x1b[0;33mW (100) coaster: HX711 read timeout\x1b[0m\n"] * 2)
        read_status = port.read_until
        port.read_until = lambda *args: next(frames, None) or read_status(*args)
        messages = queue.Queue()
        with patch("serial.Serial", return_value=port), self.assertLogs("smartcoaster") as log:
            feed = SerialFeed("COM7", messages)
            feed.start()
            try:
                self.assertEqual(messages.get(timeout=2), ("connection", True, "COM7"))
                self.assertEqual(messages.get(timeout=2)[1]["status"]["state"], "stable")
            finally:
                feed.stop()
        self.assertEqual(log.output, ["WARNING:smartcoaster:firmware.hx711_timeout port='COM7'"])

    def test_demo_drink_uses_firmware_return_event_order(self):
        messages = queue.Queue()
        feed = DemoFeed(messages)
        feed.simulate_drink(50)
        frames = [messages.get_nowait()[1] for _ in range(3)]
        self.assertEqual([frame["event"] for frame in frames],
                         ["cup_removed", "drink", "cup_placed"])
        self.assertEqual(frames[1]["weight_g"], frames[2]["weight_g"])
        self.assertEqual(frames[1]["ml"], 50)

    def test_calibration_command_is_written_as_json_line(self):
        port = FakePort()
        messages = queue.Queue()
        with patch("serial.Serial", return_value=port):
            feed = SerialFeed("COM7", messages)
            feed.send_command({"cmd": "set_cup_calibration", "empty_g": 120, "full_g": 620})
            started = time.monotonic()
            feed.start()
            try:
                self.assertTrue(port.written.wait(2.5))
                self.assertGreaterEqual(port.write_at - started, 0.8)
                self.assertEqual(port.writes[0],
                                 b'{"cmd":"set_cup_calibration","empty_g":120,"full_g":620}\n')
            finally:
                feed.stop()

    def test_port_list_prioritizes_readable_device_names(self):
        ports = [SimpleNamespace(device="COM18", description="USB Serial Device (COM18)",
                                 vid=0x303A, pid=0x1001),
                 SimpleNamespace(device="COM4", description="Other (COM4)", vid=None, pid=None)]
        with patch("serial.tools.list_ports.comports", return_value=ports):
            self.assertEqual(available_ports(), [("COM4", "Other"),
                                                 ("COM18", "ESP32-C3 USB")])
