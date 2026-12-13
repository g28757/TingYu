"""Opt-in local speaker enrollment, separate from dictation and automatic learning."""
from __future__ import annotations

import logging
import threading
import time
import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, QEvent, Signal
from PySide6.QtWidgets import QApplication

import ui
from isolation import MODES
from voiceprint import VoiceStore, enroll, combine, verify, MAX_TAKES, MAX_SECONDS, TEST_SECONDS, RATE


PASSAGES = (
    ("日常语速", "今天下午如果天气不错，我们就到淮河边走一走。回来的路上，顺便买点水果和牛奶。你到家以后给我发条消息，我看一下明天的日程，再告诉你几点出发。"),
    ("轻声说话", "现在屋里比较安静，我把声音稍微放轻一点，还是像平时一样说。桌上那本蓝色封面的书，你看完了就放在窗边吧。等我忙完手里的事情，咱们再一起吃晚饭。"),
    ("短句和问句", "能听见吗？好，等一下。现在几点了？帮我打开电脑，查一下明天的天气。这个地方要改一下，前面保留，后面那句删掉。对，就是这样。准备好了，我们就开始吧。"),
    ("中英文混说", "我在 Windows 上打开了浏览器，准备试一试新的 AI 模型。先用 Python 跑一遍测试，再看看 CPU 和 GPU 的占用。如果效果还不错，就把结果整理成一份简短的报告。"),
    ("家乡口音", "我家在安徽蚌埠，小时候常跟家里人去河边散步。赶上周末，大家在一块儿聊聊天，吃碗热乎的面。你要是有空就早点过来，到了路口给我打个电话，我去接你。"),
    ("自然连读", "明天上午九点半开会，十点四十五分左右结束。开会之前我得再确认一下，昨天改好的文件是不是已经发出去了。如果还有哪一页需要调整，麻烦跟我说一声，我赶在出发前改完。"),
)


class VoiceSheet(ui.Sheet):
    interrupted = Signal()

    def __init__(self, parent, existing, reference=None):
        super().__init__(parent, "管理我的声音" if existing else "录入我的声音")
        self.setFixedWidth(586)
        self.body.setContentsMargins(22, 18, 22, 18)
        self.body.setSpacing(9)
        self.setStyleSheet(ui.STYLE)
        self.existing = existing
        self.saved = reference
        self.replace = existing and reference is None
        self.result_voice = None
        self.pending = []
        self.page = len(reference.takes) % len(PASSAGES) if reference else 0
        intro = ui.label("建议分 3 次录入，每次自然说 20 到 30 秒。把领夹麦放在常用位置，在安静处朗读或自由说话，不用逐字照读。")
        intro.setWordWrap(True)
        self.body.addWidget(intro)
        top = ui.box(None, True, gap=5)
        self.body.addLayout(top)
        self.count = ui.label("", "section")
        top.addWidget(self.count)
        self.duration = ui.label("", "sub")
        top.addWidget(self.duration)
        top.addStretch()
        self.undo = ui.button("撤销上次", "quiet", callback=self.undo_last)
        top.addWidget(self.undo)
        self.replace_btn = ui.button("重新建档", "quiet", callback=self.toggle_replace)
        self.replace_btn.setVisible(reference is not None)
        top.addWidget(self.replace_btn)
        ticks = ui.box(None, True, gap=5)
        self.body.addLayout(ticks)
        self.ticks = []
        for _ in range(MAX_TAKES):
            tick = ui.label("")
            tick.setFixedHeight(4)
            ticks.addWidget(tick, 1)
            self.ticks.append(tick)
        sample = ui.card(self.body, margin=(17, 10, 17, 12))
        sample.setSpacing(5)
        line = ui.box(None, True)
        sample.addLayout(line)
        self.prompt = ui.label("", "section")
        line.addWidget(self.prompt, 1)
        self.next = ui.button("换一段", "quiet", "refresh", ui.BLUE, self.advance)
        line.addWidget(self.next)
        self.phrase = ui.label("")
        self.phrase.setStyleSheet("font-size:17px;")
        self.phrase.setWordWrap(True)
        self.phrase.setMinimumHeight(86)
        sample.addWidget(self.phrase)
        self.device = ui.label(parent.devices.currentText(), "sub")
        self.device.setWordWrap(True)
        self.device.setAlignment(Qt.AlignCenter)
        sample.addWidget(self.device)
        self.wave = ui.Wave()
        self.wave.setFixedHeight(52)
        sample.addWidget(self.wave)
        self.hold = ui.HoldButton()
        self.hold.setAutoDefault(False)
        self.hold.setIcon(ui.icon("mic", "white"))
        self.hold.setToolTip("按住，等到「可以说话」后朗读，松开检查声音。每次最多 45 秒")
        self.hold.setAccessibleName("按住录入我的声音")
        controls = ui.box(None, True, gap=8)
        sample.addLayout(controls)
        controls.addWidget(self.hold, 1)
        self.try_voice = ui.HoldButton()
        self.try_voice.setObjectName("soft")
        self.try_voice.setAccessibleName("按住试说，不保存")
        self.try_voice.setToolTip("按住试说一句，松开检查声音匹配。最长 8 秒，不转写，不保存")
        controls.addWidget(self.try_voice, 1)
        self.status = ui.label("", "sub")
        self.status.setAlignment(Qt.AlignCenter)
        self.status.setWordWrap(True)
        sample.addWidget(self.status)
        privacy = ui.label("声音档案仅在本机加密保存声纹和参考声谱。录入和试说都不保存录音，试说不会修改档案。", "sub")
        privacy.setWordWrap(True)
        self.body.addWidget(privacy)
        actions = ui.box(None, True, gap=8)
        self.remove = ui.button("删除档案", "quiet", callback=self.confirm_delete)
        actions.addWidget(self.remove)
        self.remove.setVisible(existing)
        actions.addStretch()
        actions.addWidget(ui.button("取消", "soft", callback=self.reject))
        self.save = ui.button("保存并开启只听我", "main", callback=self.confirm_save)
        self.save.setAutoDefault(False)
        actions.addWidget(self.save)
        self.body.addLayout(actions)
        self.show_prompt()
        if self.replace:
            self.state("原档案无法读取。可重新录入，保存前原档案保持不变。")
        elif existing:
            self.state("已有样本会保留，可以继续补录" if len(reference.takes)<MAX_TAKES else "样本已满，可选择重新建档")
        else:
            self.state("按住后等「可以说话」出现再开口，松开检查声音")

    @property
    def current(self):
        return self.result_voice or (None if self.replace else self.saved)

    @property
    def total(self):
        return len(self.current.takes) if self.current else 0

    def show_prompt(self):
        name, text = PASSAGES[self.page]
        self.prompt.setText(f"示例 {self.page+1}  ·  {name}")
        self.phrase.setText(text)

    def advance(self):
        self.page = (self.page + 1) % len(PASSAGES)
        self.show_prompt()

    def add(self, value):
        self.pending.append((value, self.page))
        self.result_voice = value
        self.advance()
        if self.total == MAX_TAKES:
            self.state("已录满 6 份样本，请点击保存")
        elif self.total >= 3:
            self.state("样本已通过，可以保存，也可以继续补录")
        else:
            self.state(f"样本已通过，再录 {3-self.total} 份可覆盖更多说话方式，也可以现在保存")

    def undo_last(self):
        _, self.page = self.pending.pop()
        self.result_voice = self.pending[-1][0] if self.pending else None
        self.show_prompt()
        self.state("已撤销上次录入，原有档案未改动")

    def toggle_replace(self):
        self.replace = not self.replace
        self.page = self.total % len(PASSAGES)
        self.show_prompt()
        self.state("保存时才会替换原有档案" if self.replace else "已恢复补录，原有样本会保留")

    def confirm_save(self):
        if self.replace:
            ask = ui.Sheet(self, "替换原有声音档案？")
            ask.body.addWidget(ui.label("将仅保留这次重新录入的样本。此操作无法撤销。"))
            ask.actions("替换档案", danger=True)
            agreed = ask.exec()
            ask.deleteLater()
            if not agreed:
                return
        self.accept()

    def confirm_delete(self):
        ask = ui.Sheet(self, "删除声音档案？")
        ask.body.addWidget(ui.label("将删除所有声音样本。再次使用「只听我」时需要重新录入。"))
        ask.actions("删除", danger=True)
        if ask.exec():
            self.done(2)
        ask.deleteLater()

    def event(self, event):
        if event.type() in (QEvent.WindowDeactivate, QEvent.Hide):
            self.interrupted.emit()
        return super().event(event)

    def state(self, message, recording=False, busy=False, testing=False):
        idle = not recording and not busy
        full = self.total >= MAX_TAKES
        self.wave.animate(recording)
        self.hold.setEnabled(not busy and not full and not testing)
        self.hold.setText(" 松开检查" if recording and not testing else " 样本已满" if full else " 按住补录" if self.total else " 按住录入")
        self.try_voice.setEnabled(self.total > 0 and not busy and (idle or testing))
        self.try_voice.setText("松开检查" if testing and recording else "按住试说")
        self.status.setText(message)
        self.remove.setEnabled(idle)
        self.next.setEnabled(idle and not full)
        self.undo.setVisible(bool(self.pending))
        self.undo.setEnabled(idle)
        self.replace_btn.setText("返回补录" if self.replace else "重新建档")
        self.replace_btn.setEnabled(idle and not self.pending)
        self.count.setText(f"声音样本  {self.total} / {MAX_TAKES}")
        seconds = self.current.seconds if self.current else 0.
        includes_old = bool(self.current and any(t.seconds == 0 for t in self.current.takes))
        duration = ("新增" if includes_old else "有效人声") + f" {seconds:.1f} 秒" if seconds else ""
        if self.pending:
            duration += f"  ·  待保存 {len(self.pending)} 份"
        self.duration.setText(duration)
        for i, tick in enumerate(self.ticks):
            color = "#dedede" if i>=self.total else ui.BLUE if i>=self.total-len(self.pending) else "#16845c"
            tick.setStyleSheet(f"background:{color};border-radius:2px;")
        self.save.setEnabled(self.result_voice is not None and idle)
        self.save.setText("替换并开启只听我" if self.replace else "保存并开启只听我")


class VoiceSetup(QObject):
    failed = Signal(int, str)
    evaluated = Signal(int, object, str)

    def __init__(self, controller, path):
        super().__init__(controller)
        self.owner = controller
        self.store = VoiceStore(path)
        self.dialog = None
        self.recording = self.busy = False
        self.testing = False
        self.serial = 0
        self.frames = []
        self.timer = QTimer(self, interval=80)
        self.timer.timeout.connect(self.tick)
        self.failed.connect(self.fail, Qt.QueuedConnection)
        self.evaluated.connect(self.ready, Qt.QueuedConnection)
        controller.window.voice_requested.connect(self.choose)
        self.refresh()

    def refresh(self):
        c = self.owner
        w = c.window
        mode = c.memory.learning.cfg["voice"]
        w.manage_voice.setText("管理我的声音" if self.store.exists else "录入我的声音")
        w.voice_mode.setCurrentIndex(w.voice_mode.findData(mode))
        w._voice_state()

    def choose(self, key):
        c = self.owner
        self.refresh()
        if c.jobs or c.practice.dialog or self.dialog or QApplication.activeModalWidget():
            return
        if key == "manage" or (key == "mine" and not self.store.exists):
            self.open()
        elif key in MODES:
            c.personalize("configure", ({"voice": key},))
        self.refresh()

    def open(self):
        c = self.owner
        c.window.reveal()
        existing, reference = self.store.exists, None
        if existing:
            try:
                reference = self.store.load()
            except Exception as exc:
                logging.warning("Voice profile unavailable: %s", type(exc).__name__)
        view = self.dialog = VoiceSheet(c.window, existing, reference)
        view.hold.started.connect(self.start)
        view.hold.ended.connect(self.end)
        view.try_voice.started.connect(lambda: self.start(testing=True))
        view.try_voice.ended.connect(self.end)
        view.interrupted.connect(self.interrupt)
        try:
            result = view.exec()
            if result == 2:
                if c.memory.learning.cfg["voice"] == "mine":
                    c.personalize("configure", ({"voice": "near"},))
                    if c.memory.learning.cfg["voice"] == "mine":
                        return
                if c.save(self.store.delete):
                    c.window.notify("已删除本机声音档案")
            elif result == 1 and view.result_voice is not None and c.save(self.store.save, view.result_voice):
                c.personalize("configure", ({"voice": "mine"},))
                if c.memory.learning.cfg["voice"] == "mine":
                    c.window.notify(f"已启用只听我，{view.total} 份声音样本已加密保存")
        finally:
            self.abort()
            self.dialog = None
            view.result_voice = None
            view.saved = None
            view.pending.clear()
            view.deleteLater()

    def start(self, testing=False):
        c, view = self.owner, self.dialog
        if (not view or self.recording or self.busy or c.jobs or c.practice.dialog
                or (testing and not view.total) or (not testing and view.total >= MAX_TAKES)
                or QApplication.activeModalWidget() is not view):
            return
        self.testing = testing
        self.limit = TEST_SECONDS if testing else MAX_SECONDS
        self.serial += 1
        number = self.serial
        frames = self.frames = []
        self.captured = 0

        def capture(chunk):
            # The portaudio buffer has already been copied by Microphone.
            remaining = self.limit * RATE - self.captured
            if number == self.serial and remaining > 0:
                samples = chunk[:remaining]
                frames.append(samples)
                self.captured += len(samples)

        try:
            c.mic.start(c.memory.settings["device"], capture, lambda msg: self.failed.emit(number, msg))
        except Exception as exc:
            self.frames = []
            c.input_watcher.request()
            view.state(str(exc))
            return
        self.recording = True
        name = getattr(c.mic, "active_name", "")
        if isinstance(name, str) and name:
            view.device.setText(name)
        self.started = time.monotonic()
        self.timer.start()
        c.input_watcher.request()
        view.state("麦克风启动中，请保持按住…", recording=True, testing=testing)
        view.wave.animate(False)

    def tick(self):
        if not self.recording:
            return
        if not self.frames:
            if time.monotonic() - self.started > 6:
                self.fail(self.serial, "未收到麦克风数据，请检查设备连接")
            return
        if not self.dialog.wave.timer.isActive():
            self.started = time.monotonic()
            self.dialog.wave.animate(True)
            name = getattr(self.owner.mic, "active_name", "")
            if isinstance(name, str) and name:
                self.dialog.device.setText(name)
        # Retain the time limit if the driver stalls after its first callback.
        elapsed = max(time.monotonic() - self.started, self.captured / RATE)
        if elapsed >= self.limit:
            self.end()
            return
        if self.frames:
            self.dialog.wave.level = min(1., float(np.std(self.frames[-1])) * 14.)
        self.dialog.status.setText(f"可以说话了  ·  {elapsed:.1f} 秒   /   {self.limit} 秒")

    def end(self):
        if not self.recording:
            return
        self.recording = False
        self.timer.stop()
        self.owner.mic.stop()
        frames, self.frames = self.frames, []
        if not frames:
            self.dialog.state("麦克风还没就绪，按住并等「可以说话」出现后再开口")
            return
        if getattr(self.owner.mic, "overflowed", False) is True:
            self.dialog.state("麦克风丢失了部分声音，请重新录入")
            return
        self.busy = True
        testing = self.testing
        self.dialog.state("正在本机检查匹配情况…" if testing else "正在本机检查声音…", busy=True)
        number = self.serial
        previous = self.dialog.current

        def analyze():
            value, message = None, ""
            try:
                audio = np.concatenate(frames)
                if testing:
                    message = verify(previous, audio)
                else:
                    value = enroll(audio)
                    if previous is not None:
                        value = combine([previous, value])
            except ValueError as exc:
                value = None
                message = str(exc)
            except Exception as exc:
                value = None
                logging.warning("Enrollment failed: %s", type(exc).__name__)
                message = "无法检查声音，请检查人声筛选模型"
            finally:
                frames.clear()
            try:
                self.evaluated.emit(number, value, message)
            except RuntimeError:
                pass  # The application has exited.

        threading.Thread(target=analyze, daemon=True).start()

    def ready(self, number, value, message):
        if number == self.serial and self.dialog and self.busy:
            self.busy = False
            if value is not None:
                self.dialog.add(value)
            else:
                self.dialog.state(message)

    def fail(self, number, message):
        if number == self.serial and self.dialog:
            self.abort()
            self.dialog.state(message)
            self.owner.input_watcher.request()

    def interrupt(self):
        if self.dialog and (self.recording or self.busy):
            self.abort()
            self.dialog.state("已中断录入，请重新按住按钮")

    def abort(self):
        self.serial += 1
        self.timer.stop()
        if self.recording:
            self.recording = False
            self.owner.mic.stop()
        self.frames = []
        self.busy = False
