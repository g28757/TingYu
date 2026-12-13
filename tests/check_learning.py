"""Qt, native UI Automation and DPAPI in one test. No interaction with the user's desktop."""
import os
import sys
import time
import tempfile
import traceback
from pathlib import Path
from unittest.mock import patch, Mock
from contextlib import ExitStack

from check_reader import ROOT, on_private_desktop, Editor, build, build_reader
os.environ["QT_QPA_PLATFORM"] = "offscreen"


def exercise(reader):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QTextCursor
    import app
    import benchmark
    import numpy as np
    import desktop
    import ui
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    errors, keys = [], set()
    with tempfile.TemporaryDirectory() as folder, ExitStack() as mocks:
        mocks.enter_context(patch.object(app, 'DATA', Path(folder)))
        mocks.enter_context(patch.object(sys, 'excepthook', lambda _, exc, tb: errors.append(exc)))
        mocks.enter_context(patch.multiple(desktop, _key_state=lambda key: 0x8000 if key in keys else 0,
                        _register=lambda *_: True, _unregister=lambda *_: True,
                        Microphone=Mock, _send=lambda n, *_: n, list_devices=lambda: [(-1, "test")]))
        mocks.enter_context(patch.object(ui.QSystemTrayIcon, "show", lambda _: None))
        w = ui.Window()
        c = app.Controller(w)
        c.watch.stop()
        c.on_status("ready", True, ("dual", "qwen"))
        c.observer.reader = Path(reader)
        c.backend.vad = Mock(probability=lambda frame: float(np.any(frame)))
        c.personalize('configure', (dict(context=False, audio="off"),))
        audio = benchmark.sample('zh')
        target = None
        events = []
        c.observer.learned.connect(lambda value: events.extend(value))
        mocks.enter_context(patch.object(desktop, "focus_target", lambda: target))

        def until(check, duration=7):
            end = time.monotonic() + duration
            while time.monotonic() < end:
                qt.processEvents()
                if errors:
                    raise errors[0]
                if check():
                    return
                time.sleep(.008)
            raise TimeoutError((w.personal.observed.text(), len(c.observer.observations), len(events)))

        def insert(where, text, **kwargs):
            assert not kwargs.get("restore") and where == target
            editor.cmd("ADD " + __import__('check_reader').encoded(text))

        mocks.enter_context(patch.object(desktop, "insert_text", insert))
        try:
            for index, (kind, wrong, right) in enumerate((
                    ("edit", "枣", "早"), ("rich", "午", "伍"))):
                editor = Editor(kind)
                try:
                    original = "开放时间" + wrong + "上九点至下午五点。"
                    corrected = "开放时间" + right + "上九点至下午五点。"
                    c.backend.process = lambda *_: {"text": original}
                    if kind == "rich":
                        editor.edit(0, 0, "无关的文字")
                    identity = editor.cmd("FOCUS")
                    target = desktop.Target(*map(int, identity.split()))
                    app_name = desktop.application_name(target)
                    assert app_name == "rangefixture.exe", app_name
                    if kind == "edit":
                        assert desktop.empty_classic_edit(target)
                    keys.update((0x11, 0x5b))
                    until(lambda: c.session is not None)
                    c.session.feed(audio)
                    keys.clear()
                    until(lambda: not c.jobs and w.editor.toPlainText() == original)
                    until(lambda: any(r.ready for r in c.observer.observations.values()))
                    assert not any(e.old == wrong for e in events)
                    editor.edit(4 + (5 if kind == "rich" else 0), 1, right)
                    until(lambda: len(events) > index)
                    event = events[-1]
                    assert (event.old, event.new) == (wrong, right) and event.sound and event.app == app_name, event
                    reloaded = app.Memory(c.memory.path)
                    assert len(reloaded.learning.entries) == index + 1
                    assert reloaded.plan(app_name).process(original).text == corrected
                    assert reloaded.plan("unrelated.exe").process(original).text == original
                    assert w.personal.list.count() == index+1
                    editor.cmd("NEXT")
                    until(lambda: not c.observer.observations)
                    print(kind, "observed, acoustic sample saved, persisted, scoped, focus loss ended observation.")
                finally:
                    editor.close()
            target = None
            # Select the second of two equal words after a surrogate pair.
            original = "🧪听雨的声音，打开听雨输入法。"
            w.set_text(original)
            cursor = w.editor.textCursor()
            cursor.setPosition(len(original[:original.rindex("听雨")].encode('utf-16-le')) // 2)
            cursor.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor, 2)
            w.editor.setTextCursor(cursor)

            def confirm():
                dialog = qt.activeModalWidget()
                assert isinstance(dialog, ui.RuleSheet)
                dialog.target.setText("听屿")
                dialog.accept()
            QTimer.singleShot(60, confirm)
            w._correct()
            assert w.editor.toPlainText() == "🧪听雨的声音，打开听屿输入法。"
            assert c.memory.plan().process(original).text == w.editor.toPlainText()
            assert len(c.memory.learning.entries) == 3
            w.personal.switches["observe"].click()
            assert not c.memory.learning.cfg["observe"]
            w.personal.switches["accent"].click()
            assert not c.memory.learning.cfg["accent"] and not c.recent
            c.personalize("clear", ("samples",))
            assert all(not row.samples for row in c.memory.learning.entries)
            w.personal.list.setCurrentRow(0)
            w.personal.forget_one()
            assert len(c.memory.learning.entries) == 2
            c.personalize("clear", ("entries",))
            assert not c.memory.learning.entries and len(c.memory.history) == 2
            assert not errors, errors
            print("Manual selection and privacy controls passed.")
        finally:
            c.shutdown()
            qt.processEvents()


if __name__ == "__main__":
    if "--fixture" not in sys.argv:
        build()
        on_private_desktop(Path(__file__).resolve(), [str(build_reader(test=True))])
    else:
        with open(sys.argv[2], "w", encoding="utf8") as output:
            sys.stdout = sys.stderr = output
            try:
                exercise(sys.argv[3])
            except Exception:
                traceback.print_exc()
                sys.exit(1)
