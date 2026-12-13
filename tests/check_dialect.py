"""Disposable Qt end-to-end dialect check. No physical microphone, hotkey, or user profile."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from PySide6.QtCore import QTimer, QEvent
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import app
import ui
import benchmark
import desktop
import ipc
import dialect
import dialect_ui
import practice
from stream import Detector


def check():
    for module in (app,ui,desktop,dialect,dialect_ui,practice):
        assert Path(module.__file__).parent == ROOT
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    keys, errors, writes = set(), [], []
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as mocks:
        mocks.enter_context(patch.object(app, "DATA", Path(tmp)))
        mocks.enter_context(patch.object(sys,"excepthook",lambda _, ex, tb: errors.append(ex)))
        mocks.enter_context(patch.object(QSystemTrayIcon, "show", lambda _: None))
        mocks.enter_context(patch.multiple(desktop, _register=lambda *_: True, _unregister=lambda *_: True,
            _key_state=lambda k: 0x8000 if k in keys else 0, _send=lambda n, *_: n, Microphone=Mock,
            focus_target=lambda: None, insert_text=lambda *a,**kw: writes.append(a)))
        w = ui.Window()
        w.show()
        c = app.Controller(w)
        c.watch.stop()
        c.on_status("ready", True, ("dual","qwen"))
        c.backend.vad = Detector()
        c.backend.adaptive = True
        live = "--live" in sys.argv
        if live:
            assert ipc.request("status")["loaded"]
        else:
            c.backend.process = lambda kind, data: {"text":"今儿个斯巴热。"}
        audio = np.pad(benchmark.sample("zh")[:36000],(0,6000))
        c.memory.add_history("先前的听写记录")
        w.set_text("编辑中的草稿")
        w.region_link.click()
        panel = w.personal.dialect
        assert w.pages.currentIndex() == 2 and w.personal.stack.currentIndex() == 3
        assert panel.select.currentText() == "蚌埠话" and panel.written.isChecked()

        def run_dialog(open_dialog, action):
            raised = []
            def exercise():
                dialog = qt.activeModalWidget()
                try:
                    assert dialog is not None
                    action(dialog)
                    assert not dialog.isVisible(), "test forgot to close dialog"
                except BaseException as exc:
                    raised.append(exc)
                    if dialog:
                        dialog.reject()
            QTimer.singleShot(50,exercise)
            open_dialog()
            if raised:
                raise raised[0]
            if errors:
                raise errors[0]

        def wait_until(check, seconds=15):
            until = time.monotonic()+seconds
            while time.monotonic() < until:
                qt.processEvents()
                if errors:
                    raise errors[0]
                if check():
                    return
                time.sleep(.008)
            raise TimeoutError("timed out waiting for exercise")

        try:
            def phrase(dialog):
                assert isinstance(dialog,dialect_ui.PracticeSheet)
                dialog.hold._begin()
                assert c.practice.source == "button"
                assert c.session is None and not c.jobs
                assert dialog.busy and not dialog.save.isEnabled()
                cb = c.mic.start.call_args.args[1]
                cb(audio.copy())
                dialog.hold._finish()
                wait_until(lambda: not dialog.busy)
                assert dialog.trace, dialog.info.text()
                heard = dialog.heard.text()
                assert heard, dialog.trace
                if not live:
                    assert heard == "今儿个斯巴热", heard
                else:
                    assert "开放" in heard, heard
                desired = "今天非常热" if not live else "营业时间"
                dialog.wanted.setText(desired)
                assert dialog.save.isEnabled() and dialog.entry().sound, dialog.info.text()
                print("raw practice transcript:",heard,"desired:", desired)
                dialog.save.click()
            run_dialog(panel.teach.click,phrase)
            reloaded = app.Memory(c.memory.path)
            assert reloaded.history == ["先前的听写记录"]
            assert len(reloaded.learning.entries) == 1
            first = reloaded.learning.entries[0]
            assert first.samples and first.dialect == reloaded.learning.dialect
            assert reloaded.plan().process(first.old).text == first.new
            assert not writes and w.editor.toPlainText() == "编辑中的草稿"
            assert not c.practice.traces and not c.practice.dialog and not c.practice.session
            assert [i.text() for i in panel.figures[:3]] == ["1","1","1"]
            print("Capture, explicit confirmation, acoustic memory and history isolation OK.")

            def cancel(dialog):
                assert dialog.isActiveWindow()
                keys.update((0x11,0x5b))
                wait_until(lambda: c.practice.source is not None, 1)
                assert c.practice.source == "hotkey" and c.practice.timeout.isActive()
                assert not c.jobs and c.session is None
                qt.sendEvent(dialog,QEvent(QEvent.WindowDeactivate))
                keys.clear()
                wait_until(lambda: not c.hotkey.held(), 1)
                assert c.practice.session is None and not dialog.busy
                assert not c.practice.timeout.isActive()
                dialog.reject()
            run_dialog(panel.teach.click,cancel)
            assert not c.jobs and not writes and c.mic.stop.call_count == 2
            assert c.memory.learning == reloaded.learning
            print("Ctrl+Win scoped to practice, capture aborted on deactivation.")

            def manual(dialog):
                dialog.heard.setText("不照气")
                dialog.wanted.setText("不行")
                dialog.accept()
            run_dialog(panel.teach.click,manual)
            assert c.memory.plan().process("这事不照气。").text == "这事不行。"
            assert c.memory.history == reloaded.history and not writes
            panel.written.click()
            assert not c.memory.learning.region.written
            assert c.memory.plan().process("俺们出发").text == "俺们出发"
            panel.written.click()
            assert c.memory.plan().process("俺们出发").text == "我们出发"
            def rename(dialog):
                dialog.name.setText("我家方言")
                dialog.accept()
            run_dialog(panel.edit.click,rename)
            assert panel.select.currentText() == "我家方言"
            assert c.memory.plan().process("这事不照气。").text == "这事不行。"
            panel.select.activated.emit(panel.select.findData(""))
            assert not panel.teach.isEnabled() and not c.memory.learning.region
            assert c.memory.plan().process("这事不照气。").text == "这事不照气。"
            panel.select.activated.emit(panel.select.findData(first.dialect))
            assert panel.teach.isEnabled() and c.memory.learning.region.name == "我家方言"
            panel.history.click()
            assert w.personal.stack.currentIndex() == 0 and w.personal.list.count() == 2

            w._go(0)
            trace = c.memory.plan().process("俺们啥时候去蚌埠？")
            c.cache_traces(trace.text,[trace])
            w.set_text(trace.text)
            cursor = w.editor.textCursor()
            cursor.setPosition(2)
            cursor.movePosition(QTextCursor.NextCharacter,QTextCursor.KeepAnchor,4)
            w.editor.setTextCursor(cursor)
            def revise(dialog):
                assert dialog.mode.currentData() == "dialect"
                dialog.target.setText("何时")
                dialog.accept()
            run_dialog(w._correct,revise)
            assert w.editor.toPlainText() == "我们何时去蚌埠？"
            assert c.memory.plan().process("俺们啥时候去蚌埠？").text == w.editor.toPlainText()
            assert c.recent[-1][2].text == w.editor.toPlainText()
            old_expiry = c.recent[-1][0]
            second = w.editor.textCursor()
            second.setPosition(0)
            second.movePosition(QTextCursor.NextCharacter,QTextCursor.KeepAnchor,2)
            w.editor.setTextCursor(second)
            def also_revise(dialog):
                dialog.target.setText("咱们")
                dialog.accept()
            run_dialog(w._correct,also_revise)
            assert c.recent[-1][0] == old_expiry
            assert c.memory.plan().process("俺们啥时候去蚌埠？").text == "咱们何时去蚌埠？"
            assert not errors and not writes
            print("Manual input, toggles, rename, disable, restore, corrected a suggested written form OK.")
        finally:
            c.shutdown()
            qt.processEvents()


if __name__ == "__main__":
    check()
