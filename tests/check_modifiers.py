"""Offscreen Ctrl+Win coalescing test. No real keyboard, microphone or service calls."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication
import numpy as np
import app


CTRL, WIN = 0x11, 0x5B


class MenuMask:
    """Capture SendInput in memory. Only the reserved VK_E8 menu mask is expected."""
    def __init__(self):
        self.events = []

    def __call__(self, count, events, size):
        for i in range(count):
            key = events[i].data.keyboard
            self.events.append((events[i].type, key.vk, key.scan, key.flags))
        return count

    def check(self):
        pair = [(1, 0xE8, 0, 0), (1, 0xE8, 0, 2)]
        assert self.events and self.events == pair * (len(self.events) // 2), self.events


def main():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    keys = set()
    writes, errors = [], []
    target = app.desktop.Target(1, 2, 3)
    mask, activate = MenuMask(), Mock()
    entered, allow = ([threading.Event() for _ in range(4)] for _ in range(2))
    parts = ["第一段。", "第二段。", "第三段。", "The end."]
    drafts = ["第一段预览", "第二段预览", "第三段预览"]
    pending = iter(range(4))

    def insert(destination, text, **kw):
        writes.append((destination, text, c.session, keys.copy(),
                       kw.get("dictating", False), kw.get("restore", False)))

    def wait_for(condition):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            qt.processEvents()
            if errors:
                raise errors[0]
            if condition():
                return
            time.sleep(.003)
        raise TimeoutError((keys, writes, w.pending, w.editor.toPlainText()))

    def mock_recognizer(hold):
        def process(kind, data):
            if kind == "preview":
                return {"text": drafts[hold]}
            index = next(pending)
            entered[index].set()
            if not allow[index].wait(10):
                errors.append(AssertionError(f"decode {index} timed out"))
                raise TimeoutError
            return {"text": parts[index]}
        return process

    def commit(index, session):
        wait_for(entered[index].is_set)
        assert len(writes) == index
        allow[index].set()
        wait_for(lambda: len(writes) == index + 1)
        expected = {CTRL, WIN} if session is not None else {CTRL}
        assert writes[index] == (target, parts[index], session, expected, True, False), writes

    with tempfile.TemporaryDirectory() as folder, patch.object(app, "DATA", Path(folder)), \
         patch.object(sys, "excepthook", lambda _, error, tb: errors.append(error)), \
         patch.multiple(app.desktop, _register=lambda *_: True, _unregister=lambda *_: True,
                        _key_state=lambda key: 0x8000 if key in keys else 0,
                        _send=mask, _activate=activate, Microphone=Mock, focus_target=lambda: target,
                        list_devices=lambda: [(-1, "test")], insert_text=insert):
        w = app.ui.Window()
        w.tray.hide()
        w.reveal = Mock()
        c = app.Controller(w)
        try:
            c.watch.stop()
            c.on_status("ready", True, ("dual", "qwen"))
            c.backend.vad = Mock(probability=lambda frame: float(np.any(frame)))
            for i, release in enumerate((WIN, CTRL, WIN)):
                c.backend.process = mock_recognizer(i)
                keys.update((CTRL, WIN))
                wait_for(lambda: c.session is not None)
                active = c.session
                assert w.recording and w.pending == int(i > 0)
                active.feed(np.ones(16 * 512, "f"))
                wait_for(lambda: w.editor.toPlainText() == drafts[i])
                if i:
                    # The prior hold finishes while the next preview is on screen.
                    commit(i - 1, active)
                    wait_for(lambda: w.pending == 0)
                    assert c.session is active and w.recording
                    assert w.editor.toPlainText() == drafts[i]
                    assert c.memory.history == parts[:i][::-1]
                if i == 2:
                    # A long pause flushes a fragment before release. Keep speaking.
                    active.feed(np.zeros(30 * 512, "f"))
                    commit(2, active)
                    assert c.session is active and w.recording
                    active.feed(np.ones(16 * 512, "f"))
                keys.remove(release)
                wait_for(lambda: c.session is None)
                assert w.pending == 1 and not w.recording
                assert w.start.isEnabled() and w.tray_toggle.isEnabled()

            commit(3, None)
            wait_for(lambda: not c.jobs and w.pending == 0)
            assert keys == {CTRL}
            keys.clear()
            assert [write[1] for write in writes] == parts
            assert c.memory.history == [parts[2] + parts[3], parts[1], parts[0]]
            assert app.Memory(c.memory.path).history == c.memory.history
            wait_for(lambda:len(c.recordings.entries)==3)
            assert [e.uid for e in c.recordings.entries]==c.memory.history_ids
            assert [e.samples for e in c.recordings.entries]==[62*512,16*512,16*512]
            assert c.mic.start.call_count == c.mic.stop.call_count == 3
            w.reveal.assert_not_called()
            activate.assert_not_called()
            mask.check()
            print("success: 3 Ctrl+Win holds, 4 immediate insertions, 3 history entries")
        finally:
            keys.clear()
            for event in allow:
                event.set()
            c.shutdown()


if __name__ == "__main__":
    main()
