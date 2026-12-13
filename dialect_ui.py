"""Dialect controls. Teaching a phrase is a separate, non-inserting interaction."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal, QSize
from PySide6.QtWidgets import QLineEdit, QListWidget, QSizePolicy

from ui import BLUE, INK, MUTED, Combo, Sheet, Switch, HoldButton, box, button, label, icon, card, divider, mark
from learning_ui import scrolling, note
from learning import Edit
import dialect


class NameSheet(Sheet):
    def __init__(self, parent, state, key=""):
        super().__init__(parent, "编辑方言" if key else "添加方言")
        self.setFixedWidth(428)
        self.state, self.key = state, key
        profile = state.dialects.get(key)
        self.body.addWidget(label("方言名称"))
        self.name = QLineEdit(profile.name if key else "")
        self.name.setMaxLength(16)
        self.name.setPlaceholderText("例如  蚌埠话、家乡话")
        self.body.addWidget(self.name)
        self.local = Switch("使用蚌埠用语", lambda _: None)
        self.local.setChecked(bool(profile and profile.bengbu))
        row = box(None, True, gap=14)
        row.addWidget(label("使用蚌埠用语"), 1)
        row.addWidget(self.local)
        self.body.addLayout(row)
        self.body.addWidget(note("提供本地表达和地名提示。其他方言可关闭，再逐句教给听屿。"))
        self.error = note("")
        self.error.setStyleSheet("color:#ae311d")
        self.body.addWidget(self.error)
        self.save = self.actions("保存" if key else "添加并启用")
        self.name.textChanged.connect(lambda _: self.validate())
        self.validate()
        self.name.selectAll()
        self.name.setFocus()

    def validate(self):
        previous = self.state.dialects.get(self.key)
        self.values = (self.key, self.name.text().strip(), previous.written if previous else True,
                       self.local.isChecked())
        try:
            self.state.save_dialect(*self.values)
        except ValueError as exc:
            self.error.setText(str(exc) if self.name.text() else "")
            self.save.setEnabled(False)
            return False
        self.error.clear()
        self.save.setEnabled(True)
        return True

    def accept(self):
        if self.validate():
            super().accept()


class DialectPanel:
    def __init__(self, panel):
        self.owner = panel
        self.window = panel.window

    def build(self, layout):
        row = box(None, True, gap=6)
        layout.addLayout(row)
        self.select = Combo()
        self.select.setAccessibleName("当前方言")
        self.select.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.select.activated.connect(lambda i: self.owner.change("select_dialect", self.select.itemData(i)))
        row.addWidget(self.select, 1)
        self.edit = button("编辑", "quiet", "edit", MUTED, lambda: self.name(True))
        self.remove = button("删除", "quiet", "delete", MUTED, self.drop)
        row.addWidget(self.edit)
        row.addWidget(self.remove)
        row.addWidget(button("添加方言", "soft", "plus", INK, self.name))
        content = scrolling(layout)
        panel = card(content, margin=(16, 14, 16, 14))
        title = box(None, True, gap=12)
        panel.addLayout(title)
        title.addWidget(mark("dialect", BLUE, 22))
        intro = box(None, gap=4)
        self.heading = label("说方言，写普通话", "section")
        intro.addWidget(self.heading)
        self.description = note("")
        intro.addWidget(self.description)
        title.addLayout(intro, 1)
        self.written = Switch("常用表达转普通话书面语", self.toggle)
        title.addWidget(self.written)
        panel.addSpacing(12)
        divider(panel)
        sample = box(None, True, (0, 9, 0, 0), gap=6)
        self.example = label("")
        self.example.setStyleSheet("font-size:13px; color:#005fb8;")
        self.example.setWordWrap(True)
        sample.addWidget(self.example, 1)
        self.words = button("查看示例", "quiet", callback=self.builtins)
        sample.addWidget(self.words)
        panel.addLayout(sample)
        study = card(content, margin=(16, 14, 16, 14))
        line = box(None, True, gap=10)
        study.addLayout(line)
        about = box(None, gap=4)
        about.addWidget(label("让听屿熟悉你的说法", "section"))
        about.addWidget(note("按住说一个短语，确认想输入的写法。也可以在听写台选中错词，点「纠正并记住」。"))
        line.addLayout(about, 1)
        self.teach = button("教一句", "main", "mic", "white", self.window.practice_requested.emit)
        line.addWidget(self.teach)
        study.addSpacing(15)
        divider(study)
        stats = box(None, True, (0, 12, 0, 0), gap=12)
        study.addLayout(stats)
        self.figures = []
        for text in ("个人词条", "累计确认", "发音样本", "可用规律"):
            column = box(None, gap=2)
            number = label("0")
            number.setStyleSheet("font-size:21px; font-weight:600; color:#005fb8;")
            self.figures.append(number)
            column.addWidget(number)
            column.addWidget(label(text, "sub"))
            stats.addLayout(column, 1)
        self.history = button("查看记录", "soft", callback=self.show_entries)
        stats.addWidget(self.history)
        self.patterns = note("")
        study.addSpacing(11)
        study.addWidget(self.patterns)
        content.addWidget(note("仅在本机学习。换用其他方言后，当前档案里的词条和发音会保留。关闭方言后仍可使用通用纠错。"))
        content.addStretch()

    def name(self, edit=False):
        state = self.owner.data
        dialog = NameSheet(self.window, state, state.dialect if edit else "")
        if dialog.exec():
            self.owner.change("save_dialect", *dialog.values)

    def drop(self):
        state = self.owner.data
        if not state.region:
            return
        dialog = Sheet(self.window, "删除方言档案？")
        dialog.setFixedWidth(404)
        dialog.body.addWidget(note("将删除「" + state.region.name + "」和它的纠错记录、发音样本。其他档案及通用词条会保留。此操作无法撤销。"))
        dialog.actions("删除", True)
        if dialog.exec():
            self.owner.change("drop_dialect", state.dialect)

    def builtins(self):
        profile = self.owner.data.region
        if not profile:
            return
        dialog = Sheet(self.window, "常用表达")
        dialog.setFixedWidth(434)
        dialog.body.addWidget(note("这些写法不会计入你的学习次数。可以在听写台改回原词，或教给听屿其他写法。"))
        words = QListWidget()
        words.setFixedHeight(258)
        choices, _ = dialect.written_forms(profile.bengbu)
        for old, new in reversed(choices.items()):
            words.addItem(old + "     →     " + new)
            words.item(words.count()-1).setSizeHint(QSize(0, 32))
        dialog.body.addWidget(words)
        dialog.body.addWidget(button("关闭", "soft", callback=dialog.accept), 0, Qt.AlignRight)
        dialog.exec()

    def toggle(self, on):
        state = self.owner.data
        if state.region:
            self.owner.change("save_dialect", state.dialect, state.region.name, on, state.region.bengbu)

    def show_entries(self):
        self.owner.search.setText(self.owner.data.region.name)
        self.owner.go(0)

    def refresh(self, state, app):
        current = state.region
        self.select.clear()
        for key, p in state.dialects.items():
            self.select.addItem(p.name, key)
        self.select.addItem("关闭方言", "")
        self.select.setCurrentIndex(self.select.findData(state.dialect))
        for widget in (self.edit, self.remove, self.teach, self.words, self.written):
            widget.setEnabled(bool(current))
        self.written.setChecked(bool(current and current.written))
        if not current:
            message = "选择一个方言档案，即可继续学习。"
            example = "当前使用通用纠错"
        elif not current.written:
            message = "已暂停常用表达转换，仍使用你确认过的写法。"
            example = "开启后自动转换常用表达"
        else:
            message = "自动转换部分常用表达，保留引号内的原话。"
            example = ("今儿个斯巴热   →   今天特别热" if current.bengbu
                       else "俺们啥时候出发   →   我们什么时候出发")
        self.description.setText(message)
        self.example.setText(example)
        rows = [e for e in state.entries if current and e.dialect == state.dialect]
        patterns = state.dialect_patterns(state.profile(app).app)
        for val, widget in zip((sum(e.times > 0 for e in rows), sum(e.times for e in rows),
                                sum(len(e.samples) for e in rows), sum(p.ready for p in patterns)), self.figures):
            widget.setText(str(val))
        self.history.setEnabled(bool(rows))
        self.patterns.setToolTip("")
        if not current:
            hint = "方言学习已关闭。"
        elif not state.cfg["accent"]:
            hint = "已暂停发音学习。可在「学习选项」中开启。"
        else:
            details = [f"{p.label}   ·   {p.distinct} 组音节   ·   {p.votes} 次   ·   " +
                       ("可用" if p.ready else "积累中") for p in patterns]
            hint = "\n".join(details[:3]) if patterns else "同一发音变化至少涉及 2 组音节、确认 3 次，才会用于其他熟悉的词。"
            if details and len(details) > 3:
                hint += f"\n另有 {len(details)-3} 条，悬停查看。"
            self.patterns.setToolTip("\n".join(details[:15]))
        self.patterns.setText(hint)


class PracticeSheet(Sheet):
    """Keep the raw transcript editable. Typing over it breaks the audio association."""
    interrupted = Signal()

    def __init__(self, parent, state, hotkey):
        super().__init__(parent, "教一句")
        self.setFixedWidth(456)
        self.state = state
        self.trace = None
        self.busy = False
        self.body.addWidget(note(f"{state.region.name}   ·   按住按钮或 {hotkey} 说一句常用的短语，也可以直接填写。练习内容不会输入到其他窗口或写入听写历史。"))
        self.hold = HoldButton()
        self.hold.setAutoDefault(False)
        self.hold.setToolTip("按住说一个短语，松开结束")
        self.hold.setMinimumHeight(40)
        self.body.addWidget(self.hold)
        self.body.addWidget(label("听屿听到的"))
        self.heard = QLineEdit()
        self.heard.setPlaceholderText("说一句方言，或填写常被识别成的词")
        self.body.addWidget(self.heard)
        self.body.addWidget(label("希望输入的普通话书面语"))
        self.wanted = QLineEdit()
        self.wanted.setPlaceholderText("填写正确写法，例如「什么时候出发」")
        self.body.addWidget(self.wanted)
        self.info = note("")
        self.info.setMinimumHeight(36)
        self.body.addWidget(self.info)
        self.save = self.actions("确认学习")
        self.heard.textEdited.connect(self.discard_voice)
        self.heard.textChanged.connect(self.validate)
        self.wanted.textChanged.connect(self.validate)
        self.ready()

    def discard_voice(self):
        self.trace = None

    def ready(self, message=""):
        self.busy = False
        self.hold.setIcon(icon("mic", "white"))
        self.hold.setText(" 按住说话")
        self.hold.setEnabled(True)
        self.heard.setReadOnly(False)
        self.wanted.setReadOnly(False)
        self.validate()
        if message:
            self.info.setText(message)

    def recording(self, opening=False):
        self.busy = True
        self.trace = None
        self.hold.setText(" 麦克风启动中…" if opening else " 可以说话 · 松开结束")
        self.hold.setIcon(icon("stop", "white"))
        self.heard.clear()
        self.heard.setReadOnly(True)
        self.wanted.setReadOnly(True)
        self.info.setText("请保持按住，等麦克风就绪。" if opening else "可以说话了，每次练习最长 8 秒。")
        self.save.setEnabled(False)

    def waiting(self):
        self.hold.setText(" 正在识别…")
        self.hold.setEnabled(False)
        self.info.setText("正在本机识别这句话。")

    def display(self, text, trace):
        self.trace = trace
        self.heard.setText(text.strip(" ，。！？,.!?、；;"))
        self.ready()
        self.wanted.setFocus()
        self.wanted.selectAll()

    def entry(self):
        old, new = self.heard.text().strip(), self.wanted.text().strip()
        if self.trace and old and self.trace.text.count(old) == 1:
            return self.trace.edit(self.trace.text.index(old), old, new, scope="", dialect=self.state.dialect)
        return Edit(old, 0, old, new, dialect=self.state.dialect)

    def validate(self):
        if self.busy:
            return
        event = self.entry()
        ok = bool(event.valid()) and max(len(event.new), len(event.old)) <= 24
        self.save.setEnabled(ok)
        if max(len(event.new), len(event.old)) > 24:
            self.info.setText("一次最多教 24 个字，请选一个更短的短语。")
        elif event.old and event.old == event.new:
            self.info.setText("两边写法相同，无需纠正。可以换个容易听错的词。")
        elif event.sound:
            self.info.setText("确认后会记住写法和这次的短语发音特征，不保存录音文件。")
        elif not self.state.cfg["accent"]:
            self.info.setText("发音学习已关闭，确认后只记住写法。")
        else:
            self.info.setText("确认后会记住这组写法。说短语时还可学习发音。")

    def event(self, event):
        if event.type() == QEvent.WindowDeactivate and getattr(self, "busy", False):
            self.interrupted.emit()
        return super().event(event)

    def accept(self):
        self.validate()
        if not self.busy and self.save.isEnabled():
            self.value = self.entry()
            super().accept()
