"""Explicit consent and correction of one in-memory playback interval."""
from __future__ import annotations
from PySide6.QtCore import Qt,QTimer,Signal
from PySide6.QtWidgets import QAbstractSpinBox,QCheckBox,QDialog,QDoubleSpinBox,QPlainTextEdit,QPushButton
import numpy as np

import ui
from accent import MAX_SAMPLES, verified
from engine import packet
from recordings import RATE


class Review(QDialog):
    complete = Signal(object, str, bool)

    def __init__(self, replay):
        super().__init__(replay)
        self.replay = replay
        self.c = c = replay.owner.controller
        self.player = replay.player
        self.entry = entry = replay.entry
        self.tracks = replay.audio
        self.busy = False
        self.setWindowTitle("听屿 · 核对并训练")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint,False)
        self.resize(595,505)
        self.setMinimumWidth(550)
        self.setStyleSheet(ui.STYLE + """
            QDoubleSpinBox { background: white; border:1px solid #d7d7d7; border-radius:5px;
                             padding:6px 4px; min-width:86px; }
            QPlainTextEdit { background:white; border:1px solid #d7d7d7; border-radius:6px; padding:8px; }
            QPlainTextEdit:focus { border-bottom:2px solid #0067c0; }
        """)
        self.timer = QTimer(self,interval=60)
        self.timer.timeout.connect(self.tick)
        self.complete.connect(self.result,Qt.QueuedConnection)
        outer = ui.box(self,margin=(22,17,22,19),gap=11)
        title = ui.box(None,True,gap=10)
        outer.addLayout(title)
        title.addWidget(ui.label("核对这一段","title"))
        title.addStretch()
        self.version = ui.Combo()
        self.version.addItems(["麦克风原声","识别用音频"])
        self.version.setAccessibleName("用于训练的版本")
        self.version.setCurrentIndex(1 if entry.kept else 0)
        title.addWidget(self.version)
        section = ui.card(outer,1,14)
        section.setSpacing(9)
        line = ui.box(None,True,gap=7)
        section.addLayout(line)
        self.lo,self.hi = QDoubleSpinBox(),QDoubleSpinBox()
        for spin,name in ((self.lo,"起点"),(self.hi,"终点")):
            spin.setRange(0,round(entry.samples/RATE+.00499,2))
            spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
            spin.setKeyboardTracking(False)
            spin.setToolTip("输入秒数，或用上下键微调 0.1 秒")
            spin.setSingleStep(.1)
            spin.setSuffix(" 秒")
            spin.setAccessibleName(name)
            line.addWidget(ui.label(name,"sub"))
            line.addWidget(spin)
        start = max(0,min(replay.seek.value(),entry.samples-MAX_SAMPLES))
        self.lo.setValue(start/RATE)
        self.hi.setValue(min(entry.samples,start+MAX_SAMPLES)/RATE)
        line.addStretch()
        self.play = ui.button("回听选段","soft",callback=self.toggle)
        line.addWidget(self.play)
        header = ui.box(None,True,gap=5)
        section.addLayout(header)
        header.addWidget(ui.label("按实际说法核对文字"))
        header.addStretch()
        self.redo = ui.button("重新识别选段","quiet",callback=lambda:self.submit(False))
        header.addWidget(self.redo)
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("正确文字")
        self.text.setPlaceholderText("仅填写这一段中自己说的话，可以中英混说。")
        self.text.setMinimumHeight(83)
        section.addWidget(self.text,1)
        previous = dict(zip(c.memory.history_ids,c.memory.history)).get(entry.uid,"")
        self.original = previous if entry.samples<=MAX_SAMPLES else ""
        self.text.setPlainText(self.original)
        self.agree = QCheckBox("我已核对文字，确认这段声音只有我本人")
        self.agree.setCursor(Qt.PointingHandCursor)
        section.addWidget(self.agree)
        self.status = ui.label("","sub")
        self.status.setWordWrap(True)
        section.addWidget(self.status)
        tip = ui.label("一次最多选 12 秒。训练只在本机进行，重叠选段会替换此前的样本。删除录音后，"
                       "已确认的发音特征仍会保留，可在「学习设置」中清除。","sub")
        tip.setWordWrap(True)
        outer.addWidget(tip)
        actions = ui.box(None,True,gap=8)
        outer.addLayout(actions)
        self.undo = ui.button("撤销这条的训练","quiet",callback=self.untrain)
        self.undo.setVisible(bool(c.memory.learning.trained(entry.uid)))
        actions.addWidget(self.undo)
        actions.addStretch()
        actions.addWidget(ui.button("取消","soft",callback=self.reject))
        self.save = ui.button("确认训练","main",callback=lambda:self.submit(True))
        actions.addWidget(self.save)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.agree.toggled.connect(self.refresh)
        self.text.textChanged.connect(lambda:self.reset(False))
        self.version.currentIndexChanged.connect(lambda:self.reset(False))
        for spin in (self.lo,self.hi):
            spin.valueChanged.connect(lambda:self.reset(True))
        self.finished.connect(self.close_review)
        self.refresh()

    def bounds(self):
        return round(self.lo.value()*RATE), min(self.entry.samples,round(self.hi.value()*RATE))

    def clip(self):
        lo,hi = self.bounds()
        return self.tracks[self.version.currentIndex()][2*lo:2*hi]

    def reset(self, period):
        self.stop()
        self.agree.setChecked(False)
        if period:
            self.original = ""
            self.text.clear()
        self.refresh()

    def refresh(self):
        start,end = self.bounds()
        valid = 3200<=end-start<=MAX_SAMPLES
        enabled = self.c.memory.learning.cfg["accent"]
        for w in (self.version,self.lo,self.hi,self.text,self.undo,self.agree):
            w.setEnabled(not self.busy)
        self.save.setEnabled(not self.busy and valid and enabled and self.agree.isChecked()
                             and bool(self.text.toPlainText().strip()))
        self.redo.setEnabled(valid and not self.busy)
        self.play.setEnabled(valid and not self.busy)
        self.status.setText("正在本机处理…" if self.busy else "请先在学习设置中打开「学习个人发音」。"
                            if not enabled else "请选择 0.2 到 12 秒的人声。" if not valid else
                            "原声可能包含旁人，请先回听并确认。" if not self.version.currentIndex()
                            else "如果识别用音频缺字，可以切换到麦克风原声。")

    def stop(self):
        self.timer.stop()
        self.player.stop()
        self.play.setText("回听选段")

    def toggle(self):
        if self.player.playing:
            self.stop()
            return
        try:
            self.player.start(self.clip(),0)
            self.play.setText("停止")
            self.timer.start()
        except (OSError,ValueError):
            self.status.setText("无法播放，请检查默认输出设备。")

    def tick(self):
        try:
            if self.player.position()>=self.bounds()[1]-self.bounds()[0]:
                self.stop()
        except OSError:
            self.stop()

    def submit(self, train):
        if self.busy or not (self.save if train else self.redo).isEnabled():
            return
        self.stop()
        self.busy = True
        self.refresh()
        audio = np.frombuffer(self.clip(),'<i2').astype('f')/32768
        self.replay.owner.pool.submit(self.work,train,self.entry.uid,self.bounds()[0],
                                      self.version.currentIndex(),audio,
                                      self.text.toPlainText().strip(),self.original)

    def work(self, train, uid, start, track, audio, text, original):
        value,error = None,""
        try:
            if train:
                try:
                    response = self.c.backend.process("preview",packet(audio))
                except Exception:
                    response = {}
                value = verified(uid,start,track,audio,text,original or response.get("text",""),
                                 response.get("ticks",()))
            else:
                result = self.c.backend.process("final",packet(audio,model="dual",adaptive=True))
                value = result.get("text","").strip()
                if not value:
                    error = "没有检测到清晰语音，请调整范围或手动填写。"
        except ValueError as exc:
            error = str(exc) if train else "识别失败，请尝试手动填写。"
        except Exception:
            error = "处理失败，请调整片段后重试。"
        try:
            self.complete.emit(value,error,train)
        except RuntimeError:
            pass  # The user closed the dialog. No profile change.

    def result(self, value, error, train):
        if not self.isVisible() or not self.busy:
            return
        self.busy = False
        self.refresh()
        if error:
            self.status.setText(error)
        elif train:
            if self.c.personalize("confirm_recording",(value,)):
                self.accept()
            else:
                self.status.setText("无法保存本机训练样本。")
        else:
            self.original = value
            self.text.setPlainText(value)
            self.agree.setChecked(False)

    def untrain(self):
        ask = ui.Sheet(self,"撤销这条录音的训练？")
        ask.body.addWidget(ui.label("会移除这条录音的全部训练样本，保留两版录音。"))
        ask.actions("撤销训练",True)
        if ask.exec() and self.c.personalize("untrain",(self.entry.uid,)):
            self.accept()
        ask.deleteLater()

    def close_review(self,_):
        self.stop()
        self.tracks = None
        self.busy = False
