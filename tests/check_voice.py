"""Offscreen speaker setup, unbinding, device loss and hotkey exclusion.
All recordings use the bundled public test files in a temporary user profile.
"""
import os
import sys
from contextlib import ExitStack
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from PySide6.QtCore import QTimer, QEvent, Qt
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from PySide6.QtGui import QFontDatabase, QFont
import app
import benchmark
import desktop
from endpoints import Inputs
from voiceprint import VoiceStore


KEY = "wasapi:test-dji"


class SimulatedMic:
    def __init__(self):
        self.starts = self.stops = 0
        self.active_key = None
        self.active_name = ""
        self.overflowed = False

    def start(self, device, capture, failed):
        assert self.active_key is None
        self.starts += 1
        self.active_key = KEY
        self.active_name = "DJI Mic Mini 2"
        self.capture, self.failed = capture, failed

    def prepare(self, _):
        assert self.active_key is None
        return {}

    def stop(self):
        if self.active_key:
            self.stops += 1
        self.active_key = None

    def feed(self, samples):
        assert self.active_key
        for pos in range(0, len(samples), 320):
            self.capture(samples[pos:pos + 320])


def main():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    for family in ("msyh.ttc", "msyhbd.ttc", "SegoeIcons.ttf", "segoeui.ttf", "SegUIVar.ttf", "segmdl2.ttf"):
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + family)
    qt.setFont(QFont("Microsoft YaHei UI", 10))
    errors, messages = [], []
    def wait(until, label):
        deadline = time.monotonic() + 20
        while not until():
            qt.processEvents()
            if time.monotonic() > deadline:
                raise AssertionError(label)
            time.sleep(.005)

    with tempfile.TemporaryDirectory() as folder, ExitStack() as patches:
        data = Path(folder)
        mic = SimulatedMic()
        patches.enter_context(patch.object(sys, "excepthook", lambda _, exc, tb: errors.append(exc)))
        patches.enter_context(patch.object(app, "DATA", data))
        patches.enter_context(patch.object(QSystemTrayIcon, "show", lambda *_: None))
        patches.enter_context(patch.multiple(desktop, _register=lambda *_: True, _unregister=lambda *_: True,
                              _key_state=lambda *_: 0, _send=lambda *_: 0, focus_target=lambda: None,
                              Microphone=lambda: mic))
        w = app.ui.Window()
        w.show()
        w.tray.hide()
        patches.enter_context(patch.object(w, "notify", lambda text: messages.append(text)))
        c = app.Controller(w)
        c.watch.stop()
        c.input_watcher.close()
        c.on_status("本地引擎", True, ("dual",))
        attached = Inputs({KEY: "耳机 (DJI Mic Mini 2 Hands-Free)"}, KEY)
        c.set_devices(attached)
        w._go(3)
        qt.processEvents()
        action = c.voice
        mode = lambda: c.memory.learning.cfg["voice"]
        def check():
            if errors:
                raise errors.pop(0)
            assert w.voice_mode.currentData() == mode()
            assert w.voice_choices[mode()].isChecked()

        def cycle(fun):
            def exercise():
                try:
                    dialog = action.dialog
                    assert QApplication.activeModalWidget() is dialog
                    fun(dialog)
                except BaseException as exc:
                    errors.append(exc)
                    if action.dialog:
                        action.dialog.reject()
            QTimer.singleShot(50, exercise)
            action.choose("manage" if action.store.exists else "mine")
            check()

        try:
            assert mode() == "auto" and not w.audio_mode.isEnabled()
            assert "DJI" in w.voice_hint.text()
            w.voice_choices["off"].trigger()
            check()
            assert mode() == "off" and w.audio_mode.isEnabled()
            w.voice_mode.activated.emit(w.voice_mode.findData("near"))
            check()
            assert mode() == "near" and not w.audio_mode.isEnabled()
            w.prosody.click()
            assert c.memory.learning.cfg["prosody"] and app.Memory(c.memory.path).learning.cfg["prosody"]
            w.set_capture_state(True, 0)
            assert not w.voice_menu.isEnabled() and not w.voice_mode.isEnabled()
            w.set_capture_state(False, 0)
            print("Device defaults, tray and settings synchronized")

            def interrupted(v):
                assert not v.save.isEnabled()
                c.begin("hotkey")
                assert mic.starts == 0
                v.hold.pressed.emit()
                assert action.recording and mic.starts == 1
                c.begin("hotkey")
                assert mic.starts == 1
                c.set_devices(Inputs({}, None))
                c.set_devices(Inputs({}, None))
                assert not action.recording and mic.active_key is None
                v.hold.released.emit()
                c.set_devices(attached)
                v.hold.pressed.emit()
                assert action.recording
                qt.sendEvent(v, QEvent(QEvent.WindowDeactivate))
                assert not action.recording and not action.busy and not v.save.isEnabled()
                v.hold.released.emit()
                v.reject()
            cycle(interrupted)
            assert mode() == "near" and not action.store.exists
            print("Unplug, window deactivation, cancel and dictation exclusion OK")

            def enroll_and_save(v):
                v.hold.pressed.emit()
                mic.feed(benchmark.sample("zh")[:18000])
                v.hold.released.emit()
                wait(lambda: not action.busy, "analyzing short sample")
                assert not v.save.isEnabled() and "短" in v.status.text()
                v.hold.pressed.emit()
                mic.feed(benchmark.sample("zh"))
                v.hold.released.emit()
                wait(lambda: not action.busy, "analyzing enrollment")
                assert v.save.isEnabled() and not action.store.exists, v.status.text()
                assert not c.jobs and not c.memory.history
                v.save.click()
            cycle(enroll_and_save)
            assert action.store.exists and mode() == "mine"
            path = data / "speaker.bin"
            assert VoiceStore(path).load().speaker.shape == (192,)
            assert not any(p.suffix in {".wav", ".pcm", ".npy"} for p in data.iterdir())
            w.voice_choices["near"].trigger()
            w.voice_choices["mine"].trigger()
            check()
            assert mode() == "mine" and w.manage_voice.text() == "管理我的声音"
            saved = path.read_bytes()
            cycle(lambda v: v.reject())
            assert path.read_bytes() == saved and mode() == "mine"
            print("Short input rejected, explicit encrypted enrollment and re-open OK")

            def supplement(v):
                def attempt(button, x):
                    button.pressed.emit()
                    assert action.recording
                    mic.feed(x)
                    action.tick()
                    button.released.emit()
                    wait(lambda:not action.busy,"analyzing sample")
                    assert not action.recording and not mic.active_key
                assert v.total==1 and not v.save.isEnabled() and v.try_voice.isEnabled()
                v.replace_btn.click()
                assert not v.total and not v.try_voice.isEnabled()
                v.replace_btn.click()
                assert v.total==1 and path.read_bytes()==saved
                phrase = v.phrase.text()
                v.next.click()
                assert v.phrase.text()!=phrase
                if "--render" in sys.argv:
                    assert v.grab().save(str(Path(__file__).resolve().parents[1]/"work"/"voice-supplement.png"))
                x=benchmark.sample("zh")
                attempt(v.hold, np.tile(x,4))
                assert v.total==2 and v.undo.isVisible() and v.result_voice.seconds>15, v.status.text()
                first = v.result_voice
                attempt(v.hold, x[:16000])
                assert "短" in v.status.text() and v.result_voice is first and v.save.isEnabled()
                attempt(v.try_voice, x)
                assert "通过" in v.status.text() and "未通过" not in v.status.text(),v.status.text()
                assert v.result_voice is first and v.save.isEnabled()
                attempt(v.try_voice, benchmark.sample("en"))
                assert not v.status.text().startswith(("试说通过","复核通过")),v.status.text()
                assert v.result_voice is first and v.total==2
                attempt(v.hold, x*.04)
                assert v.total==3 and v.result_voice is not first
                v.undo.click()
                assert v.result_voice is first and v.total==2
                attempt(v.hold, x*.05)
                assert v.total==3 and "3 / 6" in v.count.text()
                assert path.read_bytes()==saved
                assert not c.jobs and not c.memory.history and not c.recordings.entries
                if "--render" in sys.argv:
                    assert v.grab().save(str(Path(__file__).resolve().parents[1]/"work"/"voice-three.png"))
                v.save.click()
            cycle(supplement)
            assert len(VoiceStore(path).load().takes)==3 and not c.recordings.entries
            assert not (data/"recordings").exists()
            print("Long take, append, failed attempt retention, rehearsal, undo, save and reload OK")
            saved = path.read_bytes()
            def try_replace(v):
                assert v.total == 3
                v.replace_btn.click()
                v.hold.pressed.emit()
                mic.feed(benchmark.sample("zh"))
                v.hold.released.emit()
                wait(lambda:not action.busy,"new profile")
                assert v.total == 1 and v.save.isEnabled()
                QTimer.singleShot(30,lambda:QApplication.activeModalWidget().reject())
                v.save.click()
                assert v.isVisible()
                v.reject()
            cycle(try_replace)
            assert path.read_bytes()==saved
            print("Rebuild cancellation preserves all existing encrypted samples")
            def delete(v):
                QTimer.singleShot(40, lambda: QApplication.activeModalWidget().accept())
                v.remove.click()
            cycle(delete)
            assert not path.exists() and mode() == "near"
            assert not c.memory.history and not c.jobs and mic.starts == mic.stops
            assert not any(p.name.startswith((".ty-", "speaker")) for p in data.iterdir())
            print("Delete removes reference, hotkeys cannot start enrollment, captures balanced", mic.starts)
        finally:
            c.shutdown()
            w.hide()
            w.island.hide()
            w.deleteLater()
            qt.processEvents()


if __name__ == "__main__":
    main()
