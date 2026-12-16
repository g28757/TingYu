"""Run with the distribution's isolated Python and an explicit code root. No personal data."""
import sys
from pathlib import Path
import os
import subprocess
import hashlib
import json
import tempfile
from unittest.mock import patch, Mock

ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import app
import benchmark
import desktop
import engine
import frontend
import ipc
import language
import learning_ui
import live_input
import memory
import observer
import stream
import ui
from learning import Edit
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import numpy as np


def main():
    for module in (app, desktop, benchmark, engine, frontend, language, learning_ui, memory,
                   live_input, observer, ipc, stream, ui):
        assert Path(module.__file__).parent == ROOT, module.__file__
    assert Path(sys.executable).resolve().parent == ROOT / "runtime"
    for filename, digest in json.loads(Path(sys.argv[2]).read_text(encoding="utf8")).items():
        with (ROOT / "models" / "learning" / filename).open("rb") as f:
            assert hashlib.file_digest(f,"sha256").hexdigest() == digest, filename
    print("Verified isolated imports and learning asset hashes", ROOT)
    result = subprocess.run([str(ROOT / "TingYuRange.exe")],
                            input=b"BEGIN 1 1 1 1 RmFrZQ== 0\nPOLL\nEXIT\n",
                            capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    assert result.stdout.splitlines() == [b"END 1", b"OK", b"OK"],result.stdout
    print("Native reader pipe works, invalid target refused.")
    assert live_input.WRITER == ROOT / "TingYuInput.exe"
    result = subprocess.run([str(live_input.WRITER)], input=b"BIND 0 0 0 0 0 0 0 0 0 0 0\n",
                            capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    assert result.stdout.splitlines() == [b"STOP CLOSED"],result.stdout
    print("Native writer pipe works, invalid target refused.")
    assert language.warmup() and frontend.network()
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    with tempfile.TemporaryDirectory() as temp, patch.object(app,'DATA',Path(temp)), \
         patch.object(QSystemTrayIcon,"show",lambda _: None), \
         patch.multiple(desktop, _register=lambda *_: True, _unregister=lambda *_: True,
                        _key_state=lambda _: 0, _send=lambda *_: 0, Microphone=Mock,
                        focus_target=lambda:None):
        w = ui.Window()
        c = app.Controller(w)
        c.watch.stop()
        try:
            m = c.memory
            original = "帮我打开听雨输入法。"
            m.learn_many([Edit(original,4,"听雨","听屿")])
            plan = memory.Memory(m.path).plan("code.exe")
            assert plan.process("我喜欢听雨的声音。").text == "我喜欢听雨的声音。"
            assert plan.process("帮我打开听雨输入法。").text == "帮我打开听屿输入法。"
            assert plan.process("我今天的新情特别好。").text == "我今天的心情特别好。"
            assert plan.process("用 python 编程。").text == "用 Python 编程。"
            sample = benchmark.sample('zh')
            strong = frontend.FrontEnd("strong").process(sample)
            assert strong.shape == sample.shape and np.isfinite(strong).all()
            w.set_learning(m.learning, "code.exe")
            for i in range(4):
                w._go(i)
                qt.processEvents()
            assert w.audio_mode.currentData()=="auto" and w.personal.list.count()==1
            print("Voice, GUI, DPAPI, contextual spelling, application switching passed.")
            if "--live" in sys.argv:
                status = ipc.request('status')
                print(status)
                assert status["adaptive"] and status["loaded"] and "dual" in status["models"]
                prev = ipc.request("preview",engine.packet(sample,adaptive=True))
                assert len(prev["ticks"]) >= 8
                assert [ms for _,ms in prev["ticks"]] == sorted(ms for _,ms in prev["ticks"])
                weak = frontend.FrontEnd().process(sample / 2400)
                final = ipc.request("final",engine.packet(weak,model="dual",adaptive=True))
                assert final["source"] == "dual" and "早上" in final["text"], final
                trace = plan.process(final["text"],weak,prev["ticks"])
                idx = trace.text.index("早上")
                event = trace.edit(idx,"早上","上午")
                assert event.sound and event.app == "code.exe"
                m.learn_many([event])
                updated = memory.Memory(m.path)
                assert updated.learning.entries[0].samples
                assert "上午" in updated.plan("code.exe").process(final["text"], weak, prev["ticks"]).text
                print("Live service: ordered time anchors, weak speech, both final models and accent feedback OK.")
        finally:
            c.shutdown()
            qt.processEvents()
    print("Distribution OK")


if __name__ == "__main__":
    main()
