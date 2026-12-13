"""Standalone Qt regression check for the floating dictation panel."""
import os
from pathlib import Path
import sys
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ui import Island, KeySheet


def main():
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    errors, stops = [], []
    sys.excepthook = lambda _, exc, tb: errors.append(exc)
    panel = Island()
    panel.stop.connect(lambda: stops.append(True))

    def show(recording, pending, text=""):
        panel.wave.level = .6 if recording else 0.
        panel.present(recording, pending, text)
        QTest.qWait(400)
        if errors:
            raise errors[0]
        assert panel.isVisible() == bool(recording or pending)
        assert (panel.end.isVisible() and panel.end.isEnabled()) == recording
        # The offscreen plugin doesn't implement native window activation.
        assert panel.windowFlags() & Qt.WindowDoesNotAcceptFocus
        assert panel.testAttribute(Qt.WA_ShowWithoutActivating)
        assert panel.focusPolicy() == panel.end.focusPolicy() == Qt.NoFocus
        if pending:
            assert panel.queue_status.isVisible()
            assert str(pending) in panel.queue_status.text()

    show(False, 0)
    panel.present(True, 0, "", ready=False)
    QTest.qWait(50)
    assert "启动" in panel.state.text() and panel.wave.opening
    assert not panel.clock.isActive() and not panel.started and not panel.wave.listening
    panel.present(True, 0, "", ready=True)
    QTest.qWait(50)
    assert "可以说话" in panel.preview.text() and panel.wave.listening and not panel.wave.opening
    assert panel.clock.isActive() and panel.started
    for dark in [True, False]:
        panel._set_dark(dark)
        assert panel.transparency == 52
        for transparency in (52,0,70,85,52):
            panel.set_transparency(transparency)
            image = panel.grab().toImage()
            scale = image.devicePixelRatio()
            surface = image.pixelColor(int(310 * scale), int(30 * scale)).alpha()
            assert abs(surface - (100 - transparency) * 2.55) <= 7, surface
            assert image.pixelColor(0,0).alpha()==0
            assert panel.windowOpacity() == 1.
    show(True, 0, "第一段")
    assert "第一段" in panel.preview.text()
    for brightness, dark in ((235,False),(138,False),(23,True),(146,True),(238,False)):
        with patch('desktop.page_brightness',return_value=brightness) as read:
            panel._sample()
            QTest.qWait(140)
            assert read.called and panel.dark == dark
            assert panel.end.dark == panel.wave.dark == dark
    assert not errors, errors
    panel.end.click()
    assert stops == [True]
    show(False, 1)
    show(True, 2, "下一段")
    assert "下一段" in panel.preview.text()
    show(True, 2, "中英文 mixed dictation " * 200)
    assert panel.width() <= panel.screen().availableGeometry().width()
    preview = panel.preview
    assert preview.isVisible() and preview.text()
    assert preview.fontMetrics().horizontalAdvance(preview.text()) <= preview.contentsRect().width() + 1
    show(False, 0)
    assert stops == [True]
    assert not panel.theme_timer.isActive() and not panel.clock.isActive()
    assert not panel.wave.timer.isActive()
    picker = KeySheet(panel, 'Ctrl+Win')
    assert picker.shortcut() == 'Ctrl+Win'
    picker.key.setCurrentText('Space')
    picker.modifiers[1].setChecked(True)
    assert picker.shortcut() == 'Ctrl+Alt+Space'
    picker.key.setCurrentText('Win')
    assert picker.shortcut() == 'Ctrl+Win'
    print("Island offscreen checks passed")


if __name__ == "__main__":
    main()
