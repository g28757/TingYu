"""Offscreen WinUI-style slider. No microphone, global key, user profile or desktop capture."""
import os
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase,QFont
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import app
import desktop
import ui


def run():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    for family in ("msyh.ttc","msyhbd.ttc","SegoeIcons.ttf","segoeui.ttf","SegUIVar.ttf","seguisb.ttf"):
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + family)
    qt.setFont(QFont("Microsoft YaHei UI",10))
    faults, changes = [], []
    with tempfile.TemporaryDirectory() as profile, ExitStack() as mocks:
        mocks.enter_context(patch.object(app, "DATA", Path(profile)))
        mocks.enter_context(patch.object(sys, "excepthook", lambda _,err,tb:faults.append(err)))
        mocks.enter_context(patch.object(QSystemTrayIcon, "show", lambda *_:None))
        mocks.enter_context(patch.object(desktop.Hotkey,"register",lambda *_: None))
        mic = mocks.enter_context(patch.object(desktop,"Microphone")).return_value
        w = ui.Window()
        c = app.Controller(w)
        c.watch.stop()
        c.on_status("本地引擎",True,("dual","qwen"))
        try:
            w.set_devices([(-1,"系统默认 · 耳机 (DJI Mic Mini 2 Hands-Free)")])
            w.settings_changed.connect(changes.append)
            w._go(3)
            w.show()
            qt.processEvents()
            p, slider = w.island, w.transparency
            assert not changes and not p.isVisible()
            assert slider.isVisible() and slider.value() == p.transparency == 52
            if "--render" in sys.argv:
                assert w.grab().save(str(Path(__file__).resolve().parents[1]/"work"/"glass-options.png"))
            slider.setSliderDown(True)
            for value in (31,61,75):
                slider.setSliderPosition(value)
                qt.processEvents()
                assert p.transparency == value and p.isVisible() and p.demo_timer.isActive()
                assert w.transparency_value.text() == f"{value}%"
                assert "预览" in p.state.text() and not p.end.isVisible()
                assert not p.clock.isActive() and not p.wave.listening
                assert not c.session and not c.jobs and not changes
                surface = p.grab().toImage()
                ratio = surface.devicePixelRatio()
                alpha = surface.pixelColor(round(310 * ratio),round(30 * ratio)).alpha()
                assert abs((100-value)*2.55 - alpha) <= 7
            slider.setSliderDown(False)
            qt.processEvents()
            assert len(changes)==1 and app.Memory(c.memory.path).settings["transparency"]==75
            w.set_capture_state(True,0,False)
            assert not p.demo_timer.isActive() and p.wave.opening and p.end.isVisible()
            slider.setValue(65)
            assert p.transparency==65 and p.wave.opening and not p.demo_timer.isActive()
            w.set_capture_state(True,0,True)
            assert p.wave.listening and "可以说话" in p.preview.text()
            w.set_capture_state(False,1)
            slider.setValue(60)
            assert p.transparency==60 and "转写" in p.state.text() and not p.demo_timer.isActive()
            w.set_capture_state(False,0)
            slider.setValue(52)
            assert p.isVisible() and p.demo_timer.isActive()
            p.demo_timer.timeout.emit()
            assert not p.isVisible() and not faults, faults
            mic.start.assert_not_called()
            assert app.Memory(c.memory.path).settings["transparency"]==52
            print("Default 52%, slider preview, one save per drag, persisted setting, no mic, live capture unaffected")
        finally:
            c.shutdown()
            w.island.hide()
            w.hide()
            qt.processEvents()


if __name__ == "__main__":
    run()
