"""Exercise the packaged Qt client on an invisible desktop, with synthetic errors and bundled speech."""
import os
from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys
import time
from unittest.mock import Mock, patch
import wave

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from PySide6.QtGui import QFontDatabase, QFont, QKeyEvent
import app
import benchmark
import desktop
import ipc
from learning import Edit
import reading
import reading_material
import reading_ui
import practice
import ui
from stream import Detector


def guided_audio():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_dialect_audio import SYNTH
    card = next(c for c in reading_material.CARDS if c.word=="ChatGPT")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        lines = (card.example, card.check, "使用 ChatGPT 编写文档。")
        (folder/"phrases.json").write_text(json.dumps(lines,ensure_ascii=False),encoding="utf8")
        exe = shutil.which("pwsh.exe") or Path(os.environ["SystemRoot"])/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        subprocess.run([exe,"-NoProfile","-NonInteractive","-Command",SYNTH],cwd=tmp,
                       check=True,timeout=45,creationflags=subprocess.CREATE_NO_WINDOW)
        clips = []
        for i in range(len(lines)):
            with wave.open(str(folder/f"Huihui-{i}.wav")) as w:
                x = np.frombuffer(w.readframes(w.getnframes()),"<i2").astype("f") / 32768.
                clips.append(np.pad(x,(3200,2400)))
        return card,clips


def main():
    for module in (app,ui,desktop,reading,reading_material,reading_ui,practice):
        assert Path(module.__file__).parent == ROOT, module.__file__
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    for family in ("msyh.ttc", "msyhbd.ttc", "SegoeIcons.ttf", "segoeui.ttf", "SegUIVar.ttf", "segmdl2.ttf"):
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + family)
    qt.setFont(QFont("Microsoft YaHei UI",10))
    keys, faults, writes, prompts = set(), [], [], []
    current = ["我用派森处理这些数据。"]

    def decode(kind, data):
        if kind != "final":
            return {"text":"这是草稿"}
        size = int.from_bytes(data[:2],"little") & 4095
        prompts.append(data[2:2+size])
        return {"text":current[0]}

    def wait(condition, seconds=12):
        limit = time.monotonic()+seconds
        while time.monotonic()<limit:
            qt.processEvents()
            if faults:
                raise faults[0]
            if condition():
                return
            time.sleep(.008)
        raise TimeoutError("waiting for reading action")

    def run_modal(action, check):
        failed = []
        def exercise():
            d = qt.activeModalWidget()
            try:
                assert d is not None
                check(d)
                assert not d.isVisible(), "test forgot to close the window"
            except BaseException as exc:
                failed.append(exc)
                if d is not None:
                    d.reject()
        QTimer.singleShot(45,exercise)
        action()
        if failed:
            raise failed[0]
        if faults:
            raise faults[0]

    def grab(w, name):
        if "--render" in sys.argv:
            qt.processEvents()
            assert w.grab().save(str(Path(__file__).resolve().parents[1]/"work"/(name+".png")))

    with tempfile.TemporaryDirectory() as temp, ExitStack() as ctx:
        ctx.enter_context(patch.object(sys,"excepthook",lambda _,exc,tb:faults.append(exc)))
        ctx.enter_context(patch.object(app,"DATA",Path(temp)))
        ctx.enter_context(patch.object(QSystemTrayIcon,"show",lambda *_:None))
        ctx.enter_context(patch.multiple(desktop,Microphone=Mock,_register=lambda *_:True,_unregister=lambda *_:True,
            _key_state=lambda k: 0x8000 if k in keys else 0, _send=lambda n,*_:n,
            focus_target=lambda:None, insert_text=lambda *a,**kw:writes.append(a)))
        w = ui.Window()
        c = app.Controller(w)
        c.watch.stop()
        c.input_watcher.close()
        c.backend.vad = Detector()
        if "--live" not in sys.argv:
            c.backend.process = decode
        c.on_status("本地引擎",True,("dual","qwen"))
        c.personalize("configure",({"voice":"off","context":False,"observe":False,"prosody":False},))
        c.personalize("select_dialect",("",))
        speech = np.pad(benchmark.sample("zh")[:36000],(0,6000))
        c.memory.add_history("过去的听写")
        w.set_text("一份正在编辑的草稿")
        try:
            w.resize(820,550)
            w.show()
            qt.processEvents()
            w.set_capture_state(True,0)
            assert not w.reading_button.isEnabled() and not w.tray_reading.isEnabled()
            w.set_capture_state(False,0)
            assert w.reading_button.isEnabled() and w.personal.reading_button.isEnabled()
            grab(w,"reading-home")

            def capture(d, hotkey=False, audio=speech):
                starts = c.mic.start.call_count
                stops = c.mic.stop.call_count
                if hotkey:
                    keys.update((0x11,0x5b))
                    wait(lambda: c.practice.source == "hotkey",2)
                else:
                    d.hold._begin()
                assert c.mic.start.call_count == starts+1 and c.practice.session.take is None
                assert d.busy and not d.save.isEnabled() and not d.which.isEnabled()
                assert "启动中" in d.hold.text() and not c.jobs and c.session is None
                callback = c.mic.start.call_args.args[1]
                callback(audio.copy())
                wait(lambda:"可以说话" in d.hold.text())
                assert c.practice.timeout.interval() == 15000
                if hotkey:
                    keys.clear()
                    wait(lambda: not c.practice.source, 2)
                else:
                    d.hold._finish()
                assert c.mic.stop.call_count == stops+1
                wait(lambda:not d.busy,35)
                assert not c.practice.session and not c.practice.traces
                assert not writes and not c.jobs and c.session is None

            if "--live" in sys.argv:
                item, clips = guided_audio()
                assert ipc.request("status")["loaded"]
                target = desktop.Target(10, 20, 30)
                ctx.enter_context(patch.multiple(desktop,focus_target=lambda:target,
                    application_name=lambda _:"demo.exe",modifiers_down=lambda:False,
                    _activate=lambda *_:False))
                c.backend.adaptive = True
                c.personalize("configure",({"context":True},))
                def live(d):
                    d.group.setCurrentText(item.group)
                    d.which.setCurrentIndex(d.which.findData(item.word))
                    capture(d,True,clips[0])
                    assert d.proposal and d.proposal.sample, (d.heard.text(), d.info.text())
                    print("live practice",d.heard.text(),d.proposal.word,flush=True)
                    d.save.click()
                    data = c.memory.path.read_bytes()
                    d.tabs["check"].click()
                    capture(d,False,clips[1])
                    print("same audio",d.heard.text(),d.after.text(),d.info.text(),flush=True)
                    assert d.checks[item.word][1]
                    assert c.memory.path.read_bytes()==data
                    d.reject()
                run_modal(w.reading_button.click,live)
                assert not writes and not c.recordings.entries and c.memory.history==["过去的听写"]
                assert app.Memory(c.memory.path).learning.book.get(item.word).samples
                w.hide()
                keys.update((0x11,0x5b))
                wait(lambda:c.session is not None,2)
                c.mic.start.call_args.args[1](clips[2].copy())
                keys.clear()
                wait(lambda:not c.jobs and bool(writes),35)
                assert len(writes)==1 and item.word in writes[0][1],writes
                assert c.memory.history==[writes[0][1],"过去的听写"]
                print("ordinary insertion after practice",writes[0][1],flush=True)
                return

            def practice_flow(d):
                assert not c.memory.learning.region and not c.mic.start.called
                assert d.current.word=="Python" and d.mode=="sentence"
                grab(d,"reading-lesson")
                capture(d,True)
                assert d.save.isEnabled() and d.proposal.sample and d.proposal.heard=="派森", d.info.text()
                assert not c.memory.learning.book.lessons
                grab(d,"reading-proposal")
                d.save.click()
                assert not d.save.isEnabled() and d.current.word=="Python"
                row = c.memory.learning.book.get("Python")
                assert row.review and row.sentences==1 and len(row.samples)==1
                assert d.group.findText("重点复习")>=0 and d.bar.value()==1
                d.tabs["check"].click()
                # Same bundled audio, no synthetic timing anchors. Keep the target at
                # the same two units out of ten, with a different sentence around it.
                current[0]="试用派森写一个小工具。"
                unchanged=c.memory.path.read_bytes()
                capture(d)
                assert d.heard.text()==current[0], d.heard.text()
                assert "Python" in d.after.text(), d.after.text()
                assert not d.save.isVisible() and d.checks["Python"]==(False,True)
                assert c.memory.path.read_bytes()==unchanged
                grab(d,"reading-comparison")
                d.tabs["word"].click()
                current[0]="Python。"
                capture(d)
                assert d.proposal.sample and not d.proposal.different
                assert d.accept_next.isEnabled()
                qt.sendEvent(d, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.ControlModifier))
                qt.sendEvent(d, QKeyEvent(QEvent.KeyRelease, Qt.Key_Return, Qt.ControlModifier))
                assert c.memory.learning.book.get("Python").count==2
                assert not d.accept_next.isEnabled()
                assert d.current.word=="VS Code" and not d.proposal
                assert d.group.findText("重点复习")==-1
                current[0]="完全没有念提示的词。"
                capture(d)
                assert not d.save.isEnabled() and not d.proposal
                d.hold._begin()
                d.hold._finish()
                assert not d.busy and "还没就绪" in d.info.text()
                d.hold._begin()
                qt.sendEvent(d,QEvent(QEvent.WindowDeactivate))
                assert not c.practice.session and not d.busy
                d.hold._finish()
                d.reject()

            run_modal(w.reading_button.click,practice_flow)
            assert not c.practice.dialog and not c.practice.session and not c.practice.traces
            assert not writes and all(x==b"" for x in prompts) and len(prompts)==4, prompts
            assert app.Memory(c.memory.path).learning==c.memory.learning
            assert w.personal.list.count()==1 and w.personal.remove_samples.isEnabled()
            assert w.personal.remove_all.isEnabled()
            print("On-demand input, held Ctrl + Win, consent, correct/incorrect samples, no answer hints, transfer and interruption OK.")

            def custom(d):
                assert d.mode=="word" and d.current.word=="VS Code"
                def add(dialog):
                    assert isinstance(dialog,reading_ui.AddReading)
                    dialog.inputs[0].setText("智能工单")
                    dialog.inputs[1].setText("我没写出目标词")
                    dialog.accept()
                    assert dialog.isVisible() and "完整" in dialog.notice.text()
                    dialog.inputs[1].setText("打开智能工单的详情。")
                    dialog.inputs[2].setText("提交一条新的智能工单。")
                    dialog.accept()
                run_modal(d.add.click,add)
                assert d.current.word=="智能工单" and d.mode=="sentence"
                current[0]=d.current.example
                capture(d)
                assert d.proposal.sample and d.save.isEnabled()
                d.save.click()
                assert d.remove.isVisible() and d.state.book.get("智能工单").count==1
                grab(d,"reading-custom")
                run_modal(d.remove.click,lambda confirm:confirm.accept())
                assert not c.memory.learning.book.custom and not c.memory.learning.book.get("智能工单").count
                d.reject()
            w.hide()
            run_modal(w.tray_reading.trigger,custom)
            assert w.isVisible()
            w._go(2)
            grab(w,"reading-data")
            w.personal.list.setCurrentRow(0)
            w.personal.forget.click()
            assert not c.memory.learning.book.lessons and not w.personal.list.count()
            assert not w.personal.remove_all.isEnabled()
            c.personalize("configure",({"accent":False},))
            def disabled(d):
                current[0]=d.current.example
                capture(d)
                assert not d.proposal.sample and "仅记写法" in d.info.text()
                d.save.click()
                assert d.state.book.get(d.current.word).count==1
                d.reject()
            run_modal(w.personal.reading_button.click,disabled)
            assert not w.personal.remove_samples.isEnabled() and w.personal.remove_all.isEnabled()
            c.personalize("learn",(Edit("智能公单",0,"智能公单","智能工单",dialect=""),))
            def suggest(d):
                def select_word(add):
                    assert add.suggestions.isVisible() and add.suggestions.count()==2
                    add.suggestions.activated.emit(1)
                    assert add.inputs[0].text()=="智能工单"
                    add.inputs[0].setText("Python")
                    assert add.ok.text()=="开始练习"
                    add.inputs[1].setText("请用 Python 输出月报。")
                    add.inputs[2].setText("我们用 Python 对比报价。")
                    grab(add,"reading-add")
                    add.accept()
                run_modal(d.add.click,select_word)
                assert d.group.currentText()=="我的练习" and d.current.word=="Python"
                assert len(d.state.book.custom)==1
                run_modal(d.remove.click,lambda confirm:confirm.accept())
                assert d.state.book.get("Python").count==1 and not d.state.book.custom
                d.group.setCurrentText("汉字发音")
                d.tabs["word"].click()
                assert d.tabs["word"].text()=="读单字" and len(d.current.word)==1
                grab(d,"reading-single")
                d.reject()
            run_modal(w.reading_button.click,suggest)
            c.personalize("configure",({"voice":"mine"},))
            def no_voice(d):
                count = c.mic.start.call_count
                d.hold._begin()
                d.hold._finish()
                assert "只听我" in d.info.text() and c.mic.start.call_count==count and not d.proposal
                d.reject()
            run_modal(w.reading_button.click,no_voice)
            assert c.memory.history==["过去的听写"] and w.editor.toPlainText()=="一份正在编辑的草稿"
            assert not writes and not c.voice.store.exists and not c.recordings.entries
            assert not faults, faults
            print("Resume, custom cards, tray, personal learning, accent off, forget, drafts, speaker profile and recording archive isolated OK.")
        finally:
            keys.clear()
            c.shutdown()
            qt.processEvents()


if __name__ == "__main__":
    main()
