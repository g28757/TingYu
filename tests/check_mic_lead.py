"""Offscreen Ctrl+Win, device handoff and profile test. No real device or input."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 and not sys.argv[1].startswith("--") else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from PySide6.QtGui import QFontDatabase, QFont
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import app
import desktop
from endpoints import Inputs

BT, ARRAY = ("wasapi:{0.0.1.00000000}." + k for k in ("bt", "array"))
INPUTS = Inputs({BT: "DJI Mic Mini 2 Hands-Free", ARRAY:"麦克风阵列"}, BT,
                (ARRAY,), frozenset({BT}))


def main():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    for face in ("msyh.ttc","msyhbd.ttc","SegoeIcons.ttf","segoeui.ttf","SegUIVar.ttf","seguisb.ttf"):
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + face)
    qt.setFont(QFont("Microsoft YaHei UI",10))
    errors, writes, payloads, calls = [], [], [], []
    keys = set()
    array_ready, primary_ready, closed, sent = [threading.Event() for _ in range(4)]

    def wait(until, reason):
        end = time.monotonic()+4
        while not until():
            qt.processEvents()
            if errors:
                raise errors[0]
            if time.monotonic()>end:
                raise AssertionError((reason,calls))
            time.sleep(.002)

    def simulate(owner, device, known, send, cancelled, *, on_resolved=None):
        key = known.default if device == -1 else device
        owner.active_key, owner.active_name = key, known.names[key]
        calls.append(key)
        if on_resolved:
            on_resolved(key)
        if key==ARRAY:
            array_ready.wait(3)
            for i in range(10):
                owner.packet_time = 1_000_000+i*200_000
                send(np.full(320,.125,"f"))
            while not cancelled() and not closed.wait(.003):
                pass
            send(np.full(320,.75,"f"))
            closed.set()
        else:
            primary_ready.wait(3)
            for i in range(12):
                owner.packet_time = 3_000_000+i*200_000
                send(np.full(320,.25,"f"))
            sent.set()

    def process(kind, audio):
        if kind=="final":
            offset = 2 + (int.from_bytes(audio[:2],"little") & 4095)
            payloads.append(np.frombuffer(audio[offset:],"<i2"))
        return {"text":"听写测试。"}

    with tempfile.TemporaryDirectory() as folder, ExitStack() as m:
        m.enter_context(patch.object(app,"DATA",Path(folder)))
        m.enter_context(patch.object(sys,"excepthook",lambda _,e,t:errors.append(e)))
        m.enter_context(patch.object(QSystemTrayIcon,"show",lambda *_:None))
        m.enter_context(patch.object(desktop.endpoints,"scan",return_value=INPUTS))
        m.enter_context(patch.object(desktop.AudioDevice,"prepare",return_value={}))
        m.enter_context(patch.object(desktop.wasapi,"capture",side_effect=simulate))
        legacy=m.enter_context(patch.object(desktop.AudioDevice,"start"))
        m.enter_context(patch.multiple(desktop,_register=lambda *_:True,_unregister=lambda *_:True,
                        _send=lambda *_:0,_key_state=lambda k:0x8000 if k in keys else 0,
                        application_name=lambda _:"sample.exe",focus_target=lambda:desktop.Target(1,2,3),
                        insert_text=lambda target,text,**kw:writes.append(text)))
        w = app.ui.Window()
        c = app.Controller(w)
        c.watch.stop()
        c.backend.process = process
        c.backend.vad = SimpleNamespace(reset=lambda:None, probability=lambda _:1.)
        c.personalize("configure",({"voice":"off","audio":"off","accent":False,"observe":False},))
        c.on_status("就绪",True,("dual","qwen"))
        def render(widget, name):
            if "--render" in sys.argv:
                path = Path(__file__).resolve().parents[1]/"work"/"ui-previews"/"mic-lead"
                path.mkdir(parents=True,exist_ok=True)
                assert widget.grab().save(str(path/(name+".png")))
        try:
            w._go(3)
            w.show()
            c.set_devices(INPUTS)
            qt.processEvents()
            assert not w.builtin_lead.isChecked() and w.builtin_lead.isVisible()
            render(w,"lead-off")
            w.builtin_lead.click()
            assert app.Memory(c.memory.path).settings["builtin_lead"] is True
            assert "同时启动" in w.lead_hint.text()
            c.set_devices(Inputs(INPUTS.names,BT))
            assert "仅用" in w.lead_hint.text()
            c.set_devices(INPUTS)
            assert "同时启动" in w.lead_hint.text() and not calls
            w.resize(820,550)
            qt.processEvents()
            render(w,"lead-on")
            w.hide()
            keys.update((0x11,0x5b))
            wait(lambda:len(calls)==2, "both workers")
            assert not w.listening and not w.builtin_lead.isEnabled() and w.island.wave.opening
            array_ready.set()
            wait(lambda:w.listening and w.using_builtin,"array ready")
            assert "内置麦" in w.island.state.text() and not c.open_timeout.isActive()
            assert c.session.device_name == INPUTS.names[BT]
            clock = (c.started,w.island.started)
            render(w.island,"lead-live")
            primary_ready.set()
            wait(lambda:closed.is_set() and sent.is_set() and not w.using_builtin,"handoff")
            assert (c.started,w.island.started)==clock
            assert "正在聆听" in w.island.state.text()
            keys.clear()
            wait(lambda:not c.session and not c.jobs,"final")
            assert len(payloads)==len(writes)==1
            raw = payloads[0]
            assert np.all(raw[:3200]==4096) and np.all(raw[3216:7040]==8192)
            assert np.max(raw)<=8192 and not raw[7040:].any()
            assert w.builtin_lead.isEnabled()
            w.builtin_lead.click()
            assert app.Memory(c.memory.path).settings["builtin_lead"] is False
            assert not errors,errors
            legacy.assert_not_called()
            print("Default off, persisted switch, exact pair, honest ready indicator, continuous clock, one ordered insertion.")
        finally:
            keys.clear()
            array_ready.set()
            primary_ready.set()
            closed.set()
            c.shutdown()
            w.hide()
            w.island.hide()
            qt.processEvents()


if __name__=="__main__":
    main()
