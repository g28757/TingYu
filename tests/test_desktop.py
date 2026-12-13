"""Windows smoke tests. No microphone is opened and no keystrokes leave this process."""
import ctypes as ct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

import desktop as d


class TestHotkey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_native_press_repeat_release_and_unregister(self):
        hotkey = d.Hotkey(self.app)
        calls = []
        hotkey.pressed.connect(lambda: calls.append("down"))
        hotkey.released.connect(lambda: calls.append("up"))
        self.addCleanup(hotkey.close)
        hotkey.register("Ctrl+Shift+Alt+F9")
        post = d._function("PostMessageW", d.wt.BOOL, d.wt.HWND, d.wt.UINT, d.wt.WPARAM, d.wt.LPARAM)
        down = {0x11, 0x10, 0x12, 0x78}
        with patch.object(d, '_key_state', lambda key: 0x8000 if key in down else 0):
            for _ in range(2):
                self.assertTrue(post(None, d._WM_HOTKEY, hotkey._id, 0))
            loop = QEventLoop()
            QTimer.singleShot(60, loop.quit)
            loop.exec()
            self.assertEqual(calls, ["down"])
            down.remove(0x78)
            QTimer.singleShot(60, loop.quit)
            loop.exec()
            self.assertEqual(calls, ["down", "up"])
            self.assertFalse(hotkey._poll.isActive())
        hotkey.close()
        self.assertIsNone(hotkey._id)

    def test_release_any_key_and_press_again(self):
        key = d.Hotkey(self.app)
        events = []
        key.pressed.connect(lambda: events.append(1))
        key.released.connect(lambda: events.append(0))
        down = set()
        with patch.object(d, '_register', return_value=True), patch.object(d, '_unregister'), \
             patch.object(d, '_key_state', lambda code: 0x8000 if code in down else 0):
            key.register('Ctrl+Alt+Space')
            try:
                key._press()
                self.assertFalse(events)
                for code in (0x11, 0x12, 0x20):
                    down.update((0x11, 0x12, 0x20))
                    key._press()
                    key._press()
                    self.assertTrue(key.held())
                    down.remove(code)
                    key._check_release()
                    key._check_release()
                    self.assertFalse(key.held())
                self.assertEqual(events, [1, 0]*3)
                down.add(0x20)
                key._press()
                key.register("Shift+F2")
                self.assertEqual(events, [1, 0]*4)
            finally:
                key.close()

    def test_conflict_keeps_previous_binding(self):
        hotkey = d.Hotkey()
        with patch.object(d, "_register", side_effect=[True, False]), patch.object(d, "_unregister") as release:
            try:
                hotkey.register("Ctrl+Alt+Space")
                first = hotkey._id
                hotkey.register("ALT+CTRL+space")
                with self.assertRaises(RuntimeError):
                    hotkey.register("Ctrl+Shift+F3")
                self.assertEqual(hotkey._id, first)
                self.assertEqual(hotkey._keys, (0x4003, 0x20))
                release.assert_not_called()
            finally:
                hotkey.close()
            release.assert_called_once_with(None, first)

    def test_invalid_binding(self):
        for combination in ("", "Backspace", "Ctrl+CTRL+Y", "Ctrl+F12", "Alt+X+Y"):
            with self.assertRaises(ValueError):
                d._parse_hotkey(combination)

    def test_ctrl_win_and_rebinding(self):
        key = d.Hotkey()
        held = {0x11}
        with patch.object(d,'_key_state',lambda vk: 0x8000 if vk in held else 0), \
             patch.object(d,'_register',return_value=True) as register, \
             patch.object(d,'_unregister'), patch.object(d,'_send',return_value=2) as mask:
            try:
                key.register('Ctrl+Win')
                register.assert_not_called()
                self.assertFalse(key._chord_down())
                for win in (0x5b,0x5c):
                    held.add(win)
                    key._press()
                    self.assertTrue(key.held())
                    held.remove(win)
                    key._check_release()
                    self.assertFalse(key.held())
                self.assertEqual(mask.call_count,2)
                key.register('Ctrl+Alt+Space')
                self.assertFalse(key._pair.isActive())
                self.assertTrue(key._id)
            finally:
                key.close()

    def test_half_chord_only_increases_poll_rate(self):
        hotkey = d.Hotkey()
        self.addCleanup(hotkey.close)
        events, down = [], set()
        hotkey.pressed.connect(lambda: events.append(True))
        hotkey.released.connect(lambda: events.append(False))
        with patch.object(d, "_key_state", lambda k: 0x8000 if k in down else 0), \
                patch.object(d, "_send", return_value=2):
            hotkey.register("Ctrl+Win")
            for first, second in ((0x11, 0x5b), (0x5c, 0x11)):
                events.clear()
                down.add(first)
                hotkey._scan_pair()
                self.assertFalse(events)
                self.assertEqual(hotkey._pair.interval(), 4)
                down.add(second)
                hotkey._scan_pair()
                hotkey._scan_pair()
                self.assertEqual(events, [True])
                down.clear()
                hotkey._check_release()
                hotkey._scan_pair()
                self.assertEqual(events, [True, False])
                self.assertEqual(hotkey._pair.interval(), 15)


class TestInput(unittest.TestCase):
    def test_one_batch_preserves_ctrl_and_win_during_dictation(self):
        t=d.Target(1,2,3)
        def send(count,events,size):
            seq=[(e.data.keyboard.vk,e.data.keyboard.scan,e.data.keyboard.flags) for e in events]
            self.assertEqual(seq,[(232,0,0),(232,0,2),(91,0,3),(162,0,2),
                                  (0,ord('测'),4),(0,ord('测'),6),(162,0,0),
                                  (91,0,1),(232,0,0),(232,0,2)])
            return count
        with patch.object(d,'_identity',return_value=(1,2)), patch.object(d,'focus_target',return_value=t), \
             patch.object(d,'_key_state',lambda vk: 0x8000 if vk in (162,91) else 0), \
             patch.object(d,'_send',side_effect=send) as batch:
            d.insert_text(t,'测',dictating=True)
            self.assertEqual(batch.call_count,1)

    def test_structure_and_surrogates(self):
        self.assertEqual(ct.sizeof(d._Input), 40 if ct.sizeof(ct.c_void_p) == 8 else 28)
        events = d._keyboard_events("听A🙂")
        self.assertEqual([item.data.keyboard.scan for item in events[::2]], [ord("听"), 65, 0xD83D, 0xDE42])
        self.assertEqual([item.data.keyboard.flags for item in events], [4, 6] * 4)

    @patch.object(d, "_send")
    @patch.object(d, "_identity", return_value=(1, 2))
    @patch.object(d, "_modifiers_down", return_value=False)
    @patch.object(d, "_activate")
    @patch.object(d, "focus_target", return_value=d.Target(1, 2, 300))
    def test_changed_control_never_types(self, focus, activate, modifiers, identity, send):
        with self.assertRaisesRegex(RuntimeError, "输入焦点"):
            d.insert_text(d.Target(1, 2, 3), "不应发送")
        send.assert_not_called()
        activate.assert_not_called()

    @patch.object(d, "_send", return_value=6)
    @patch.object(d, "_identity", return_value=(1, 2))
    @patch.object(d, "_modifiers_down", return_value=False)
    @patch.object(d, "_activate")
    @patch.object(d, "_foreground", return_value=9)
    @patch.object(d, "focus_target", return_value=d.Target(1, 2, 3))
    def test_explicit_restore_and_newlines(self, focus, foreground, activate, modifiers, identity, send):
        d.insert_text(d.Target(1, 2, 3), "你\r\nA", restore=True)
        activate.assert_called_once_with(1)
        count, events, _ = send.call_args.args
        self.assertEqual(count, 6)
        self.assertEqual([item.data.keyboard.scan for item in events[::2]], [ord("你"), 32, 65])


class TestTheme(unittest.TestCase):
    def test_foreground_page_sampling(self):
        def client(hwnd,ptr):
            ptr._obj.right = ptr._obj.bottom = 100
            return True
        def overlay(hwnd,ptr):
            ptr._obj.top,ptr._obj.bottom = 69,100
            ptr._obj.right = 100
            return True
        with patch.multiple(d,_foreground=lambda:1,_client_rect=client,_screen_point=lambda *_: True,
                            _window_rect=overlay,_get_dc=lambda _: 99), \
             patch.object(d,'_pixel',side_effect=[0x101010]*4+[0xffffff,0xffffffff]) as get, \
             patch.object(d,'_release_dc') as release:
            self.assertEqual(d.page_brightness(3),16)
            self.assertEqual(get.call_count,6)
            release.assert_called_once_with(None,99)


class TestAudio(unittest.TestCase):
    def setUp(self):
        self.audio = SimpleNamespace(
            query_hostapis=lambda: [
                {"name": "MME", "devices": [0], "default_input_device": 0},
                {"name": "Windows WASAPI", "devices": [1, 2], "default_input_device": 2},
            ],
            query_devices=lambda: [
                {"max_input_channels": 1, "name": "MME 麦克风"},
                {"max_input_channels": 0, "name": "扬声器"},
                {"max_input_channels": 2, "name": "麦克风阵列"},
            ],
            WasapiSettings=Mock(),
            InputStream=Mock(),
            CallbackAbort=ValueError,
        )
        self.modules = patch.dict(sys.modules, {"sounddevice": self.audio})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.mic = d.AudioDevice()
        self.addCleanup(self.mic.stop)
        self.frames, self.errors = [], []

    def test_start_stop_and_default(self):
        self.assertEqual(d.list_devices(), [(-1, "系统默认"), (2, "麦克风阵列")])
        self.audio.InputStream.assert_not_called()
        self.mic.start(-1, self.frames.append, self.errors.append)
        options = self.audio.InputStream.call_args.kwargs
        self.audio.WasapiSettings.assert_called_once_with(auto_convert=True)
        self.assertEqual(options["device"], 2)
        self.assertEqual((options["samplerate"], options["channels"], options["blocksize"]), (16000, 1, 320))
        source = np.ones((320, 1), dtype=np.float32)
        options["callback"](source, 320, None, None)
        source.fill(0)
        self.assertEqual(self.frames[0].shape, (320,))
        self.assertTrue(np.all(self.frames[0] == 1))
        self.mic.stop()
        options["finished_callback"]()
        self.assertFalse(self.errors)
        self.audio.InputStream.return_value.close.assert_called_once()

    def test_unplug_and_missing_device(self):
        with self.assertRaises(RuntimeError):
            self.mic.start(5, self.frames.append, self.errors.append)
        self.audio.InputStream.assert_not_called()
        self.mic.start(2, self.frames.append, self.errors.append)
        options = self.audio.InputStream.call_args.kwargs
        options["finished_callback"]()
        options["finished_callback"]()
        self.assertEqual(len(self.errors), 1)
        with self.assertRaises(self.audio.CallbackAbort):
            options["callback"](np.ones((320, 1)), 320, None, None)
        self.assertFalse(self.frames)


if __name__ == "__main__":
    unittest.main()
