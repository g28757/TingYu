"""Drive the real local ASR service through a filtered desktop client, no live microphone."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import numpy as np
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import app, benchmark, ipc, isolation, voiceprint
from recordings import _pcm
from check_voice import SimulatedMic
from stream import Detector


def run():
    status = ipc.request("status")
    assert "dual" in status["models"]
    print(status, flush=True)
    initial_qos = isolation._speed_hint()
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    mic = SimulatedMic()
    target = app.desktop.Target(113, 214, 315)
    writes, notices, faults, decoded, sent = [], [], [], [], []
    def await_done(until, seconds=45):
        limit = time.monotonic() + seconds
        while not until():
            qt.processEvents()
            if faults:
                raise faults.pop(0)
            if time.monotonic() > limit:
                raise AssertionError((writes, notices))
            time.sleep(.004)

    def insert(where, text, **kwargs):
        assert where == target
        writes.append(text)

    with tempfile.TemporaryDirectory() as profile, ExitStack() as patches:
        patches.enter_context(patch.object(sys, "excepthook", lambda _, err, tb: faults.append(err)))
        patches.enter_context(patch.object(app, "DATA", Path(profile)))
        patches.enter_context(patch.object(QSystemTrayIcon, "show", lambda *_:None))
        patches.enter_context(patch.multiple(app.desktop, Microphone=lambda:mic, _register=lambda *_: True,
            _unregister=lambda *_: True, _key_state=lambda *_:0, _send=lambda *_:0, focus_target=lambda:target,
            insert_text=insert, application_name=lambda _: "sample.exe", modifiers_down=lambda:False))
        w = app.ui.Window()
        patches.enter_context(patch.object(w, "notify", lambda message,*_:notices.append(message)))
        patches.enter_context(patch.object(w, "reveal"))
        c = app.Controller(w)
        c.watch.stop()
        c.input_watcher.close()
        if "--npu" in sys.argv:
            from vad_npu import Detector as NpuDetector
            c.backend.vad = NpuDetector(Path(profile) / "vad-cache")
            assert c.backend.vad.device.startswith("NPU")
            print("Speech detection", c.backend.vad.device, flush=True)
        else:
            c.backend.vad = Detector()
        c.backend.adaptive = bool(status.get('adaptive'))
        c.on_status("本地引擎",True,tuple(status["models"]))
        real = c.backend.process

        def process(kind, data):
            if kind == "final":
                skip = 2 + (int.from_bytes(data[:2], "little") & 4095)
                sent.append(data[skip:])
            answer = real(kind, data)
            decoded.append((kind, answer["text"]))
            return answer

        c.backend.process = process
        c.personalize("configure", ({"observe":False, "prosody":True},))
        x, other = benchmark.sample("zh"), benchmark.sample("en")
        # Remove the bundled example's leading 680 ms of room noise.
        # The first consonant now starts in the very first callback.
        prompt = x[34*320:] if "--instant" in sys.argv else x
        try:
            c.begin("button")
            assert c.session and mic.active_name.startswith("DJI")
            near = c.session
            assert w.recording and not w.listening
            mic.feed(np.r_[prompt, np.zeros(19200,"f")])
            await_done(lambda: len(writes)==1)
            assert c.session is near and near.voice_mode == "near" and near.frontend is None and w.listening
            assert "开放" in writes[0] and "时间" in writes[0], writes
            c.stop()
            await_done(lambda: not c.jobs)
            print("DJI before release",writes)
            enrolled = voiceprint.enroll(x)
            if "--multi" in sys.argv:
                # Integration fixture only. The independently sampled speech
                # comparison is tests/bench_speakers.py.
                enrolled = voiceprint.combine([enrolled, voiceprint.enroll(x*.08),
                                               voiceprint.enroll(np.tile(x,4))])
                print("Testing three enrolled samples",round(enrolled.seconds,2),"seconds voiced")
            c.voice.store.save(enrolled)
            c.voice.choose("mine")
            assert c.memory.learning.cfg["voice"] == "mine"
            # No embedding from the enrollment dialog retained for the actual test.
            c.voice.store = voiceprint.VoiceStore(c.voice.store.path)
            assert len(c.voice.store.load().takes)==(3 if "--multi" in sys.argv else 1)
            decoded.clear()
            c.begin("button")
            mic.feed(other)
            c.stop()
            await_done(lambda: not c.jobs)
            assert len(writes) == 1 and len(c.memory.history) == 1
            assert not decoded, decoded
            print("Unmatched speaker caused no preview, final decode, insertion or text history")
            c.begin("button")
            current = c.session
            mixture = x + other[:len(x)] * (.32 * x.std() / other.std())
            mic.feed(mixture)
            c.stop()
            c.begin("button")
            assert c.session is not current and w.pending == 1 and w.recording
            mic.feed(prompt)
            c.stop()
            await_done(lambda: not c.jobs, 90)
            print("Two personal holds, one with competing speech",writes[1:],notices)
            assert current.voice_mode=="mine" and len(writes)==3 and len(c.memory.history)==3, writes
            assert all("开放" in s and "tribal" not in s.lower() for s in writes[1:])
            assert mic.starts == mic.stops
            assert isolation._speed_hint() == initial_qos
            print("Scheduling restored after all holds", initial_qos)
            await_done(lambda: len(c.recordings.entries)==4)
            records = c.recordings.entries[::-1]
            assert [e.mode for e in records]==["near","mine","mine","mine"]
            assert len(sent) == 3
            for i, (entry, signal) in enumerate(zip(records, (np.r_[prompt, np.zeros(19200,"f")],
                                                             other, mixture, prompt))):
                raw, clean = c.recordings.archive.read(entry.uid)
                assert raw == _pcm(signal) and len(raw) == len(clean)
                if i == 1:
                    assert not entry.kept and not any(clean)
                else:
                    # Allow for frame padding on the last ASR request.
                    audio = sent[0 if i == 0 else i-1]
                    assert len(audio) >= 1024 and audio[:-1024] in clean
            print("4 aligned pairs, exact original and ASR audio, silent rejection, no concatenation between holds")
            assert not faults
        finally:
            c.shutdown()
            w.island.hide()
            w.hide()
            w.deleteLater()
            qt.processEvents()


if __name__ == "__main__":
    run()
