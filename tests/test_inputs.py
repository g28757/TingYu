"""Input selection and hot-plug tests, without opening a physical microphone."""
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desktop
from endpoints import Inputs
from memory import Memory


ARRAY = "wasapi:array"
USB = "wasapi:usb"
BT = "wasapi:bt"


class AudioFailure(Exception):
    pass


class TestInputs(unittest.TestCase):
    def setUp(self):
        self.devices = Inputs({ARRAY: "内置阵列"}, ARRAY)
        self.table = self.next_table = {ARRAY: 1}
        self.events = []
        self.mic = desktop.AudioDevice()
        self.streams = []
        self.errors = []

        def terminate():
            self.assertIsNone(self.mic._stream)
            self.assertEqual(self.sd._initialized, 1)
            self.sd._initialized = 0
            self.events.append("release")

        def initialize():
            self.assertEqual(self.sd._initialized, 0)
            self.sd._initialized = 1
            self.table = self.next_table
            self.events.append("rebuild")

        def stream(**options):
            self.events.append(("open", options["device"]))
            result = Mock()
            result.options = options
            self.streams.append(result)
            return result

        self.sd = SimpleNamespace(
            _libname="simulated", _initialized=1, _terminate=terminate, _initialize=initialize,
            PortAudioError=AudioFailure, CallbackAbort=ValueError,
            WasapiSettings=Mock(), InputStream=Mock(side_effect=stream),
        )
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(self.mic.stop)
        stack.enter_context(patch.dict(sys.modules, {"sounddevice": self.sd}))
        stack.enter_context(patch.object(desktop, "_audio_devices", side_effect=lambda: (
            "Windows WASAPI", 1, {index: key for key, index in self.table.items()})))
        self.keys = stack.enter_context(patch.object(desktop.endpoints, "portaudio_keys",
                                                    side_effect=lambda sd, indices: self.table))
        self.read = stack.enter_context(patch.object(desktop.endpoints, "scan", side_effect=lambda: self.devices))

    def start(self, selection=-1):
        self.mic.start(selection, lambda _: None, self.errors.append)

    def test_hotplug_while_idle_and_indices_reused(self):
        self.assertEqual(self.mic.prepare(self.devices), {1: ARRAY})
        self.devices = Inputs({ARRAY: "内置阵列", USB: "外接麦克风"}, USB)
        self.next_table = {USB: 1, ARRAY: 7}
        self.assertEqual(self.mic.prepare(self.devices), {7: ARRAY, 1: USB})
        self.assertEqual(self.events, ["release", "rebuild"])
        self.sd.InputStream.assert_not_called()
        self.start(ARRAY)
        self.assertEqual(self.events[-1], ("open", 7))
        self.mic.stop()
        self.start()
        self.assertEqual(self.events[-1], ("open", 1))
        self.assertEqual(self.mic.active_key, USB)

    def test_serial_worker_first_packet_before_start_returns(self):
        import numpy as np
        events = []
        worker = desktop.Microphone()
        self.addCleanup(worker.shutdown)
        ready = threading.Event()
        def opened(**kw):
            native = Mock()
            def first():
                kw["callback"](np.ones((320, 1), "f"), 320, None, None)
                events.append("returned")
                ready.set()
            native.start.side_effect = first
            native.close.side_effect = lambda **_: events.append("closed")
            return native
        self.sd.InputStream.side_effect = opened
        def receive(packet):
            events.append((worker.active_key, worker.active_name, len(packet)))
        worker.start(ARRAY, receive, self.errors.append)
        self.assertTrue(ready.wait(4))
        worker.stop()
        worker.prepare(self.devices)
        self.assertEqual(events, [(ARRAY, "内置阵列", 320), "returned", "closed"])
        self.assertIsNone(worker.active_key)
        self.assertFalse(self.errors)

    def test_serial_worker_open_failure_and_retry(self):
        worker = desktop.Microphone()
        self.addCleanup(worker.shutdown)
        failed, retry = threading.Event(), threading.Event()
        self.sd.InputStream.side_effect = AudioFailure()
        def error(message):
            self.errors.append(message)
            failed.set()
        worker.start(ARRAY, lambda _:None, error)
        self.assertTrue(failed.wait(4))
        self.assertEqual(len(self.errors), 1)
        self.assertIn("麦克风", self.errors[0])
        worker.stop()
        self.sd.InputStream.side_effect = None
        self.sd.InputStream.return_value.start.side_effect = retry.set
        worker.start(ARRAY, lambda _:None, error)
        self.assertTrue(retry.wait(4))
        worker.stop()
        worker.prepare(self.devices)
        self.assertEqual(len(self.errors), 1)
        self.sd.InputStream.return_value.close.assert_called_once()

    def test_new_device_before_refresh_or_during_other_hold(self):
        self.start(ARRAY)
        self.devices = Inputs({ARRAY: "内置阵列", BT: "蓝牙耳机"}, BT)
        self.next_table = {ARRAY: 4, BT: 6}
        self.assertEqual(self.mic.prepare(self.devices), {})
        with self.assertRaisesRegex(RuntimeError, "已开启"):
            self.start(BT)
        self.assertEqual(self.events, [("open", 1)])
        self.assertEqual(self.mic.active_key, ARRAY)
        self.mic.stop()
        self.start()
        self.assertEqual(self.events[-3:], ["release", "rebuild", ("open", 6)])
        self.streams[0].options["finished_callback"]()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.mic.active_key, BT)

    def test_default_changes_without_index_change(self):
        self.table = {ARRAY: 1, BT: 6}
        self.devices = Inputs({ARRAY: "阵列", BT: "蓝牙"}, BT)
        self.start()
        self.mic.stop()
        self.devices = Inputs(self.devices.names, ARRAY)
        self.start()
        self.assertEqual(self.events, [("open", 6), ("open", 1)])
        self.mic.stop()
        self.start(BT)
        self.assertEqual(self.events[-1], ("open", 6))

    def test_removed_pin_temporarily_falls_back_and_returns(self):
        self.table = {ARRAY: 1, BT: 6}
        self.start(BT)
        self.assertEqual(self.mic.active_key, ARRAY)
        self.mic.stop()
        self.devices = Inputs({ARRAY: "阵列", BT: "蓝牙"}, ARRAY)
        self.start(BT)
        self.assertEqual(self.mic.active_key, BT)
        self.assertEqual(self.events, [("open", 1), ("open", 6)])

    def test_no_default_or_no_input(self):
        for snapshot in [Inputs({}, None), Inputs({USB: "外接麦克风"}, None)]:
            self.devices = snapshot
            with self.assertRaisesRegex(RuntimeError, "默认麦克风"):
                self.start()
        self.assertEqual(self.events, [])
        self.next_table = {USB: 4}
        self.start(USB)
        self.assertEqual(self.events[-1], ("open", 4))

    def test_stale_handle_retries_once_only(self):
        self.sd.InputStream.side_effect = [AudioFailure(), Mock()]
        self.next_table = {ARRAY: 9}
        self.start()
        self.assertEqual(self.events, ["release", "rebuild"])
        self.assertEqual(self.sd.InputStream.call_args.kwargs["device"], 9)
        self.mic.stop()
        self.sd.InputStream.side_effect = AudioFailure()
        with self.assertRaisesRegex(RuntimeError, "无法打开"):
            self.start()
        self.assertEqual(self.sd.InputStream.call_count, 4)
        self.assertIsNone(self.mic._stream)
        self.assertIsNone(self.mic.active_key)

    def test_dead_endpoint_metadata_and_initialization_retry(self):
        self.keys.side_effect = [OSError("unplugged"), {ARRAY: 1}]
        self.start()
        self.assertEqual(self.events, ["release", "rebuild", ("open", 1)])
        self.mic.stop()
        self.sd._initialized = 0
        self.keys.side_effect = [{ARRAY: 1}]
        self.start()
        self.assertEqual(self.events[-2:], ["rebuild", ("open", 1)])

    def test_missing_key_does_not_use_an_unrelated_number(self):
        self.devices = Inputs({USB: "USB"}, USB)
        with self.assertRaisesRegex(RuntimeError, "不可用"):
            self.start(USB)
        self.assertEqual(self.events, ["release", "rebuild"])
        self.sd.InputStream.assert_not_called()

    def test_duplicate_names_are_stable_and_selectable(self):
        a = Inputs({BT: "耳机", USB: "耳机"}, BT)
        b = Inputs({USB: "耳机", BT: "耳机"}, BT)
        self.assertEqual(a.rows(), b.rows())
        self.assertEqual(len({label for _, label in a.rows()}), 3)
        self.assertEqual(set(dict(a.rows())), {-1, USB, BT})
        self.devices, self.table = a, {BT: 4, USB: 5}
        self.start(USB)
        self.assertEqual(self.events[-1], ("open", 5))

    def test_pin_round_trip_legacy_default_and_encryption(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "temporary.bin"
            profile = Memory(path)
            for key in [1, BT, USB, -1]:
                profile.update_settings({"device": key})
                self.assertEqual(Memory(path).settings["device"], key)
                self.assertNotIn(b"wasapi:", path.read_bytes())
            for invalid in [-2, True, "anything", "wasapi:", "wasapi:" + "A" * 1024]:
                profile.update_settings({"device": invalid})
                self.assertEqual(profile.settings["device"], -1)


if __name__ == "__main__":
    unittest.main()
