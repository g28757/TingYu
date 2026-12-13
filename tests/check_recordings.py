"""Complete playback flow using generated signals and a disposable profile only.
No live microphone, real user history, global shortcut, insertion or audible output.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 and not sys.argv[1].startswith("--") else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(Path(__file__).resolve().parent))
import numpy as np
from PySide6.QtCore import Qt, QTimer, QEvent
from PySide6.QtGui import QFontDatabase, QFont
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QScrollArea
import app
import desktop
import replay_ui
from check_voice import SimulatedMic
from recordings import RATE, Take, _pcm
from playback import Player


class SimulatedPlayer:
    def __init__(self):
        self.playing = False
        self.starts = []
        self.cursor = 0

    def start(self, audio, at):
        assert not self.playing
        self.starts.append((audio, at))
        self.cursor = at
        self.playing = True

    def position(self):
        return self.cursor

    def stop(self):
        self.playing = False


def native_silence():
    output = Player()
    zeros = bytes(RATE * 2)
    try:
        output.start(zeros, 0)
        deadline = time.monotonic() + 3
        while output.position() < RATE//8:
            assert time.monotonic() < deadline
            time.sleep(.01)
        at = output.position()
        assert 0 < at < RATE
        output.stop()
        output.start(zeros,at)
        assert output.position() >= at
        while output.position() < RATE:
            assert time.monotonic() < deadline
            time.sleep(.01)
        print("Native output, silent PCM only, interrupted at", at, "resumed through sample", output.position())
    finally:
        output.stop()


def run():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    for family in ("msyh.ttc","msyhbd.ttc","SegoeIcons.ttf","segoeui.ttf","SegUIVar.ttf","seguisb.ttf"):
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + family)
    qt.setFont(QFont("Microsoft YaHei UI",10))
    faults, notices, final_pcm, writes = [], [], [], []
    mic = SimulatedMic()

    def wait(check, msg, seconds=6):
        deadline = time.monotonic()+seconds
        while True:
            qt.processEvents()
            if faults:
                raise faults[0]
            if check():
                return
            assert time.monotonic()<deadline, (msg,notices)
            time.sleep(.003)

    def grab(widget,name):
        if "--render" in sys.argv:
            qt.processEvents()
            assert widget.grab().save(str(Path(__file__).resolve().parents[1]/"work"/(name+".png")))

    def process(kind, data):
        if kind == "final":
            skip = 2 + (int.from_bytes(data[:2],"little") & 4095)
            final_pcm.append(data[skip:])
            return {"text": ["明天上午十点开会。", "请把这份文档发给我。", "检查一下麦克风的声音。",
                        "测试一下这段中文，", "再说一句 Hello World。", "不用保存录音。"][len(final_pcm)-1]}
        return {"text":""}

    def confirm(button, yes):
        def answer():
            ask = QApplication.activeModalWidget()
            assert isinstance(ask, app.ui.Sheet)
            ask.accept() if yes else ask.reject()
        QTimer.singleShot(10,answer)
        button.click()

    with tempfile.TemporaryDirectory() as home, ExitStack() as mocks:
        mocks.enter_context(patch.object(sys,"excepthook",lambda _,error,tb:faults.append(error)))
        mocks.enter_context(patch.object(app,"DATA",Path(home)))
        mocks.enter_context(patch.object(replay_ui,"Player",SimulatedPlayer))
        mocks.enter_context(patch.object(QSystemTrayIcon, "show", lambda *_:None))
        mocks.enter_context(patch.multiple(desktop, Microphone=lambda:mic, _register=lambda *_:True,
            _unregister=lambda *_:True, _key_state=lambda *_:0, _send=lambda *a:0,
            focus_target=lambda:desktop.Target(3,4,5), application_name=lambda _: "demo.exe",
            modifiers_down=lambda:False, insert_text=lambda where,text,**kw:writes.append(text)))
        w = app.ui.Window()
        mocks.enter_context(patch.object(w,"notify",lambda msg,*a:notices.append(msg)))
        c = app.Controller(w)
        c.watch.stop()
        c.input_watcher.close()
        c.backend.vad = SimpleNamespace(reset=lambda:None, probability=lambda data:float(np.max(abs(data))>.001))
        c.backend.process = process
        c.personalize("configure", ({"voice":"off","audio":"auto","context":False,"accent":False,
                                    "observe":False,"prosody":False},))
        c.on_status("本地引擎",True,("dual","qwen"))
        r = c.recordings
        try:
            w.show()
            w.recordings_button.click()
            wait(lambda: r.dialog is not None, "empty dialog")
            assert not r.dialog.play.isEnabled() and not r.dialog.clear.isEnabled()
            grab(r.dialog, "recordings-empty")
            r.dialog.reject()
            assert not r.dialog and not mic.starts
            c.begin("button")
            assert c.session.take is not None and not w.save_recordings.isEnabled()
            c.stop()
            assert not c.jobs and not r.entries
            # Three overlapping releases, followed by a two-part dictation.
            t = np.arange(RATE*3,dtype="f")/RATE
            rng = np.random.default_rng(682)
            audio = (np.sin(1735*t) * np.sin(8*t)**2 * (.33+np.cos(23*t)**2)*.27
                     + rng.normal(0,.012,len(t))).astype("f")
            for i in range(3):
                c.begin("button")
                mic.feed(audio[:RATE*(i+1)])
                c.stop()
            wait(lambda: not c.jobs and len(r.entries)==3,"initial holds")
            c.begin("button")
            first = audio + .053
            gap = np.zeros(56*512,"f")
            mic.feed(np.r_[first,gap])
            wait(lambda:len(writes)==4,"live insertion before release")
            assert c.session and len(r.entries) == 3
            mic.feed(audio)
            c.stop()
            wait(lambda:not c.jobs and len(r.entries)==4, "two segments should yield one recording")
            assert len(writes)==5 and len(c.memory.history)==4
            assert c.memory.history_ids == [entry.uid for entry in r.entries]
            assert app.Memory(c.memory.path).history_ids==c.memory.history_ids
            raw, clean = r.archive.read(r.entries[0].uid)
            assert raw == _pcm(np.r_[first,gap,audio]) and len(raw)==len(clean)
            assert raw != clean
            assert clean[:len(final_pcm[3])] == final_pcm[3]
            second_start = ((len(first)+len(gap))//512-9)*512*2
            assert not any(clean[len(final_pcm[3]):second_start])
            assert clean[second_start:] == final_pcm[4][:len(clean)-second_start]
            print("No file on early release, 4 holds with 5 immediate writes, first packet and final request identical")
            grab(w,"recordings-home")
            w.recordings_button.click()
            d = r.dialog
            wait(lambda:d.audio is not None,"load most recent")
            assert d.audio == (raw,clean) and not d.player.starts
            starts = mic.starts
            c.begin("button")
            assert not c.session and mic.starts==starts
            d.play.click()
            assert d.player.starts == [(raw,0)]
            d.player.cursor = 32417
            d.tabs[1].click()
            assert d.player.playing and d.player.starts[-1] == (clean,32417)
            d.play.click()
            assert not d.player.playing and d.seek.value()==32417
            d.tabs[0].click()
            assert not d.player.playing and d.seek.value()==32417
            d.play.click()
            assert d.player.starts[-1]==(raw,32417)
            d.seek.setSliderDown(True)
            d.seek.setValue(78429)
            assert not d.player.playing
            d.seek.setSliderDown(False)
            assert d.player.starts[-1]==(raw,78429)
            d.tabs[1].click()
            d.play.click()
            grab(d, "recordings-compare")
            before = d.seek.value()
            size_before = r.archive.used
            d.tabs[2].click()
            assert d.pending is not None and not d.review.isEnabled()
            d.tabs[0].click()
            assert d.pending is None and d.trial is None
            d.tabs[2].click()
            wait(lambda:d.pending is None,"audition")
            assert d.track==2 and len(d.trial)==len(raw), d.tip.text()
            assert d.audio==(raw,clean) and d.seek.value()==before and not d.player.playing
            assert not c.memory.learning.reviews and len(writes)==len(final_pcm)==5
            assert mic.starts==starts and r.archive.used==size_before and d.review.isEnabled()
            grab(d,"retention/trial")
            d.play.click()
            assert d.player.starts[-1]==(d.trial,before)
            d.tabs[1].click()
            assert d.player.starts[-1]==(clean,before)
            d.play.click()
            assert r.archive.read(d.entry.uid)==(raw,clean)
            print("New processing is manual, cancellable, cursor-aligned and temporary, no ASR or training")
            d.back.click()
            assert not d.player.playing and d.seek.value()==78429-3*RATE
            d.play.click()
            d.back.click()
            assert d.player.playing and d.player.starts[-1]==(clean,0)
            qt.sendEvent(d,QEvent(QEvent.WindowDeactivate))
            assert not d.player.playing
            d.play.click()
            d.player.cursor = len(raw)//2
            d.tick()
            assert not d.player.playing
            d.play.click()
            assert d.player.playing and d.player.starts[-1]==(clean,0)
            d.rows.setCurrentRow(3)
            d.rows.setCurrentRow(2)
            d.rows.setCurrentRow(1)
            assert not d.player.playing
            wait(lambda:d.audio is not None, "rapid selection")
            assert d.audio[0] == _pcm(audio) and d.entry == r.entries[1] and d.seek.value()==0
            assert d.track==1 and d.trial is None
            d.tabs[2].click()
            d.rows.setCurrentRow(0)
            d.rows.setCurrentRow(1)
            wait(lambda:d.audio is not None,"cancel unfinished audition on row change")
            assert d.trial is None and d.track==1 and d.pending is None
            print("Paused and active A/B, exact cursor, drag/resume, finish, deactivation and stale selection OK")
            from review_ui import Review
            assert not c.memory.learning.reviews
            c.personalize("configure",({"accent":True},))
            dialog = Review(d)
            dialog.show()
            assert not dialog.save.isEnabled() and dialog.version.currentIndex()==1
            dialog.play.click()
            assert d.player.playing
            dialog.version.setCurrentIndex(0)
            assert not d.player.playing
            dialog.agree.click()
            dialog.text.setPlainText("检查一下麦克风的音量。")
            assert not dialog.save.isEnabled() and not c.memory.learning.reviews
            dialog.agree.click()
            assert dialog.save.isEnabled()
            grab(dialog,"retention/review")
            dialog.reject()
            assert not c.memory.learning.reviews
            dialog.deleteLater()
            dialog = Review(d)
            dialog.show()
            dialog.hi.setValue(2.90)
            assert not dialog.text.toPlainText()
            dialog.text.setPlainText("检查一下麦克风的声音。")
            dialog.agree.click()
            dialog.save.click()
            wait(lambda:not dialog.isVisible() or not dialog.busy,"reviewing")
            assert not dialog.isVisible(),dialog.status.text()
            learned = app.Memory(c.memory.path).learning
            assert learned.trained(d.entry.uid)==1 and learned.reviews[0].track==1
            assert learned.head.count>0
            dialog.deleteLater()
            dialog = Review(d)
            dialog.show()
            confirm(dialog.undo,True)
            assert not dialog.isVisible() and not c.memory.learning.reviews
            assert not app.Memory(c.memory.path).learning.reviews
            assert not app.Memory(c.memory.path).learning.head
            dialog.deleteLater()
            c.personalize("configure",({"accent":False},))
            assert not faults,faults
            print("Review consent, edit invalidation, range, local fit, encrypted reload and undo OK")
            confirm(d.remove,False)
            assert len(r.entries)==4
            removed = d.entry.uid
            confirm(d.remove,True)
            wait(lambda:len(r.entries)==3 and d.audio is not None, "single delete")
            assert removed not in [e.uid for e in r.entries] and len(c.memory.history)==4
            d.play.click()
            playing = d.player
            r.interrupt()
            assert not playing.playing and not r.dialog
            w._go(3)
            scroll=w.pages.widget(3).findChild(QScrollArea)
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            grab(w,"recordings-settings")
            w.save_recordings.click()
            assert not app.Memory(c.memory.path).settings["recordings"]
            c.begin("button")
            assert c.session.take is None
            mic.feed(audio)
            c.stop()
            wait(lambda:not c.jobs,"disabled")
            assert len(c.memory.history)==5 and len(r.entries)==3
            w.save_recordings.click()
            c.clear_history()
            assert not c.memory.history and len(r.entries)==3
            c.begin("button")
            mic.feed(gap)
            c.stop()
            wait(lambda:len(r.entries)==4 and not c.jobs,"rejected")
            w.tray_recordings.trigger()
            d = r.dialog
            wait(lambda:d.audio is not None, "tray open")
            d.tabs[1].click()
            assert not d.entry.kept and "静音" in d.tip.text()
            assert not any(d.audio[1]) and not d.player.starts
            confirm(d.clear,True)
            wait(lambda: not r.entries and not d.rows.count(),"clear")
            assert not list((Path(home)/"recordings").iterdir())
            assert d.audio is None and not d.play.isEnabled()
            d.reject()
            assert not r.dialog and not faults, faults
            assert mic.starts == mic.stops
            print("Cancel/delete/clear, tray, shutdown interruption, independent switches, all-silent rejection OK")
        finally:
            c.shutdown()
            w.island.hide()
            w.hide()
            qt.processEvents()
    if "--silent-output" in sys.argv:
        native_silence()


if __name__=="__main__":
    run()
