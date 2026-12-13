"""WinUI-style comparison of the most recent dictation holds. No microphone access."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import logging
import threading

import numpy as np
from PySide6.QtCore import QEvent, QObject, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QDialog, QListWidget, QListWidgetItem,
                               QPushButton, QSizePolicy, QSlider, QWidget)

import ui
from playback import Player
from recordings import Archive, PAGE_SIZE, RATE, audition

MODES = {"auto": "智能增强", "strong": "强降噪", "off": "原声模式", "near": "近讲优先", "mine": "只听我"}


def clock(samples):
    seconds = samples // RATE
    return f"{seconds // 60:02}:{seconds % 60:02}"


def timestamp(entry):
    dt = datetime.fromtimestamp(entry.created)
    day = "今天" if dt.date() == datetime.now().date() else dt.strftime("%m 月 %d 日")
    return day + dt.strftime("  %H:%M:%S")


def envelopes(tracks):
    # Share a scale so switching between tracks shows the actual level change.
    curves = []
    for track in tracks:
        data = np.frombuffer(track, "<i2")
        bins = np.linspace(0, len(data), min(len(data), 144), endpoint=False, dtype=np.int64)
        peaks = np.maximum(np.maximum.reduceat(data, bins), -np.minimum.reduceat(data, bins))
        curves.append(peaks)
    return (np.array(curves, dtype="f") / max(64, np.max(curves))) ** .65


class Timeline(QSlider):
    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.levels = ()
        self.setAccessibleName("录音进度")
        self.setToolTip("点击或拖动波形定位，方向键前后移动一秒")
        self.setFixedHeight(66)
        self.setCursor(Qt.PointingHandCursor)
        self.setSingleStep(RATE)
        self.setPageStep(RATE * 5)

    def _move(self, event):
        self.setValue(round((event.position().x() - 4) * self.maximum() / max(1, self.width() - 8)))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setSliderDown(True)
            self._move(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._move(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown() and event.button() == Qt.LeftButton:
            self._move(event)
            self.setSliderDown(False)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            width, height = self.width() - 8, self.height()
            levels = self.levels if len(self.levels) else [0] * 144
            step = width / len(levels)
            progress = width * self.value() / max(1, self.maximum())
            for i, level in enumerate(levels):
                x, h = step * (i + .5), max(2.5, float(level) * (height - 12))
                color = ui.BLUE if x < progress else ("#90b8d9" if level else "#cad6e0")
                p.setBrush(QColor(color))
                p.drawRoundedRect(QRectF(x + 2.8, (height - h) / 2, 2.4, h), 1.2, 1.2)
            if self.isEnabled():
                p.setBrush(QColor(ui.BLUE))
                p.drawRoundedRect(QRectF(progress + 3, 2, 2, height - 4), 1, 1)
                p.drawEllipse(QRectF(progress, 0, 8, 8))
                if self.hasFocus():
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QColor("#838383"))
                    p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 4, 4)


class Replay(QDialog):
    def __init__(self, owner):
        super().__init__(owner.controller.window)
        self.owner = owner
        self.setWindowTitle("听屿 · 录音回放")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(True)
        self.setMinimumSize(594, 478)
        self.resize(685, min(656, max(478, self.screen().availableGeometry().height()-90)))
        self.setStyleSheet(ui.STYLE + """
            QListWidget::item { padding:0; border-radius:5px; }
            QListWidget::item:selected { background:#ecf4fc; }
            QLabel#time { color:#434343; font-size:13px; }
            QLabel#count { color:#005ea6; background:#deecf8; padding:3px 9px; border-radius:10px; font-size:12px; }
        """)
        self.player = Player()
        self.audio = self.curves = self.entry = None
        self.trial = self.pending = None
        self.trial_kept = 0
        self.track = 0
        self.resume = False
        self.timer = QTimer(self, interval=35)
        self.timer.timeout.connect(self.tick)
        body = ui.box(self, margin=(22, 16, 22, 16), gap=11)
        title = ui.box(None, True, gap=10)
        body.addLayout(title)
        title.addWidget(ui.label("录音回放", "title"))
        self.count = ui.label("", "count")
        title.addWidget(self.count)
        title.addStretch()
        self.clear = ui.button("清空录音", "quiet", "delete", ui.MUTED, lambda: self.confirm(True))
        title.addWidget(self.clear)
        panel = ui.card(body, margin=(16, 12, 16, 12))
        panel.setSpacing(6)
        top = ui.box(None, True, gap=3)
        panel.addLayout(top)
        self.tabs = []
        for i, name in enumerate(("麦克风原声", "识别用音频", "重新处理")):
            tab = ui.button(name, "tab", callback=lambda n=i: self.switch(n))
            tab.setCheckable(True)
            self.tabs.append(tab)
            top.addWidget(tab)
        self.tabs[0].setChecked(True)
        self.tabs[2].setToolTip("用新版算法和这条录音原来的筛选模式重新处理。仅供试听，不转写、不训练、不覆盖录音。")
        top.addStretch()
        self.mode = ui.label("", "sub")
        top.addWidget(self.mode)
        self.seek = Timeline()
        panel.addWidget(self.seek)
        self.seek.sliderPressed.connect(self.scrub)
        self.seek.sliderReleased.connect(self.release)
        self.seek.valueChanged.connect(self.moved)
        controls = ui.box(None, True, gap=10)
        panel.addLayout(controls)
        self.play = ui.button("播放", "main", "play", "white", self.toggle)
        controls.addWidget(self.play)
        self.back = ui.button("退回 3 秒", "soft", callback=self.rewind)
        self.back.setToolTip("回退 3 秒，方便切换版本后对比同一句话")
        controls.addWidget(self.back)
        self.elapsed = ui.label("00:00  /  00:00", "time")
        controls.addWidget(self.elapsed)
        controls.addStretch()
        self.review = ui.button("核对并训练", "soft", callback=self.review_recording)
        controls.addWidget(self.review)
        self.remove = ui.button("删除这条", "quiet", "delete", ui.MUTED, lambda: self.confirm(False))
        controls.addWidget(self.remove)
        self.tip = ui.label("", "sub")
        self.tip.setWordWrap(True)
        panel.addWidget(self.tip)
        below = ui.card(body, stretch=1, margin=8)
        pages = ui.box(None,True,gap=8)
        below.addLayout(pages)
        self.usage = ui.label("", "sub")
        pages.addWidget(self.usage,1)
        self.prev = ui.button("上一页","quiet",callback=lambda:self.change_page(-1))
        self.next = ui.button("下一页","quiet",callback=lambda:self.change_page(1))
        self.page_label = ui.label("","sub")
        for button in (self.prev,self.page_label,self.next):
            pages.addWidget(button)
        self.rows = QListWidget()
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.rows.setAccessibleName("本机录音")
        self.rows.setSpacing(1)
        self.rows.setCursor(Qt.PointingHandCursor)
        self.rows.currentRowChanged.connect(self.pick)
        below.addWidget(self.rows)
        self.no_data = ui.label("正在读取录音…")
        self.no_data.setAlignment(Qt.AlignCenter)
        self.no_data.setWordWrap(True)
        below.addWidget(self.no_data)
        footer = ui.box(None, True, gap=8)
        body.addLayout(footer)
        footer.addWidget(ui.mark("shield", ui.BLUE, 16))
        self.privacy = ui.label("", "sub")
        self.privacy.setWordWrap(True)
        footer.addWidget(self.privacy, 1)
        footer.addWidget(ui.button("完成", "soft", callback=self.accept))
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.rows.setFocus()
        self.discard()
        self.clear.setEnabled(False)

    def populate(self, entries, broken):
        memory = self.owner.controller.memory
        labels = dict(zip(memory.history_ids, memory.history))
        current = self.rows.currentRow()
        self.discard()
        self.entries = entries
        count, used, page = self.owner.count, self.owner.used, self.owner.page
        self.count.setText(f"{count} 条")
        self.usage.setText((f"已用 {used/1e9:.2f} GB" if used>=1e9 else
                            f"已用 {used/1e6:.1f} MB") + "  /  10 GB")
        self.clear.setEnabled(bool(count))
        pages = max(1,(count+PAGE_SIZE-1)//PAGE_SIZE)
        self.page_label.setText(f"{page+1} / {pages}")
        self.prev.setEnabled(page>0)
        self.next.setEnabled(page+1<pages)
        for widget in (self.prev,self.next,self.page_label):
            widget.setVisible(pages>1)
        self.rows.setEnabled(True)
        with QSignalBlocker(self.rows):
            self.rows.clear()
            for entry in entries:
                stamp = timestamp(entry)
                text = " ".join(labels.get(entry.uid, "").split()) or (
                    "未检测到有效语音" if not entry.kept else "听写录音")
                if memory.learning.trained(entry.uid):
                    text = "已训练  ·  "+text
                duration = clock(entry.samples) if entry.samples >= RATE else "不足 1 秒"
                item = QListWidgetItem()
                item.setSizeHint(QSize(10, 43))
                item.setData(Qt.AccessibleTextRole, f"{stamp}  {text}  {duration}")
                self.rows.addItem(item)
                widget = QWidget()
                widget.setAttribute(Qt.WA_TransparentForMouseEvents)
                line = ui.box(widget, True, (12, 0, 12, 0), gap=12)
                when = ui.label(stamp, "time")
                when.setFixedWidth(138)
                line.addWidget(when)
                caption = ui.label(text)
                caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                caption.setText(caption.fontMetrics().elidedText(text, Qt.ElideRight, self.width()-316))
                line.addWidget(caption, 1)
                line.addWidget(ui.label(duration, "sub"))
                self.rows.setItemWidget(item, widget)
        self.rows.setVisible(bool(entries))
        self.no_data.setVisible(not entries)
        enabled = memory.settings["recordings"]
        self.no_data.setText("还没有录音\n完成一次听写后，可以在这里对比两版声音。" if enabled else
                             "已关闭录音保存\n可以在「设置 → 隐私与设备」中重新开启。")
        self.privacy.setText("两版合计最多 10 GB，存满后移除最旧录音。只有核对并确认的片段才用于训练。" if enabled else
                             "已停止保存新录音。你仍可以回放或删除已有录音。")
        if broken:
            self.privacy.setText(f"有 {broken} 条录音无法读取。清空录音时会一并删除。")
        if entries:
            self.rows.setCurrentRow(min(max(current, 0), len(entries)-1))
        else:
            self.tip.setText("播放时可随时切换版本，或拖动波形定位。")

    def change_page(self, direction):
        self.discard()
        self.rows.setEnabled(False)
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        self.owner.ticket += 1
        self.owner._submit("page",self.owner.page+direction)

    def review_recording(self):
        if self.audio is None or not self.entry:
            return
        self.pause()
        from review_ui import Review
        sheet = Review(self)
        sheet.exec()
        sheet.deleteLater()
        if self.isVisible():
            self.populate(self.entries,self.owner.broken)

    def pick(self, index):
        self.discard()
        if index >= 0:
            self.entry = self.entries[index]
            self.mode.setText(MODES[self.entry.mode])
            self.remove.setEnabled(True)
            self.tip.setText("正在读取录音…")
            self.owner.load(self.entry.uid)

    def loaded(self, data):
        self.audio, self.curves = data
        self.seek.setRange(0, self.entry.samples)
        self.seek.setEnabled(True)
        self.play.setEnabled(True)
        self.review.setEnabled(True)
        self.back.setEnabled(True)
        for tab in self.tabs:
            tab.setEnabled(True)
        self.switch(self.track)
        self.locate(0)

    def cancel_trial(self):
        if self.pending is not None:
            self.pending.set()
            self.pending = None
            self.owner.ticket += 1
            self.tabs[2].setEnabled(self.audio is not None)
            self.tabs[2].setText("重新处理")
            self.review.setEnabled(self.audio is not None)

    def processed(self, data, error):
        if self.pending is None or self.audio is None:
            return
        self.pending = None
        self.tabs[2].setEnabled(True)
        self.review.setEnabled(True)
        if error:
            self.tabs[2].setText("重新处理")
            self.tabs[2].setChecked(False)
            self.tabs[self.track].setChecked(True)
            self.tip.setText("请检查「管理我的声音」中的声音档案后重试。" if self.entry.mode=="mine" else error)
            return
        self.trial, self.trial_kept, self.curves = data
        self.tabs[2].setText("新版试听")
        self.switch(2)

    def switch(self, track):
        if not self.audio:
            return
        if track==2 and self.trial is None:
            if self.pending is not None:
                return
            self.pause()
            self.pending = threading.Event()
            self.tabs[2].setChecked(False)
            self.tabs[2].setEnabled(False)
            self.tabs[2].setText("处理中…")
            self.review.setEnabled(False)
            self.tip.setText("正在本机处理原声。切换版本或录音可取消，原文件不会改变。")
            self.owner.ticket += 1
            self.owner._submit("trial", self.audio, self.entry.mode,
                               self.owner.controller.voice.store, self.pending)
            return
        self.cancel_trial()
        restart = self.player.playing
        if restart:
            self.pause()
        self.track = track
        for i, tab in enumerate(self.tabs):
            tab.setChecked(i == track)
        self.seek.levels = self.curves[track]
        self.seek.update()
        self.hint()
        if restart and self.seek.value() < self.entry.samples:
            self.start()

    def hint(self):
        if self.pending is not None:
            return
        if self.track==2:
            if self.trial_kept:
                self.tip.setText("使用这条录音原来的模式重新处理，仅供本次试听。两版录音均保留原样。")
            else:
                self.tip.setText("新版没有筛选出可用人声。可切回麦克风原声对照。")
        elif not self.track:
            self.tip.setText("麦克风收到的声音。切换版本会保留播放位置。")
        elif not self.entry.kept:
            self.tip.setText("没有音频送去定稿，这一版全程静音。可切回原声检查。")
        else:
            self.tip.setText("送去定稿的声音。未送出的部分保留为静音，方便对照原声。")

    def locate(self, at):
        with QSignalBlocker(self.seek):
            self.seek.setValue(at)
        total = self.entry.samples if self.entry else 0
        if total and total < RATE:
            self.elapsed.setText(f"{at / RATE:.2f}  /  {total / RATE:.2f} 秒")
        else:
            self.elapsed.setText(f"{clock(at)}  /  {clock(total)}")

    def scrub(self):
        self.resume = self.player.playing
        self.pause()

    def rewind(self):
        restart = self.player.playing
        self.pause()
        self.locate(max(0, self.seek.value() - 3 * RATE))
        if restart:
            self.start()

    def moved(self, at):
        restart = self.player.playing
        if restart:
            self.pause()
        self.locate(at)
        if restart and at < self.entry.samples:
            self.start()

    def release(self):
        if self.resume and self.audio and self.seek.value() < self.entry.samples:
            self.start()
        self.resume = False

    def toggle(self):
        if self.player.playing:
            self.pause()
        elif self.audio:
            if self.seek.value() >= self.entry.samples:
                self.locate(0)
            self.start()

    def start(self):
        try:
            sound = self.trial if self.track==2 else self.audio[self.track]
            self.player.start(sound, self.seek.value())
        except (OSError, ValueError):
            self.tip.setText("无法播放，请检查扬声器或耳机后重试。")
            return
        self.hint()
        self.timer.start()
        self.play.setText(" 暂停")
        self.play.setIcon(ui.icon("pause", "white"))

    def tick(self):
        if not self.player.playing:
            return
        try:
            at = self.player.position()
        except OSError:
            self.pause()
            self.tip.setText("播放设备已断开，请重新连接后再试。")
            return
        self.locate(at)
        if at >= self.entry.samples:
            self.pause()

    def pause(self):
        self.timer.stop()
        if self.player.playing:
            try:
                self.locate(self.player.position())
            except OSError:
                pass
            self.player.stop()
        self.play.setText(" 播放")
        self.play.setIcon(ui.icon("play", "white"))

    def discard(self):
        self.pause()
        self.cancel_trial()
        self.trial = None
        self.trial_kept = 0
        if self.track==2:
            self.track = 1
        self.tabs[2].setText("重新处理")
        for i, tab in enumerate(self.tabs):
            tab.setChecked(i==self.track)
        self.entry = self.audio = self.curves = None
        self.resume = False
        self.seek.levels = ()
        self.seek.setRange(0, 0)
        self.seek.update()
        self.locate(0)
        self.mode.clear()
        for control in (self.seek, self.review, self.remove, self.play, self.back, *self.tabs):
            control.setEnabled(False)

    def confirm(self, all_entries):
        self.pause()
        ask = ui.Sheet(self, "清空所有录音？" if all_entries else "删除这条录音？")
        ask.body.addWidget(ui.label("两版录音都会删除，无法恢复。听写文字和已确认的发音特征会保留。"))
        ask.actions("清空录音" if all_entries else "删除", danger=True)
        agreed = ask.exec()
        ask.deleteLater()
        if not agreed or not self.isVisible():
            return
        key = None if all_entries else self.entry.uid
        self.discard()
        self.rows.setEnabled(False)
        self.clear.setEnabled(False)
        self.tip.setText("正在删除录音…")
        self.owner.remove(key)

    def event(self, event):
        if event.type() in (QEvent.WindowDeactivate, QEvent.Hide) and hasattr(self, "play"):
            self.resume = False
            self.pause()
        return super().event(event)


class Recordings(QObject):
    """Serialize archive changes. Qt alone owns widgets and the output device."""
    completed = Signal(str, int, object, str)

    def __init__(self, controller, directory):
        super().__init__(controller)
        self.controller = controller
        self.archive = Archive(directory)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="TingYu-recordings")
        self.dialog = None
        self.ticket = 0
        self.closed = False
        self.entries = []
        self.broken = 0
        self.count = self.used = self.page = 0
        self.completed.connect(self._result, Qt.QueuedConnection)
        self._submit("scan")

    def _submit(self, action, *args):
        if not self.closed:
            self.pool.submit(self._worker, action, self.ticket, args)

    def _worker(self, action, ticket, args):
        result, error = None, ""
        try:
            if action == "trial":
                tracks, mode, store, cancelled = args
                if ticket != self.ticket or cancelled.is_set():
                    return
                rendered = audition(tracks[0],mode,store,cancelled)
                if rendered is None or cancelled.is_set():
                    return
                pcm, kept = rendered
                result = pcm, kept, envelopes((*tracks,pcm))
            elif action == "load":
                if ticket != self.ticket:
                    return
                tracks = self.archive.read(*args)
                result = tracks, envelopes(tracks)
            else:
                if action == "scan":
                    self.archive.cleanup()
                elif action == "save":
                    self.archive.save(*args)
                elif action == "delete":
                    self.archive.delete(*args)
                elif action == "clear":
                    self.archive.clear()
                page = args[0] if action=="page" else (self.page if action=="delete" else 0)
                result = self.archive.page(page)
        except Exception as exc:
            logging.warning("Recording %s failed: %s", action, type(exc).__name__)
            error = {"load": "无法读取这条录音，可以删除后重新听写。",
                     "trial": "未能重新处理，原来的两版录音仍可播放。",
                     "scan": "无法读取录音列表，请检查本机文件权限。",
                     "page": "无法读取这一页录音，请稍后重试。",
                     "save": "未能保存本次录音，请检查磁盘空间或文件权限。",
                     "delete": "未能删除这条录音，请稍后重试。",
                     "clear": "部分录音未能删除，请稍后重试。"}[action]
            if action in ("clear", "delete"):
                try:
                    result = self.archive.page()
                except Exception:
                    pass
        if not self.closed and (action not in ("load","trial") or ticket == self.ticket):
            self.completed.emit(action, ticket, result, error)

    def _result(self, action, ticket, result, error):
        if self.closed:
            return
        if action == "trial":
            if self.dialog and ticket == self.ticket:
                self.dialog.processed(result, error)
            return
        if action == "load":
            if self.dialog and ticket == self.ticket:
                if error:
                    self.dialog.tip.setText(error)
                else:
                    self.dialog.loaded(result)
            return
        if result is not None:
            self.entries, self.broken, self.count, self.used, self.page = result
            count = self.count
            self.controller.window.recordings_button.setText(f" 录音回放 · {count}" if count else " 录音回放")
        if self.dialog:
            self.dialog.populate(self.entries, self.broken)
            if error:
                self.dialog.privacy.setText(error)
        elif error:
            self.controller.window.notify(error)

    def save(self, take, mode):
        self._submit("save", take, mode)

    def load(self, uid):
        self.ticket += 1
        self._submit("load", uid)

    def remove(self, uid):
        self.ticket += 1
        if uid:
            self._submit("delete", uid)
        else:
            self._submit("clear")

    def open(self):
        c = self.controller
        if self.dialog:
            c.window.reveal()
            return
        if self.closed or c.jobs or c.voice.dialog or c.practice.dialog or QApplication.activeModalWidget():
            return
        c.window.reveal()
        self.dialog = Replay(self)
        self.dialog.finished.connect(self._closed)
        self.dialog.show()
        self.dialog.populate(self.entries, self.broken)
        if self.page:
            self._submit("page",0)

    def _closed(self, _):
        self.ticket += 1
        if self.dialog:
            self.dialog.discard()
            self.dialog = None

    def interrupt(self):
        if self.dialog:
            for child in self.dialog.findChildren(QDialog):
                child.reject()
            self.dialog.reject()

    def shutdown(self):
        self.interrupt()
        self.closed = True
        self.pool.shutdown(wait=True)
