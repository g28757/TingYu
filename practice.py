"""Bounded on-demand phrase capture. Shares the model workers but never the delivery queue."""
from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QTimer, Signal, Qt
from PySide6.QtWidgets import QApplication

from dialect_ui import PracticeSheet
from learning import Trace
from personal import Plan
from reading import Book
from reading_ui import ReadingSheet
from stream import Session


@dataclass(frozen=True)
class Comparison(Trace):
    before: str = ""
    after: str = ""


class CheckPlan(Plan):
    """One unbiased decode, two post-processing passes on the worker. No reference input."""
    def __init__(self, rules, state):
        super().__init__({}, state, practice=True)
        self.before = Plan(rules, replace(state, book=Book()))
        self.after = Plan(rules, state)

    def process(self, raw, samples=None, ticks=()):
        trace = super().process(raw, samples, ticks)
        base = self.before.render(trace.text, trace.sound).text
        learned = self.after.render(trace.text, trace.sound).text
        return Comparison(trace.text, sound=trace.sound, before=base, after=learned)


class Practice(QObject):
    draft = Signal(int, str)
    segment = Signal(int, object)
    finished = Signal(int, str, bool)
    failed = Signal(int, str)
    input_ready = Signal(int)

    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self.dialog = self.session = self.source = None
        self.serial = 0
        self.traces = []
        self.timeout = QTimer(self, interval=8000, singleShot=True)
        self.timeout.timeout.connect(self._timeout)
        self.input_ready.connect(self.listening, Qt.QueuedConnection)
        self.draft.connect(self.preview, Qt.QueuedConnection)
        self.segment.connect(self.store, Qt.QueuedConnection)
        self.finished.connect(self.done, Qt.QueuedConnection)
        self.failed.connect(self.error, Qt.QueuedConnection)

    def open(self):
        self._open(False)

    def open_reading(self):
        self._open(True)

    def commit(self, action, value):
        c = self.controller
        if self.session or not c.save(c.memory.update_learning, action, value):
            return None
        c.window.set_learning(c.memory.learning, c.active_app)
        return c.memory.learning

    def _open(self, guided):
        c = self.controller
        if self.dialog or c.voice.dialog or QApplication.activeModalWidget():
            return
        if not guided and not c.memory.learning.region:
            return
        if c.jobs:
            c.window.notify("请等当前听写结束后再练习")
            return
        args = (c.window, c.memory.learning, c.memory.settings["hotkey"])
        if guided:
            if not c.window.isVisible() or c.window.isMinimized():
                c.window.reveal()
            view = ReadingSheet(*args, self.commit)
        else:
            view = PracticeSheet(*args)
        self.dialog = view
        view.hold.started.connect(lambda: self.start("button"))
        view.hold.ended.connect(lambda: self.end("button"))
        view.interrupted.connect(self.abort)
        try:
            if view.exec() and not guided and c.save(c.memory.update_learning, "learn", view.value):
                c.window.set_learning(c.memory.learning, c.active_app)
                c.window.notify("已学习这组写法和发音" if view.value.sound else "已学习这组方言写法")
        finally:
            self.abort()
            self.dialog = None
            if guided:
                view.discard()
            else:
                view.trace = None
            view.deleteLater()

    def start(self, source):
        c, view = self.controller, self.dialog
        if not view or self.session or c.jobs or QApplication.activeModalWidget() is not view:
            return
        if source == "hotkey" and not view.isActiveWindow():
            return
        if isinstance(view, ReadingSheet):
            view.discard()
        if not c.ready:
            view.ready("本地引擎还在准备，请稍后再试。")
            return
        if view.state.cfg["voice"] == "mine" and not c.voice.store.exists:
            view.ready("已开启「只听我」，请先在设置中录入你的声音。")
            return
        self.serial += 1
        number = self.serial
        self.traces.clear()
        plan = (CheckPlan(c.memory.rules, view.state) if isinstance(view, ReadingSheet) and view.checking
                else Plan({}, view.state, practice=True))

        def failure(message):
            self.failed.emit(number, message)

        job = Session(c.backend.vad, c.backend.process, "",
                      lambda text: self.draft.emit(number, text),
                      lambda text, failed: self.finished.emit(number, text, failed),
                      lambda _: None, failure, model=c.selected_model(), plan=plan, voice_store=c.voice.store,
                      segment=lambda value: self.segment.emit(number, value))
        try:
            job.open_input(c.mic, c.memory.settings["device"], lambda: self.input_ready.emit(number))
        except Exception as exc:
            c.input_watcher.request()
            view.ready(str(exc))
            return
        c.input_watcher.request()
        self.source = source
        self.session = job
        view.recording(opening=True)
        job.start(c.workers)
        self.timeout.start(6000)
        if source == "hotkey" and not c.hotkey.held():
            self.end(source)

    def listening(self, number):
        if self.source and self.dialog and self.serial == number:
            self.dialog.recording()
            self.timeout.start(15000 if isinstance(self.dialog, ReadingSheet) else 8000)

    def _timeout(self):
        if self.session and not self.session.received:
            self.error(self.serial, "未收到麦克风数据，请检查设备连接。")
        else:
            self.end()

    def end(self, source=None):
        if not self.source or (source and source != self.source):
            return
        self.source = None
        self.timeout.stop()
        self.controller.mic.stop()
        if not self.session.received:
            self.abort()
            self.dialog.ready("麦克风还没就绪，按住并等「可以说话」出现后再开口。")
            return
        self.session.stop()
        self.dialog.waiting()

    def abort(self):
        self.timeout.stop()
        if self.source:
            self.source = None
            self.controller.mic.stop()
        if self.session:
            self.session.cancel()
            self.session = None
            if self.dialog:
                self.dialog.heard.clear()
                self.dialog.ready("这次练习已取消，请按住重试。")
        self.traces.clear()

    def preview(self, number, text):
        if self.session and number == self.serial:
            self.dialog.heard.setText(text)

    def store(self, number, trace):
        if self.session and number == self.serial and isinstance(trace, Trace):
            self.traces.append(trace)

    def error(self, number, message):
        if self.session and number == self.serial:
            self.abort()
            self.dialog.ready(message)

    def done(self, number, text, failed):
        if not self.session or number != self.serial:
            return
        hint = self.session.match_hint
        self.end()
        self.session = None
        if failed or not text.strip():
            self.dialog.heard.clear()
            self.dialog.ready("本地识别未完成，请稍后再读一次。" if failed else hint or "没有听清，请按住重试。")
        elif isinstance(self.dialog, ReadingSheet):
            self.dialog.display(text, tuple(self.traces))
        else:
            one = self.traces[0] if len(self.traces) == 1 and self.traces[0].text == text else None
            self.dialog.display(text, one)
        self.traces.clear()
