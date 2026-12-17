"""Exercise the controller with simulated holds and separate Windows editors.

The fixture runs entirely on a private desktop. It never uses a physical mic,
an interactive editor, the user's clipboard, profile or real shortcut.
"""
from contextlib import ExitStack
from pathlib import Path
import os
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import Mock, patch

from check_reader import ROOT, Editor, build, build_reader, on_private_desktop
from check_input_writer import read


def exercise(exe, render, service=False):
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    from PySide6.QtWidgets import QApplication,QSystemTrayIcon
    from PySide6.QtGui import QFontDatabase,QFont
    import numpy as np
    import app
    import desktop as d
    qt=QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    if render:
        for name in ("msyh.ttc","msyhbd.ttc","segoeui.ttf","SegoeIcons.ttf","seguisb.ttf","SegUIVar.ttf"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+name)
        qt.setFont(QFont("Microsoft YaHei UI",10))
    keys,errors,notices=set(),[],[]
    allow,waiting=threading.Event(),threading.Event()
    focus=None
    mic=Mock()
    fake_vad=Mock(probability=lambda frame: float(np.any(frame)))
    draft,final="",""
    writes=[]

    def recognize(kind,_data):
        if kind=="preview":
            return {"text":draft}
        answer=final
        waiting.set()
        if not allow.wait(9):
            errors.append(TimeoutError("artificial decoding barrier"))
        return {"text":answer}

    def target(editor):
        a,b,c=map(int,editor.cmd("FOCUS").split())
        tid,pid=d._identity(c)
        return d.Target(a,b,c,d._identity(a)[0],pid,tid)

    def wait(test,reason,timeout=6):
        deadline=time.monotonic()+timeout
        while True:
            qt.processEvents()
            if errors:
                raise errors[0]
            if test():
                return
            if time.monotonic()>=deadline:
                raise TimeoutError((reason,notices,read(first),read(second),list(c.delivery.stopped.items())))
            time.sleep(.004)

    def press(editor):
        nonlocal focus
        start=c.serial
        focus=target(editor)
        keys.update((0x11,0x5b))
        wait(lambda: c.session and c.serial>start,"hold did not start")
        assert c.jobs[c.serial].bound
        return c.session

    def speak(guess):
        nonlocal draft
        draft=guess
        c.session.feed(np.ones(13*512,"f")*.05)

    def release():
        keys.clear()
        wait(lambda:c.session is None,"release stalled")

    def done():
        wait(lambda:not c.jobs and not c.delivery.channels,"delivery did not finish")

    with ExitStack() as mocks:
        root=mocks.enter_context(tempfile.TemporaryDirectory())
        first=Editor("edit")
        second=Editor("rich")
        mocks.callback(first.close)
        mocks.callback(second.close)
        mocks.enter_context(patch.object(app,"DATA",Path(root)))
        mocks.enter_context(patch.object(sys,"excepthook",lambda _,err,tb:errors.append(err)))
        mocks.enter_context(patch.object(QSystemTrayIcon,"show",lambda *_:None))
        mocks.enter_context(patch.multiple(d, Microphone=lambda:mic, focus_target=lambda:focus,
            _register=lambda *_:True, _unregister=lambda *_:True, _key_state=lambda key:0x8000 if key in keys else 0,
            _send=lambda n,*_:n, _activate=lambda *_:writes.append("activate"),
            insert_text=lambda *a,**kw:writes.append("legacy"),list_devices=lambda:[(-1,"fixture")]))
        w=app.ui.Window()
        w.reveal=lambda:writes.append("reveal")
        w.notify=lambda msg,*_:notices.append(msg)
        c=app.Controller(w)
        c.delivery.writer=Path(exe)
        c.watch.stop()
        c.backend.process=recognize
        c.backend.vad=fake_vad
        c.personalize("configure",({"voice":"off","audio":"off","accent":False,
                                    "context":False,"punctuation":False,"observe":False},))
        c.apply_settings({**c.memory.settings,"recordings":False})
        c.on_status("ready",True,("dual","qwen"))
        try:
            assert w.auto.isChecked() and w.live.isChecked()
            if service:
                from benchmark import sample
                import ipc
                import stream
                assert ipc.request("status")["loaded"]
                c.backend.process=ipc.request
                c.backend.vad=stream.Detector()
                for lang in ("zh","en"):
                    signal=sample(lang)
                    press(first)
                    start=time.perf_counter()
                    changes=[]
                    for pos in range(0,len(signal),640):
                        c.session.feed(signal[pos:pos+640])
                        due=start+(pos+640)/16000
                        wait(lambda:time.perf_counter()>=due,"clock",1.)
                        actual=read(first)[0]
                        if actual and (not changes or changes[-1][1]!=actual):
                            changes.append((round((time.perf_counter()-start)*1000),actual))
                    release()
                    wait(lambda:not c.jobs and not c.delivery.channels,"public samples",25)
                    finished=round((time.perf_counter()-start)*1000)
                    visible=read(first)[0]
                    assert visible and visible==c.memory.history[0] and not w.pending_copy,notices
                    assert changes and changes[0][0]<len(signal)/16
                    assert ("早上" if lang=="zh" else "gold") in visible.lower()
                    print(lang,"audio_ms",round(len(signal)/16),"first_ms",changes[0][0],
                          "pre-release updates",len(changes),"final_ms",finished,"exact final",flush=True)
                    first.edit(0,1000,"")
                assert not writes and not errors
                return
            if render:
                folder=ROOT/"work"/"focus-live"
                folder.mkdir(parents=True,exist_ok=True)
                w.show()
                w._go(3)
                qt.processEvents()
                w.live.parentWidget().setFocus()
                for area in w.findChildren(app.ui.QScrollArea):
                    if area.isVisible() and area.isAncestorOf(w.live):
                        area.ensureWidgetVisible(w.live,0,24)
                qt.processEvents()
                assert w.grab().save(str(folder/"settings.png"))
                w._go(0)
            press(first)
            original=c.serial
            speak("今天的天器")
            wait(lambda:read(first)[0]=="今天的天器","first visible draft")
            first.cmd("NEXT")
            focus=None
            speak("今天的天气不错")
            wait(lambda:w.editor.toPlainText()=="今天的天气不错","preview in dictation window")
            wait(lambda:original in c.delivery.stopped,"native focus loss not detected")
            assert read(first)==("今天的天器","",False)
            assert not c.memory.history and c.session and not waiting.is_set()
            final="今天的天气不错。"
            release()
            wait(waiting.is_set,"first decode")
            press(second)
            speak("另一条")
            wait(lambda:read(second)[0]=="另一条","unrelated field waited for previous final")
            allow.set()
            wait(lambda:original in w.pending_copy,"manual recovery for first final")
            assert w.pending_copy[original][0]==final
            assert read(first)==("今天的天器","",False) and read(second)==("另一条","",True)
            final="另一条消息。"
            release()
            done()
            assert read(second)[0]==final and list(w.pending_copy)==[original]
            assert c.memory.history[:2]==["另一条消息。","今天的天气不错。"]
            w.clear_pending_copy()
            print("Native focus loss froze the draft. An independent new hold received its own final only.")

            first.cmd("FOCUS")
            first.edit(0,100,"")
            allow.clear()
            waiting.clear()
            press(first)
            speak("第一断")
            wait(lambda:read(first)[0]=="第一断","first hold")
            final="第一段。"
            release()
            wait(waiting.is_set,"overlap barrier")
            press(first)
            speak("第二段")
            wait(lambda:read(first)[0]=="第一断第二段","overlapping previews")
            allow.set()
            wait(lambda:read(first)[0]=="第一段。第二段","earlier correction disturbed suffix")
            final="第二段。"
            release()
            done()
            assert read(first)[0]=="第一段。第二段。" and not w.pending_copy
            print("Same target, two overlapping holds and an earlier revision in order.")

            first.edit(0,100,"")
            press(first)
            speak("原文")
            wait(lambda:read(first)[0]=="原文","manual edit test")
            first.edit(0,2,"手改")
            final="原文已修正。"
            release()
            done()
            assert read(first)==("手改","",True)
            assert w.pending_copy[c.serial][0]==final
            clipboard=Mock()
            if render:
                w.resize(820,550)
                qt.processEvents()
                assert w.grab().save(str(folder/"pending.png"))
            with patch.object(QApplication,"clipboard",return_value=clipboard):
                w.copy_result.click()
            clipboard.setText.assert_called_once_with(final)
            assert not w.pending_copy
            first.edit(0,100,"")
            with patch.object(d,"native_cursor",return_value=None):
                press(second)
                speak("还在说")
                wait(lambda:read(second)[0].endswith("还在说"),"shared input")
                second.cmd("NEXT")
                focus=None
                wait(lambda:not c.delivery.channels,"latched focus loss")
                focus=target(second)
                final="还在说话。"
                release()
                done()
            assert read(second)==("另一条消息。还在说","",True)
            assert w.pending_copy[c.serial][0]==final
            w.clear_pending_copy()
            print("Edited draft preserved. Shared-focus loss latched through refocus. Manual copy only.")

            second.edit(0,100,"")
            allow.clear()
            waiting.clear()
            press(second)
            earlier=c.serial
            speak("原句")
            wait(lambda:c.delivery.active[earlier][0].sent=="原句","await original caret")
            final="原句。"
            release()
            wait(waiting.is_set,"caret decode barrier")
            second.cmd("SELECT 0 0")
            press(second)
            speak("开头")
            wait(lambda:read(second)[0]=="开头原句","new caret did not receive second hold")
            allow.set()
            wait(lambda:earlier in w.pending_copy,"previous hold should be manual")
            assert w.pending_copy[earlier][0]=="原句。"
            final="开头，"
            release()
            done()
            assert read(second)[0]=="开头，原句"
            w.clear_pending_copy()

            first.edit(0,100,"保留后缀")
            first.cmd("SELECT 0 2")
            press(first)
            speak("新")
            wait(lambda:w.editor.toPlainText()=="新","selected text preview")
            assert read(first)[0]=="保留后缀"
            final="新的"
            release()
            done()
            assert read(first)[0]=="新的后缀"
            first.edit(0,100,"")
            print("New press at moved caret and selected text protected until final.")

            focus=None
            keys.update((0x11,0x5b))
            wait(lambda:c.session is not None,"missing target start")
            focus=target(first)
            speak("无目标")
            final="无目标。"
            release()
            done()
            assert read(first)[0]=="" and w.pending_copy[c.serial][0]==final
            w.clear_pending_copy()
            print("Unbound press never acquired a destination later.")

            # The key-down snapshot can become stale before Qt dispatches it.
            old=target(first)
            focus=target(second)
            c.delivery.bind(-1,old,True,True)
            assert c.delivery.stopped.get(-1)=="FOCUS" and not c.delivery.channels
            c.delivery.finish(-1,"仅手动复制")
            assert w.pending_copy.pop(-1)[0]=="仅手动复制"
            w.clear_pending_copy()
            # Simulate a focus change immediately before an enqueued edit. Do
            # not depend on another 60 ms polling interval to prevent the write.
            focus=target(first)
            c.delivery.bind(-2,focus,True,True)
            wait(lambda:c.delivery.active[-2][0].mode,"foreground bind")
            c.delivery.watch.stop()
            focus=target(second)
            c.delivery.preview(-2,"不应写入")
            assert c.delivery.stopped.get(-2)=="FOCUS" and not c.delivery.channels
            c.delivery.finish(-2,"仅手动复制")
            assert w.pending_copy[-2][0]=="仅手动复制"
            assert read(first)[0]=="" and read(second)[0]=="开头，原句"
            w.clear_pending_copy()
            print("Stale binds and changes between focus polls fail closed.")

            w.live.click()
            assert not c.memory.settings["live_insert"]
            allow.clear()
            waiting.clear()
            press(first)
            speak("待定稿")
            final="离开原窗口后仅可复制。"
            release()
            wait(waiting.is_set,"final-only decode barrier")
            focus=target(second)
            wait(lambda:not c.delivery.channels,"native window switch during decode")
            focus=target(first)
            allow.set()
            done()
            assert read(first)[0]=="" and read(second)[0]=="开头，原句"
            assert w.pending_copy[c.serial][0]==final
            w.clear_pending_copy()
            print("Final-only delivery stayed stopped after changing windows and switching back.")
            press(first)
            speak("不写预览")
            wait(lambda:w.editor.toPlainText()=="不写预览","preview off")
            assert read(first)[0]==""
            final="只写定稿。"
            release()
            done()
            assert read(first)[0]==final
            assert not w.processing and w.auto.isEnabled()
            w.auto.click()
            assert not c.memory.settings["auto_insert"]
            assert not w.live.isEnabled()
            focus=target(first)
            keys.update((0x11,0x5b))
            wait(lambda:c.session is not None,"manual-only session")
            speak("用户关闭自动输入")
            final="用户关闭自动输入。"
            release()
            done()
            assert read(first)[0]=="只写定稿。"
            assert "legacy" not in writes and "activate" not in writes
            assert writes.count("reveal")==1 and not errors
            print("Final-only and auto-insert off preserved. No foreground activation or legacy writes.")
        finally:
            allow.set()
            keys.clear()
            c.shutdown()
            w.hide()
            w.island.hide()
            qt.processEvents()


if __name__=="__main__":
    if "--fixture" not in sys.argv:
        build()
        exe=ROOT/"work"/"TestInput.exe" if "--reuse" in sys.argv else build_reader(test=True,writer=True)
        on_private_desktop(Path(__file__).resolve(),[str(exe),str(int("--render" in sys.argv)),
                                                    str(int("--service" in sys.argv))])
    else:
        with open(sys.argv[2],"w",encoding="utf8") as log:
            sys.stdout=sys.stderr=log
            try:
                exercise(sys.argv[3],bool(int(sys.argv[4])),bool(int(sys.argv[5])))
            except Exception:
                traceback.print_exc()
                sys.exit(1)
