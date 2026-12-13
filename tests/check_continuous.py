"""Three overlapping holds against the installed service using only bundled WAVs.

Run this file directly in a separate process. No system hotkey, microphone,
real input target, user profile or desktop window is used.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import numpy as np
from PySide6.QtWidgets import QApplication
import app
import benchmark
import ipc
from recordings import _pcm
from check_modifiers import CTRL, WIN, MenuMask


class MockMic:
    def __init__(self):
        self.actions = []
        self.feed = None

    def prepare(self, inputs):
        assert self.feed is None
        return {}

    def start(self, device, on_audio, on_error):
        assert self.feed is None
        self.actions.append("start")
        self.feed = on_audio

    def stop(self):
        if self.feed is not None:
            self.actions.append("stop")
            self.feed = None


def main():
    assert ipc.service_pid(), "The installed TingYuASR service must be running"
    print("server", ipc.request("status"), flush=True)
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    keys = set()
    target = app.desktop.Target(101, 202, 303)
    writes, faults, notices = [], [], []
    blocked = [threading.Event(), threading.Event()]
    resume = [threading.Event(), threading.Event()]
    returned = [threading.Event(), threading.Event()]
    during = []
    replies = [[], [], []]
    visible = [[], [], []]
    sessions = []
    mic = MockMic()

    def insert(destination, text, **kw):
        during.append((c.session, frozenset(keys), kw.get("dictating", False)))
        writes.append((destination, text, kw.get("restore", False)))

    def drive(condition, timeout, reason):
        end = time.monotonic() + timeout
        while True:
            qt.processEvents()
            if faults:
                raise faults[0]
            if condition():
                return
            if time.monotonic() >= end:
                raise AssertionError((reason, mic.actions, writes, notices))
            time.sleep(.004)

    def pump(seconds):
        until = time.monotonic() + seconds
        drive(lambda: time.monotonic() >= until, seconds + 2, "Qt event loop stalled")

    with tempfile.TemporaryDirectory() as root, ExitStack() as mocks:
        mocks.enter_context(patch.object(app, "DATA", Path(root)))
        mocks.enter_context(patch.object(sys, "excepthook", lambda _, exc, tb: faults.append(exc)))
        mocks.enter_context(patch.multiple(
            app.desktop, Microphone=lambda: mic, list_devices=lambda: [(-1, "test")],
            _register=lambda *_: True, _unregister=lambda *_: True,
            _key_state=lambda vk: 0x8000 if vk in keys else 0,
            focus_target=lambda: target, insert_text=insert,
        ))
        mask = mocks.enter_context(patch.object(app.desktop, "_send", new=MenuMask()))
        activate = mocks.enter_context(patch.object(app.desktop, "_activate", return_value=False))
        w = app.ui.Window()
        w.tray.hide()
        reveal = mocks.enter_context(patch.object(w, "reveal"))
        mocks.enter_context(patch.object(w, "notify", lambda msg, *a, **kw: notices.append(msg)))
        c = app.Controller(w)
        c.watch.stop()

        def on_display():
            text = w.editor.toPlainText().strip()
            if text and c.session in sessions:
                visible[sessions.index(c.session)].append(text)

        w.editor.textChanged.connect(on_display)

        def press(index):
            keys.update((CTRL, WIN))
            drive(lambda: c.session is not None, 1.5, "next hold was blocked")
            current = c.session
            assert current not in sessions and w.recording and mic.feed
            sessions.append(current)
            real_call = current.call

            def observe(kind, data):
                gated = index < 2 and kind == "final" and not blocked[index].is_set()
                if gated:
                    blocked[index].set()
                    if not resume[index].wait(60):
                        faults.append(AssertionError("subsequent hold never unblocked previous decode"))
                        raise TimeoutError
                result = real_call(kind, data)
                replies[index].append((kind, result["text"].strip()))
                if gated:
                    returned[index].set()
                return result

            current.call = observe

        def feed(samples):
            for start in range(0, len(samples), 3200):
                mic.feed(samples[start:start + 3200])
                pump(.035)

        def release(key):
            keys.remove(key)
            drive(lambda: c.session is None, 1, "release waited for final decoding")
            assert mic.feed is None and not w.recording

        def overlap(index, audio):
            previous = index - 1
            press(index)
            drive(blocked[previous].is_set, 8, "prior final never reached the barrier")
            assert c.session is sessions[index] and w.pending == 1 and not returned[previous].is_set()
            feed(audio)
            drive(lambda: bool(visible[index]), 15, "new hold did not show its preview")
            resume[previous].set()
            drive(returned[previous].is_set, 60, "prior recognizer did not return")
            drive(lambda: len(writes) == index, 1.5, "insertion was deferred until key-up")
            pump(.1)
            assert during[previous] == (sessions[index], {CTRL, WIN}, True)
            assert c.session is sessions[index] and w.recording and w.pending == 0
            assert w.editor.toPlainText().strip() and c.memory.history[0] == writes[-1][1]

        zh, en = benchmark.sample("zh"), benchmark.sample("en")
        try:
            c.launch()
            drive(lambda: c.ready, 45, "client did not connect to service")
            assert c.backend.local is None and not c.memory.history
            press(0)
            feed(zh)
            release(WIN)
            assert w.pending >= 1
            overlap(1, en)
            release(CTRL)
            overlap(2, zh)
            feed(np.zeros(14400, np.float32))
            drive(lambda: len(writes) >= 3, 75, "VAD pause did not commit during third hold")
            assert during[2] == (sessions[2], {CTRL, WIN}, True)
            assert c.session is sessions[2] and w.recording and mic.feed
            feed(en)
            release(WIN)
            drive(lambda: len(writes) >= 4 and not w.pending, 90, "missing final English fragment")
            assert during[3] == (None, {CTRL}, True)
            keys.clear()
            pump(.2)
            print("writes", writes, "notices", notices, flush=True)
            assert len(writes) == 4 and c.session is None and w.pending == 0
            assert mic.actions == ["start", "stop"] * 3
            assert all(dest == target and not restore for dest, _, restore in writes)
            texts = [text for _, text, _ in writes]
            assert "早上" in texts[0] and "gold" not in texts[0].lower()
            assert "gold" in texts[1].lower() and "早上" not in texts[1]
            assert "早上" in texts[2] and "gold" not in texts[2].lower()
            assert "gold" in texts[3].lower() and "早上" not in texts[3]
            assert c.memory.history == [(texts[2] + texts[3]).strip(), texts[1], texts[0]]
            assert app.Memory(c.memory.path).history == c.memory.history
            drive(lambda:len(c.recordings.entries)==3,10,"missing paired recordings")
            assert [row.uid for row in c.recordings.entries]==c.memory.history_ids
            for row, signal in zip(c.recordings.entries,(np.r_[zh,np.zeros(14400,"f"),en],en,zh)):
                raw, processed = c.recordings.archive.read(row.uid)
                assert raw==_pcm(signal) and len(processed)==len(raw) and any(processed)
            assert all(any(kind == "final" and text for kind, text in row) for row in replies)
            second_previews = {text for kind, text in replies[1] if kind == "preview" and text}
            assert second_previews.intersection(visible[1]), "English preview was not displayed"
            assert set(visible[1]) <= {text for _, text in replies[1]}, ("stale preview", visible[1])
            reveal.assert_not_called()
            activate.assert_not_called()
            mask.check()
            assert c.backend.local is None
            print("success: 3 Ctrl+Win holds, 4 ordered writes, 3 history items and 3 aligned recording pairs", flush=True)
        finally:
            keys.clear()
            for event in resume:
                event.set()
            c.shutdown()


if __name__ == "__main__":
    main()
