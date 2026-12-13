"""Exercise the actual input worker and UI against a delayed, simulated Bluetooth driver."""
from contextlib import ExitStack
from pathlib import Path
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import app
import desktop
from endpoints import Inputs

INPUT = "wasapi:stub"
ROUTE = Inputs({INPUT: "DJI Mic Mini 2 Hands-Free"}, INPUT)
CTRL, WIN = 0x11, 0x5b


def check():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    errors, failures, streams, writes, notices, payloads, ticks = [], [], [], [], [], [], []
    keys = set()
    thread = threading.get_ident()
    clock = time.monotonic
    class AudioError(Exception):
        pass
    class Driver:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.created = threading.get_ident()
            self.started = threading.Event()
            self.closed = threading.Event()
            self.can_open = threading.Event()
            self.can_close = threading.Event()
            streams.append(self)
            if not self.can_open.wait(5):
                failures.append("simulated driver starved UI during open")
                raise AudioError()

        def start(self):
            assert self.created == threading.get_ident() != thread
            self.started.set()

        def packet(self, value):
            source = np.full((320,1), value, 'f')
            self.options["callback"](source, 320, None, None)
            source.fill(0)

        def close(self, **kwargs):
            if self.created != threading.get_ident() or self.closed.is_set():
                failures.append("concurrent/duplicate close")
            if not self.can_close.wait(5):
                failures.append("simulated close blocked UI")
            self.options["finished_callback"]()
            self.closed.set()

    mock = SimpleNamespace(InputStream=Driver, _libname="dummy", _initialized=1,
              PortAudioError=AudioError, CallbackAbort=ValueError, WasapiSettings=lambda **_:None)
    def wait(ok, reason, seconds=4):
        stop = clock()+seconds
        while True:
            qt.processEvents()
            if errors:
                raise errors[0]
            assert not failures, failures
            if ok():
                break
            if clock()>stop:
                raise AssertionError((reason, len(streams), writes, notices))
            time.sleep(.002)

    def press():
        keys.update((CTRL,WIN))
        wait(lambda: c.session is not None, "hold did not start")
        assert w.recording and not w.listening and not w.island.started
        assert w.island.wave.opening and "启动" in w.island.state.text()
        assert not w.island.clock.isActive() and "可以说话" not in w.island.preview.text()
        return c.session

    def release():
        keys.clear()
        wait(lambda: c.session is None, "key up blocked", .45)
        assert not w.recording

    def process(kind, payload):
        if kind == "final":
            skip = 2 + (int.from_bytes(payload[:2],"little") & 4095)
            payloads.append(np.frombuffer(payload[skip:], "<i2"))
        return {"text":"开始测试。" if kind=="final" else "开始"}

    with tempfile.TemporaryDirectory() as home, ExitStack() as m:
        m.enter_context(patch.dict(sys.modules, {"sounddevice":mock}))
        m.enter_context(patch.object(sys,"excepthook",lambda _,err,tb:errors.append(err)))
        m.enter_context(patch.object(app,"DATA",Path(home)))
        m.enter_context(patch.object(QSystemTrayIcon,"show",lambda *_:None))
        m.enter_context(patch.multiple(desktop.endpoints,scan=lambda:ROUTE,portaudio_keys=lambda *_:{INPUT:7}))
        m.enter_context(patch.multiple(desktop, _audio_devices=lambda:("Windows WASAPI",7,{7:ROUTE.names[INPUT]}),
              _register=lambda *_: True, _unregister=lambda *_: True, _send=lambda *a:0,
              _key_state=lambda k:0x8000 if k in keys else 0, focus_target=lambda:desktop.Target(1,2,3),
              insert_text=lambda where,text,**kw:writes.append(text), application_name=lambda _: "sample.exe"))
        w = app.ui.Window()
        m.enter_context(patch.object(w,"notify",lambda msg,*a:notices.append(msg)))
        c = app.Controller(w)
        c.watch.stop()
        c.backend.process = process
        c.backend.vad = SimpleNamespace(reset=lambda:None, probability=lambda _:1.)
        c.personalize("configure", ({"voice":"off", "audio":"off", "accent":False, "observe":False},))
        c.on_status("ready",True,("dual",))
        pulse = QTimer()
        pulse.timeout.connect(lambda:ticks.append(clock()))
        pulse.start(20)
        try:
            c.set_devices(ROUTE)
            assert not streams, "discovery opened a microphone"
            # Quick tap while the constructor is still blocked must never call start.
            one = press()
            wait(lambda:len(streams)==1,"first open")
            release()
            assert not one.received and not c.jobs and "就绪" in notices[-1]
            streams[0].can_open.set()
            streams[0].can_close.set()
            wait(streams[0].closed.is_set, "cancelled open")
            assert not streams[0].started.is_set() and not payloads and not c.memory.history

            # Emulate 300 ms to return from start and another 610 ms before real packets.
            started = clock()
            active = press()
            wait(lambda:len(streams)==2,"second open")
            source = streams[1]
            wait(lambda:clock()-started >= .30, "open timer")
            source.can_open.set()
            wait(source.started.is_set,"driver start")
            wait(lambda:clock()-started >= .91, "Bluetooth warm-up")
            assert not w.listening and not w.island.started and w.island.wave.opening
            assert len(ticks)>12 and c.open_timeout.isActive()
            source.packet(.125)
            wait(lambda:w.listening, "not ready")
            assert w.island.started >= started+.90 and "可以说话" in w.island.preview.text()
            assert not c.open_timeout.isActive() and w.island.wave.listening
            assert active.device_name == ROUTE.names[INPUT]
            for _ in range(25):
                source.packet(.25)
            print("Simulated onset in ms", round((w.island.started-started)*1000), "heartbeat",len(ticks))
            release()
            wait(lambda: not c.jobs, "finish")
            assert len(payloads)==len(writes)==1 and not source.closed.is_set()
            assert np.all(payloads[0][:320]==4096) and np.all(payloads[0][320:8320]==8192)
            try:
                source.packet(.8)
                raise AssertionError("late packet accepted")
            except mock.CallbackAbort:
                pass
            print("First 320 samples retained, input cut immediately on release")

            # A full press/release while the OS is closing must not reopen after release.
            press()
            release()
            fresh = press()
            assert len(streams)==2
            source.can_close.set()
            wait(lambda:len(streams)==3, "next audio device")
            assert source.closed.is_set() and not fresh.received and not w.listening
            c.input_started(c.serial - 1)
            assert not w.listening
            third = streams[2]
            third.can_open.set()
            third.can_close.set()
            wait(third.started.is_set,"third driver start")
            c.input_timeout()
            wait(third.closed.is_set,"timeout cleanup")
            assert not c.session and not c.jobs and "未收到" in notices[-1]
            keys.clear()
            wait(lambda:not c.hotkey._poll.isActive(),"key released")
            assert len(payloads)==len(writes)==len(c.memory.history)==1
            wait(lambda:len(c.recordings.entries)==1,"one completed recording")
            saved = c.recordings.entries[0]
            assert saved.samples == 8320
            assert c.recordings.archive.read(saved.uid)==(payloads[0][:8320].tobytes(),)*2
            assert len(streams)==3 and all(s.closed.is_set() for s in streams)
            assert not errors and not failures and not w.island.isVisible()
            print("Early release, queued cancel, timeout, stale callbacks and history isolation OK")
        finally:
            for stream in streams:
                stream.can_open.set()
                stream.can_close.set()
            pulse.stop()
            c.shutdown()
            w.hide()
            w.island.hide()
            qt.processEvents()


if __name__ == "__main__":
    check()
