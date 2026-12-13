"""Guided pronunciation practice. No training, delivery or storage on key release."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal, QEvent, QSignalBlocker
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QLineEdit, QProgressBar, QPushButton, QSizePolicy

from learning_ui import note
from reading import check_sentence, observe, target_hit
from reading_material import CARDS, CUSTOM, REVIEW, GROUPS, make_card
from stream import join_parts
from ui import BLUE, MUTED, HoldButton, Combo, Sheet, box, button, card, divider, icon, label, mark


class AddReading(Sheet):
    def __init__(self, parent, state):
        super().__init__(parent, "添加练习")
        self.book = state.book
        self.setFixedWidth(486)
        self.body.addWidget(note("写下你常用的字、术语、地名或短语。两个句子里都要完整写一次这个词，留空可自动生成。"))
        self.inputs = []
        words = {}
        for e in state.entries:
            if e.manual and e.times > e.misses and not e.dialect:
                try:
                    word = make_card(e.new).word
                except ValueError:
                    continue
                words[word] = words.get(word, 0) + e.manual
        self.suggestions = Combo()
        self.suggestions.setAccessibleName("从手动纠错中选词")
        self.suggestions.addItem("从手动纠错中选词（可选）")
        self.suggestions.setMaxVisibleItems(10)
        for word in sorted(words, key=words.get, reverse=True)[:50]:
            self.suggestions.addItem(word)
        self.suggestions.setVisible(bool(words))
        self.body.addWidget(self.suggestions)
        for title, hint, limit in (
            ("汉字、词语或短语", "例如  智能工单", 24),
            ("练习句（可选）", "请帮我查一下智能工单的进度。", 54),
            ("验证句（可选）", "这条智能工单已经处理好了。", 54),
        ):
            self.body.addWidget(label(title))
            edit = QLineEdit()
            edit.setAccessibleName(title)
            edit.setMaxLength(limit)
            edit.setPlaceholderText(hint)
            self.inputs.append(edit)
            self.body.addWidget(edit)
        self.notice = note("自建题目只保存在本机，可随时移除。")
        self.notice.setMinimumHeight(34)
        self.body.addWidget(self.notice)
        self.ok = self.actions("添加并练习")
        self.suggestions.activated.connect(lambda i: self.inputs[0].setText(self.suggestions.itemText(i)) if i else None)
        for edit in self.inputs:
            edit.textChanged.connect(self.suggest)
        self.inputs[0].setFocus()

    def suggest(self):
        word = self.inputs[0].text().strip()
        existing = self.lookup()
        self.notice.setStyleSheet("")
        self.ok.setText("开始练习" if existing else "添加并练习")
        if existing:
            self.notice.setText("已有这个词，直接开始练习即可。也可以填写自己的例句。")
        elif any(c.word == word for c in CARDS):
            self.notice.setText("自建例句和内置例句共用这个词的发音记录。")
        else:
            self.notice.setText("自建题目只保存在本机，可随时移除。")

    def lookup(self):
        if not any(e.text().strip() for e in self.inputs[1:]):
            return next((c for c in reversed(self.book.cards) if c.word == self.inputs[0].text().strip()), None)

    def accept(self):
        self.existing = self.lookup()
        if self.existing:
            self.value = self.existing
            super().accept()
            return
        try:
            self.value = make_card(*(edit.text() for edit in self.inputs))
            self.book.add(self.value)
        except ValueError as exc:
            self.notice.setStyleSheet("color:#ad3600")
            self.notice.setText(str(exc))
            return
        super().accept()


def _result():
    text = label("")
    text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    text.setWordWrap(True)
    text.setMinimumHeight(22)
    text.setMaximumHeight(46)
    text.setStyleSheet("font-size:15px;")
    return text


class ReadingSheet(QDialog):
    interrupted = Signal()

    def __init__(self, parent, state, hotkey, commit):
        super().__init__(parent)
        self.setWindowTitle("朗读练习 · 听屿")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(634)
        self.resize(686, 548)
        self.hotkey, self.state, self.commit = hotkey, state, commit
        self.busy = False
        self.proposal = None
        self.mode = state.book.mode
        self.checks = {}
        self.deck = []
        layout = box(self, margin=(23, 17, 23, 17), gap=12)
        header = box(None, True, gap=6)
        layout.addLayout(header)
        title = label("朗读练习")
        title.setStyleSheet("font-size:23px; font-weight:600;")
        header.addWidget(title)
        header.addStretch()
        self.remove = button("移除", "quiet", "delete", MUTED, self.drop_card)
        self.add = button("添加练习", "soft", "plus", BLUE, self.add_card)
        header.addWidget(self.remove)
        header.addWidget(self.add)

        controls = box(None, True, gap=8)
        layout.addLayout(controls)
        self.group = Combo()
        self.group.setAccessibleName("题库")
        self.group.setMinimumWidth(158)
        self.which = Combo()
        self.which.setAccessibleName("选择词语")
        self.which.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.which.setMaxVisibleItems(14)
        self.back = button("上一个", "soft", callback=lambda: self.move(-1))
        self.next = button("下一个", "soft", callback=lambda: self.move(1))
        controls.addWidget(self.group)
        controls.addWidget(self.which, 1)
        controls.addWidget(self.back)
        controls.addWidget(self.next)

        top = card(layout, 1, (17, 14, 17, 13))
        row = box(None, True, gap=3)
        top.addLayout(row)
        self.tabs = {}
        for name, text in (("sentence", "读例句"), ("word", "读词语"), ("check", "换句验证")):
            tab = button(text, "tab", callback=lambda n=name: self.select_mode(n))
            tab.setCheckable(True)
            self.tabs[name] = tab
            row.addWidget(tab)
        self.tabs["check"].setToolTip("换一句话，比较同一段声音在启用朗读学习前后的结果。验证不会学习。")
        row.addStretch()
        self.progress = label("", "sub")
        row.addWidget(self.progress)
        top.addSpacing(11)
        self.bar = QProgressBar()
        self.bar.setAccessibleName("本组练习进度")
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setStyleSheet("QProgressBar{border:none;background:#e8edf2;border-radius:2px;}"
                               "QProgressBar::chunk{background:#0078d4;border-radius:2px;}")
        top.addWidget(self.bar)
        self.prompt = label("")
        self.prompt.setTextFormat(Qt.RichText)
        self.prompt.setAlignment(Qt.AlignCenter)
        self.prompt.setWordWrap(True)
        self.prompt.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.prompt.setMinimumHeight(94)
        top.addWidget(self.prompt, 1)
        self.stats = label("", "sub")
        self.stats.setAlignment(Qt.AlignCenter)
        top.addWidget(self.stats)
        bottom = card(layout, margin=(17, 13, 17, 10))
        bottom.setSpacing(7)
        self.labels, self.values = [], []
        for title in ("原始识别", "启用练习"):
            row = box(None, True, gap=10)
            bottom.addLayout(row)
            key = label(title, "sub")
            key.setMinimumWidth(58)
            value = _result()
            row.addWidget(key)
            row.addWidget(value, 1)
            self.labels.append(key)
            self.values.append(value)
        self.heard, self.after = self.values
        divider(bottom)
        self.info = note("")
        self.info.setMinimumHeight(33)
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bottom.addWidget(self.info)

        actions = box(None, True, gap=8)
        layout.addLayout(actions)
        self.hold = HoldButton()
        self.hold.setToolTip(f"也可以按住 {hotkey}，看到「可以说话」后开始，松开结束")
        self.hold.setMinimumHeight(29)
        actions.addWidget(self.hold, 1)
        self.save = button("记住", "soft", callback=lambda: self.remember(False))
        self.save_next = button("记住并继续", "soft", callback=lambda: self.remember(True))
        self.save.setToolTip("确认这次读音，停留在当前词，可继续读或换句验证")
        self.save_next.setToolTip("确认这次读音，前往下一题    Ctrl + Enter")
        self.accept_next = QShortcut(QKeySequence("Ctrl+Return"), self)
        self.accept_next.setAutoRepeat(False)
        self.accept_next.activated.connect(lambda: self.remember(True))
        for b in (self.save, self.save_next):
            b.setMinimumHeight(29)
            actions.addWidget(b)
        footer = box(None, True, gap=7)
        layout.addLayout(footer)
        footer.addWidget(mark("shield", MUTED, 14))
        self.privacy = note("仅本机学习，确认后才记住。练习不保存录音，也不写入听写历史。")
        footer.addWidget(self.privacy, 1)
        footer.addWidget(button("完成", "quiet", callback=self.reject))
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        self.group.currentIndexChanged.connect(self.change_group)
        self.which.currentIndexChanged.connect(self.refresh)
        self._interactive = (self.group, self.which, self.back, self.next, self.add, self.remove, *self.tabs.values())
        choices = state.book.custom if state.book.last_custom else state.book.cards
        last = next((c for c in choices if c.word == state.book.last), None)
        self.reload(last.group if last else "编程与工具", resume=state.book.last)

    @property
    def current(self):
        return self.deck[self.which.currentIndex()]

    @property
    def checking(self):
        return self.mode == "check"

    def reload(self, group, word="", resume=""):
        book = self.state.book
        groups = list(GROUPS)
        if book.custom:
            groups.insert(0, CUSTOM)
        if any(row.review for row in book.lessons):
            groups.insert(0, REVIEW)
        with QSignalBlocker(self.group):
            self.group.clear()
            self.group.addItems(groups)
            self.group.setCurrentText(group if group in groups else "编程与工具")
        self.change_group(word=word, resume=resume)

    def change_group(self, *_args, word="", resume=""):
        book = self.state.book
        group = self.group.currentText()
        if group == REVIEW:
            lookup = {c.word: c for c in book.cards}
            self.deck = [lookup[r.word] for r in book.lessons if r.review]
        else:
            self.deck = [c for c in book.cards if c.group == group]
        if not self.deck:
            return
        with QSignalBlocker(self.which):
            self.which.clear()
            for i, item in enumerate(self.deck):
                self.which.addItem(f"{i+1:02d}    {item.word}", item.word)
            index = self.which.findData(word)
            if index < 0:
                last = self.which.findData(resume)
                start = (last + 1) % len(self.deck)
                order = [(start+k) % len(self.deck) for k in range(len(self.deck))]
                index = min(order, key=lambda i: self._count(self.deck[i].word))
            self.which.setCurrentIndex(index)
        self.refresh()

    def _count(self, word):
        lesson = self.state.book.get(word)
        if self.checking:
            return int(word in self.checks)
        return lesson.singles if self.mode == "word" else lesson.sentences

    def move(self, direction):
        if not self.busy:
            self.which.setCurrentIndex((self.which.currentIndex()+direction) % len(self.deck))

    def select_mode(self, name):
        if self.busy:
            return
        if name != self.mode:
            self.mode = name
            self.refresh()
        else:
            self.tabs[name].setChecked(True)

    def refresh(self, *_args):
        self.discard()
        item = self.current
        lesson = self.state.book.get(item.word)
        single = len(item.word) == 1
        self.tabs["word"].setText("读单字" if single else "读词语")
        self.remove.setVisible(item.group == CUSTOM)
        self.remove.setToolTip("移除当前自建题")
        for name, tab in self.tabs.items():
            tab.setChecked(name == self.mode)
        total = len(self.deck)
        done = sum(bool(self._count(c.word)) for c in self.deck)
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        status = "本轮已验" if self.checking else "本组已练"
        self.progress.setText(f"{status}  {done} / {total}")
        phrase = item.check if self.checking else item.word if self.mode == "word" else item.example
        left, right = phrase.split(item.word, 1)
        width = sum(1 if c.isascii() else 2 for c in phrase)
        px = (33 if width < 25 else 26) if self.mode == "word" else (25 if width < 44 else 21 if width < 79 else 18)
        self.prompt.setStyleSheet(f"font-size:{px}px;font-weight:500;")
        self.prompt.setText(f'{escape(left)}<span style="font-weight:600;color:#005fb8">{escape(item.word)}</span>{escape(right)}')
        self.prompt.setAccessibleName(phrase)
        kind = "单字" if single else "词语"
        counts = f"已读{kind} {lesson.singles} 次     ·     例句 {lesson.sentences} 次     ·     发音样本 {len(lesson.samples)} 组"
        if lesson.links:
            counts += f"     ·     连读 {len(lesson.links)} 组"
        self.stats.setText(counts)
        self.stats.setToolTip("每个词保留最多 5 组发音样本和 10 组相邻连读特征。")
        self.labels[0].setText("未用练习" if self.checking else "原始识别")
        self.labels[1].setVisible(self.checking)
        self.after.setVisible(self.checking)
        self.save.setVisible(not self.checking)
        self.save_next.setVisible(not self.checking)
        self.heard.setText("按住下方按钮或快捷键，看到「可以说话」后开口。")
        self.after.setText("同一段声音对比两次处理结果。")
        if self.checking:
            text = "验证不会更新记忆。请按平时的语速读这句新话。"
            if not lesson.count:
                text = "这个词还没练过。可以先读例句，确认记住后再来验证。"
        elif not self.state.cfg["accent"]:
            text = "个人发音学习已关闭，本次仅学习写法。可在「个人学习 → 学习选项」开启。"
        elif single:
            text = "按你平常的口音朗读。建议再把字放进例句里练，方便听屿区分相近的读音。"
        elif self.mode == "word":
            text = "只读蓝色词语。遇到中英文混淆，建议切到「读例句」提供上下文。"
        else:
            text = "请自然地读完整句。听屿会学习蓝色部分的读法，读对也能记住。"
        self.ready(text)

    def _message(self, value, color=MUTED):
        self.info.setStyleSheet(f"color:{color};")
        self.info.setText(value)

    def discard(self):
        self.proposal = None
        self.heard.clear()
        self.after.clear()
        self.heard.setToolTip("")
        self.after.setToolTip("")

    def ready(self, message=""):
        self.busy = False
        for control in self._interactive:
            control.setEnabled(True)
        self.hold.setIcon(icon("mic", "white"))
        self.hold.setText(f" 按住朗读    {self.hotkey}")
        self.hold.setEnabled(True)
        self.save.setEnabled(bool(self.proposal))
        self.save_next.setEnabled(bool(self.proposal))
        self.accept_next.setEnabled(bool(self.proposal))
        if message:
            self._message(message)

    def recording(self, opening=False):
        if opening:
            self.busy = True
            self.discard()
            self.accept_next.setEnabled(False)
            for control in (*self._interactive, self.save, self.save_next):
                control.setEnabled(False)
        self.hold.setIcon(icon("stop", "white"))
        self.hold.setText(" 麦克风启动中…" if opening else " 可以说话  ·  松开结束")
        self._message("请保持按住，等麦克风就绪。" if opening else "可以说话了。读完松开，最长 15 秒。",
                      "#956000" if opening else "#0f703e")

    def waiting(self):
        self.hold.setEnabled(False)
        self.hold.setText(" 正在识别…")
        self._message("正在本机对比两次处理结果…" if self.checking else "正在本机识别和定位目标词…")

    def display(self, text, traces):
        self.discard()
        self.heard.setText(text)
        self.heard.setToolTip(escape(text))
        if self.checking:
            self.compare(text, traces)
            return
        self.proposal = observe(self.current, self.mode == "word", text, traces)
        self.ready()
        p = self.proposal
        if p is None:
            self._message("没能可靠定位这个词，暂不学习。请自然地再读一次，或切换到「读例句」。", "#956000")
            return
        if p.different:
            action = f"听成「{p.heard}」，要记为「{p.word}」。请确认你读的是蓝色词语。"
        elif p.heard != p.word:
            action = f"将采用「{p.word}」的标准写法。"
        else:
            action = "目标词识别正确。"
        if not p.sample:
            action += "本次仅记写法和进度，没有发音样本。"
        elif not p.different:
            action += "确认后将记住发音和相邻的连读。" if p.links else "确认后将记住这次的发音。"
        self._message(action, "#956000" if p.different else "#0f703e")

    def compare(self, text, traces):
        self.ready()
        if (not traces or join_parts(t.text for t in traces) != text
                or not all(getattr(t, "before", None) and getattr(t, "after", None) for t in traces)):
            self._message("本次没有完整的对比结果，请重读。")
            return
        before = join_parts(t.before for t in traces)
        after = join_parts(t.after for t in traces)
        for field, value in zip(self.values, (before, after)):
            field.setText(value)
            field.setToolTip(escape(value))
        if not check_sentence(self.current, text):
            self._message("这次听到的内容和验证句差别较大，未计入统计。请再读一遍完整句子。", "#956000")
            return
        word = self.current.word
        old, new = target_hit(before, word), target_hit(after, word)
        self.checks[word] = (old, new)
        done = sum(c.word in self.checks for c in self.deck)
        self.progress.setText(f"本轮已验  {done} / {len(self.deck)}")
        self.bar.setValue(done)
        n = len(self.checks)
        hits = [sum(xs) for xs in zip(*self.checks.values())]
        report = { (True, True): "两次都写对了。", (False, True): "学习后写对了。",
                   (True, False): "学习后写错了，建议检查学习记录。", (False, False): "两次都没写对，建议再练。" }
        self._message(report[old, new] + f"本轮 {n} 个词，写法命中 {hits[0]} → {hits[1]}。每词取最近一次。",
                      "#0f703e" if new else "#956000")

    def remember(self, advance):
        if self.busy or self.checking or not self.proposal or self.proposal.word != self.current.word:
            return
        p = self.proposal
        if not self._save("read_aloud", p):
            return
        group = self.group.currentText()
        word = p.word
        next_word = self.deck[(self.which.currentIndex()+1) % len(self.deck)].word if advance else word
        if group == REVIEW and not any(row.review for row in self.state.book.lessons):
            group = self.current.group
            next_word = word
        self.reload(group, word=next_word)
        if self.current.word == word:
            status = "可以再读一遍，或点「换句验证」。"
        else:
            status = "可以继续读下一题。"
        what = "发音和写法" if p.sample else "写法和进度"
        self._message(f"已记住「{word}」的{what}。{status}", "#0f703e")

    def _save(self, action, value):
        state = self.commit(action, value)
        if state is None:
            self._message("未能保存，请检查磁盘空间后重试。", "#ad3600")
            return False
        self.state = state
        return True

    def add_card(self):
        if self.busy:
            return
        dialog = AddReading(self, self.state)
        if dialog.exec() and (dialog.existing or self._save("add_card", dialog.value)):
            self.mode = "sentence"
            self.reload(dialog.value.group, word=dialog.value.word)
        dialog.deleteLater()

    def drop_card(self):
        if self.busy or self.current.group != CUSTOM:
            return
        word = self.current.word
        confirm = Sheet(self, "移除这条练习？")
        if any(c.word == word for c in CARDS):
            prompt = f"移除「{word}」的自建题。内置题和共用的学习记录保留，可在「个人学习」中单独忘记。"
        else:
            prompt = f"将移除「{word}」的自建题、朗读进度和发音样本。此操作无法撤销。"
        confirm.body.addWidget(note(prompt))
        confirm.actions("移除", True)
        if confirm.exec() and self._save("remove_card", word):
            self.checks.pop(word, None)
            self.reload(CUSTOM)
        confirm.deleteLater()

    def event(self, event):
        if event.type() == QEvent.WindowDeactivate and getattr(self, "busy", False):
            self.interrupted.emit()
        return super().event(event)

    def done(self, result):
        if self.busy:
            self.interrupted.emit()
        self.discard()
        super().done(result)
