"""User controls for learned, contextual corrections and per-application vocabulary."""
from PySide6.QtCore import Qt, QSize, QRect
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QWidget, QLineEdit, QPlainTextEdit, QStackedWidget, QListWidget, QListWidgetItem, QScrollArea,
    QStyle, QStyledItemDelegate,
)
from ui import BLUE, INK, MUTED, Sheet, Switch, Combo, box, button, label, mark, icon, card, divider
from vocabulary import DOMAINS, PRIVATE_APPS, preferences, resolve
from learning import Learning


def note(text):
    widget = label(text, "sub")
    widget.setWordWrap(True)
    return widget


def scrolling(page):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    contents = QWidget()
    contents.setObjectName("learningScroll")
    contents.setStyleSheet("QWidget#learningScroll {background:#f9f9f9;}")
    scroll.setWidget(contents)
    page.addWidget(scroll, 1)
    return box(contents, margin=(0, 0, 8, 0), gap=10)


class EntryDelegate(QStyledItemDelegate):
    """Keep word, provenance and strength readable without creating widgets for every row."""
    def paint(self, painter, option, index):
        rect = option.rect.adjusted(2, 1, -2, -1)
        selected = bool(option.state & QStyle.State_Selected)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        if selected or (option.state & QStyle.State_MouseOver):
            painter.setBrush(QColor("#eaf3fc" if selected else "#f6f6f6"))
            painter.drawRoundedRect(rect, 5, 5)
        if selected:
            painter.setBrush(QColor(BLUE))
            painter.drawRoundedRect(QRect(rect.x(), rect.y()+21, 3, 20), 1, 1)
        title, detail, stat, glyph = index.data(Qt.UserRole + 1)
        x = rect.x() + 11
        mid = rect.center().y()
        painter.setBrush(QColor("#eaf3fc" if not selected else "#ffffff"))
        painter.drawRoundedRect(QRect(x, mid-17, 34, 34), 9, 9)
        icon(glyph, BLUE).paint(painter, QRect(x+8, mid-9, 18, 18))
        font = QFont(option.font)
        font.setPixelSize(14)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(INK))
        painter.drawText(x+46, mid-3, QFontMetrics(font).elidedText(title, Qt.ElideRight, rect.width()-153))
        font.setPixelSize(12)
        font.setWeight(QFont.Normal)
        painter.setFont(font)
        painter.setPen(QColor(MUTED))
        painter.drawText(x+46, mid+17, QFontMetrics(font).elidedText(detail, Qt.ElideRight, rect.width()-85))
        painter.setPen(QColor(BLUE))
        painter.drawText(rect.adjusted(0, 0, -12, 0).translated(0, -9), Qt.AlignRight | Qt.AlignVCenter, stat)
        painter.restore()


class AppSheet(Sheet):
    def __init__(self, parent, state, previous="", locked=False):
        super().__init__(parent, "应用词库" if locked else "设置应用词库")
        self.setFixedWidth(464)
        self.body.addWidget(label("程序名"))
        self.exe = QLineEdit(previous)
        self.exe.setPlaceholderText("例如 Code.exe 或 Weixin.exe")
        self.exe.setReadOnly(locked)
        self.body.addWidget(self.exe)
        self.body.addWidget(label("专业词库"))
        self.combo = Combo()
        self.combo.addItem("自动匹配", "auto")
        for key, (title, _, _) in DOMAINS.items():
            self.combo.addItem(title, key)
        self.body.addWidget(self.combo)
        self.example = note("")
        self.example.setMinimumHeight(34)
        self.body.addWidget(self.example)
        self.body.addWidget(label("自定义术语"))
        self.words = QPlainTextEdit()
        self.words.setTabChangesFocus(True)
        self.words.setFixedHeight(90)
        self.words.setStyleSheet("font-size:14px; background:white; border:1px solid #ddd; border-radius:5px;")
        self.words.setPlaceholderText("每行一个，也可用顿号分隔。优先提示常用术语。")
        self.body.addWidget(self.words)
        row = box(None, True, gap=10)
        self.body.addLayout(row)
        row.addWidget(label("允许学习我在这个应用中的修改"), 1)
        self.allow = Switch("在这个应用中学习修改", lambda _: None)
        row.addWidget(self.allow)
        self.problem = note("")
        self.problem.setStyleSheet("color:#ae311d;")
        self.body.addWidget(self.problem)
        self.save_button = self.actions("保存")
        self.state = state
        self.exe.editingFinished.connect(self.load)
        self.combo.currentIndexChanged.connect(self.examples)
        self.loaded = None
        self.load()

    def load(self):
        name = self.exe.text().strip().casefold()
        if name and not name.endswith(".exe"):
            name += ".exe"
        if self.loaded == name:
            return
        self.loaded = name
        spec = self.state.profiles.get(name, {})
        self.combo.setCurrentIndex(self.combo.findData(spec.get("domain", "auto")))
        self.words.setPlainText("\n".join(spec.get("words", ())))
        self.allow.setEnabled(name not in PRIVATE_APPS)
        self.allow.setChecked(name not in PRIVATE_APPS and spec.get("observe", True))
        self.examples()

    def examples(self):
        name = self.combo.currentData()
        if name == "auto":
            name = resolve(self.exe.text(), {}).domain
        title, _, words = DOMAINS[name]
        self.example.setText(title + " · " + "、".join(words[:9]) if words else "通用词库只使用你的个人用词。")

    def accept(self):
        try:
            args = (self.exe.text(), self.combo.currentData(), self.words.toPlainText(), self.allow.isChecked())
            preferences(*args)
        except ValueError as exc:
            self.problem.setText(str(exc))
            return
        self.values = args
        super().accept()


class LearningPanel:
    def __init__(self, window, layout, title):
        from dialect_ui import DialectPanel
        self.window = window
        self.dialect = DialectPanel(self)
        self.data = Learning()
        self.last = ""
        header = box(None, True, gap=10)
        layout.addLayout(header)
        header.addWidget(label(title, "title"), 1)
        self.observed = label("", "sub")
        header.addWidget(self.observed)
        self.reading_button = button("朗读练习", "soft", "book", BLUE, window.reading_requested.emit)
        header.addWidget(self.reading_button)
        tabs = box(None, True, gap=5)
        layout.addLayout(tabs)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.tabs = []
        for index, (name, build) in enumerate((("学习记录", self.records), ("应用词库", self.apps),
                                               ("学习选项", self.choices), ("方言学习", self.dialect.build))):
            tab = button(name, "tab", callback=lambda i=index: self.go(i))
            tab.setCheckable(True)
            tabs.addWidget(tab)
            self.tabs.append(tab)
            page = QWidget()
            self.stack.addWidget(page)
            build(box(page, gap=12))
        tabs.addStretch()
        self.go(0)
        self.refresh(self.data, "")

    def go(self, index):
        for i, tab in enumerate(self.tabs):
            tab.setChecked(i == index)
        self.stack.setCurrentIndex(index)

    def change(self, action, *args):
        self.window.learning_changed.emit(action, args)

    def records(self, layout):
        panel = card(layout, margin=(17, 12, 16, 12))
        row = box(None, True, gap=20)
        panel.addLayout(row)
        self.figures = []
        for name in ("已学词条", "纠正确认", "发音样本"):
            column = box(None, gap=2)
            amount = label("0")
            amount.setStyleSheet("font-size:22px; font-weight:600; color:#005fb8;")
            self.figures.append(amount)
            column.addWidget(amount)
            column.addWidget(label(name, "sub"))
            row.addLayout(column, 1)
        self.habit = note("")
        self.habit.setMaximumWidth(220)
        row.addWidget(self.habit, 2)
        tools = box(None, True, gap=8)
        layout.addLayout(tools)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索词语、应用或方言")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.filter)
        tools.addWidget(self.search, 1)
        self.forget = button("忘记所选", "soft", "delete", MUTED, self.forget_one)
        tools.addWidget(self.forget)
        container = card(layout, 1, margin=10)
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setIconSize(QSize(22, 22))
        self.list.setSpacing(2)
        self.list.setItemDelegate(EntryDelegate(self.list))
        self.list.currentRowChanged.connect(self.selected)
        container.addWidget(self.list, 1)
        self.blank = QWidget()
        empty = box(self.blank, gap=9)
        empty.addStretch()
        empty.addWidget(mark("learn", BLUE, 30), 0, Qt.AlignCenter)
        self.empty_title = label("从第一次纠错开始", "section")
        empty.addWidget(self.empty_title, 0, Qt.AlignCenter)
        self.empty_hint = note("在听写台选中错词，或在支持的输入框里直接改正。")
        empty.addWidget(self.empty_hint, 0, Qt.AlignCenter)
        empty.addStretch()
        container.addWidget(self.blank, 1)
        layout.addWidget(note("权重会随确认次数、最近纠错时间和改回次数变化。固定替换在「记忆词典」里管理。"))

    def selected(self, index):
        self.forget.setEnabled(index >= 0 and not self.list.item(index).isHidden())

    def filter(self):
        count = 0
        pattern = self.search.text().strip().casefold()
        for i in range(self.list.count()):
            item = self.list.item(i)
            hide = pattern not in item.text().casefold()
            item.setHidden(hide)
            count += int(not hide)
        self.list.setVisible(bool(count))
        self.blank.setVisible(not count)
        self.empty_title.setText("没有匹配的记录" if pattern else "从第一次纠错开始")
        self.empty_hint.setVisible(not pattern)
        self.selected(self.list.currentRow())

    def forget_one(self):
        current = self.list.currentItem()
        if current and not current.isHidden():
            key = current.data(Qt.UserRole)
            self.change("forget", key)

    def apps(self, layout):
        bar = box(None, True, gap=8)
        layout.addLayout(bar)
        self.last_app = note("在其他软件里按快捷键听写，即可自动匹配词库。")
        bar.addWidget(self.last_app, 1)
        bar.addWidget(button("设置应用", "main", "plus", "white", self.customize))
        content = scrolling(layout)
        self.profiles = card(content, margin=(14, 2, 14, 2))
        content.addWidget(label("内置专业词库", "section"))
        examples = {
            "code": "VS Code、Codex、Visual Studio",
            "office": "Word、WPS、PowerPoint",
            "sheet": "Excel、WPS 表格、Power BI",
            "design": "Photoshop、Figma、剪映",
            "cad": "AutoCAD、SolidWorks、Revit",
            "study": "MATLAB、Zotero、RStudio",
            "work": "飞书、钉钉、企业微信、Teams",
        }
        domain_panel = card(content, margin=(16, 5, 16, 5))
        for idx, (key, description) in enumerate(examples.items()):
            if idx:
                divider(domain_panel)
            title, _, terms = DOMAINS[key]
            row = box(None, True, (0, 11, 0, 11), gap=14)
            domain_panel.addLayout(row)
            text = box(None, gap=3)
            text.addWidget(label(title))
            text.addWidget(note(description))
            row.addLayout(text, 4)
            words = note("、".join(terms[:6]))
            words.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            words.setToolTip("、".join(terms))
            row.addWidget(words, 5)
        content.addWidget(note("按程序名匹配，其他应用使用通用词库。同一浏览器的不同网站共享设置。"))
        content.addStretch()

    def customize(self, name=""):
        editor = AppSheet(self.window, self.data, name or self.last, bool(name))
        if editor.exec():
            self.change("customize", *editor.values)

    def reset_profile(self, name):
        dialog = Sheet(self.window, "恢复自动匹配？")
        dialog.body.addWidget(note("将移除 " + name + " 的自定义术语和单独设置。学习记录会保留。"))
        dialog.actions("恢复", True)
        if dialog.exec():
            self.change("drop_profile", name)

    def profile_list(self):
        while self.profiles.count():
            widget = self.profiles.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        if not self.data.profiles:
            description = note("还没有单独设置的应用。可为常用程序添加术语，或单独关闭自动学习。")
            description.setMinimumHeight(52)
            self.profiles.addWidget(description)
        for name, spec in sorted(self.data.profiles.items()):
            profile = resolve(name, self.data.profiles)
            widget = QWidget()
            row = box(widget, True, (0, 9, 0, 9), gap=8)
            row.addWidget(mark("app", BLUE))
            info = box(None, gap=2)
            app = label(name)
            app.setWordWrap(True)
            info.addWidget(app)
            caption = f"{profile.label}  ·  {len(spec['words'])} 个术语"
            if not profile.observe:
                caption += "  ·  跳过自动学习"
            info.addWidget(note(caption))
            row.addLayout(info, 1)
            row.addWidget(button("编辑", "quiet", callback=lambda a=name: self.customize(a)))
            row.addWidget(button("恢复自动", "quiet", callback=lambda a=name: self.reset_profile(a)))
            self.profiles.addWidget(widget)

    def choices(self, layout):
        content = scrolling(layout)
        choices = (
            ("context", "model", "中文语境纠错", "用本机 MacBERT 判断同音字。信心不足时保留原文。"),
            ("sentence", "edit", "整句复核", "结合整句话比较模型听到的候选词。保留否定词、数字和专有写法。"),
            ("weight", "tune", "按纠错频率调整权重", "反复确认的写法优先，改回原文时降低权重。"),
            ("accent", "mic", "学习个人发音", "用已确认的朗读和手动核对的录音训练个人发音模型。关闭后暂停保存和使用发音样本。"),
            ("apps", "app", "自动匹配专业词库", "根据开始听写时的程序名切换词库，不读取标题或网址。"),
            ("observe", "edit", "学习其他应用里的修改", "只观察刚写入的片段，最长 45 秒。离开输入框即停止，跳过密码框和不支持的控件。"),
        )
        group = card(content, margin=(16, 5, 16, 5))
        self.switches = {}
        for i, (key, glyph, title, why) in enumerate(choices):
            if i:
                divider(group)
            row = box(None, True, (0, 11, 0, 11), gap=13)
            group.addLayout(row)
            row.addWidget(mark(glyph, INK))
            description = box(None, gap=3)
            description.addWidget(label(title))
            description.addWidget(note(why))
            row.addLayout(description, 1)
            switch = Switch(title, lambda on, k=key: self.change("configure", {k: on}))
            self.switches[key] = switch
            row.addWidget(switch)
        content.addWidget(label("本机学习数据", "section"))
        panel = card(content)
        panel.addWidget(note("学习数据由当前 Windows 账户加密。关闭学习会暂停使用相应功能，已有记录仍保留。清除学习记录不会删除固定词条、应用设置或听写历史。"))
        self.trained = note("")
        panel.addWidget(self.trained)
        actions = box(None, True, (0, 12, 0, 0), gap=8)
        panel.addLayout(actions)
        actions.addStretch()
        self.remove_samples = button("清除发音样本", "soft", callback=lambda: self.clear("samples"))
        self.remove_all = button("清除学习记录", "soft", callback=lambda: self.clear("entries"))
        self.remove_review = button("清除录音训练", "soft", callback=lambda: self.clear("reviews"))
        actions.addWidget(self.remove_review)
        actions.addWidget(self.remove_samples)
        actions.addWidget(self.remove_all)
        content.addStretch()

    def clear(self, effect):
        samples = effect == "samples"
        dialog = Sheet(self.window, "清除录音训练？" if effect=="reviews" else
                       "清除发音样本？" if samples else "清除全部学习记录？")
        dialog.body.addWidget(note("会移除录音核对产生的训练样本和纠错对，保留录音、朗读和其他学习记录。" if effect=="reviews"
                                  else "纠错、录音核对和朗读的发音特征会删除，保留朗读词条和次数。" if samples
                                  else "纠错记录、朗读进度和发音特征都会删除。自建练习题保留。此操作无法撤销。"))
        dialog.actions("清除", True)
        if dialog.exec():
            self.change("clear", effect)

    def set_application(self, profile):
        if profile.app:
            self.last = profile.app
        if self.last:
            p = self.data.profile(self.last)
            self.last_app.setText("最近听写   " + self.last + "   ·   " + p.label + "词库")

    def refresh(self, state, application):
        self.data = state
        self.set_application(state.profile(application))
        self.dialect.refresh(state, application)
        for key, switch in self.switches.items():
            switch.setChecked(state.cfg[key])
        rows = state.entries
        lessons = state.book.lessons
        counts = [sum(e.times > 0 for e in rows) + len(lessons), sum(e.times for e in rows),
                  sum(len(e.samples) for e in (*rows, *lessons))+sum(len(r.examples) for r in state.reviews)]
        for label_, n in zip(self.figures, counts):
            label_.setText(str(n))
        self.trained.setText(f"已确认 {len(state.reviews)} 个录音选段，最多保留最近 256 段的训练特征。")
        self.remove_review.setEnabled(bool(state.reviews))
        self.remove_all.setEnabled(bool(rows or lessons or state.reviews))
        self.remove_samples.setEnabled(bool(counts[-1]))
        habits = state.habits()
        pairs = [" → ".join(key.split("/")[1:]) for key in sorted(habits, key=habits.get, reverse=True)
                 if habits[key] >= 2]
        self.habit.setText("常见发音偏差\n" + "  ·  ".join(pairs[:3]) if pairs else
                           "仅在本机学习\n可随时查看和清除")
        self.list.clear()
        for lesson in lessons:
            title = lesson.word
            if lesson.variants:
                title += "    ·    曾听成 " + "、".join(v.heard for v in lesson.variants)
            kind = "单字" if len(lesson.word) == 1 else "词语"
            detail = f"朗读练习   ·   {kind} {lesson.singles} 次   ·   例句 {lesson.sentences} 次   ·   发音 {len(lesson.samples)} 组"
            if lesson.links:
                detail += f"   ·   连读 {len(lesson.links)} 组"
            stat = "可复习" if lesson.review else "已练习"
            item = QListWidgetItem(title + "\n" + detail)
            item.setSizeHint(QSize(15, 65))
            item.setData(Qt.UserRole, "reading/" + lesson.word)
            item.setData(Qt.UserRole + 1, (title, detail, stat, "book"))
            item.setToolTip(item.text())
            self.list.addItem(item)
        for entry in rows:
            name = entry.app or "所有应用"
            if entry.dialect:
                name = state.dialects[entry.dialect].name + "  ·  " + name
            stat = f"权重 {entry.weight():.1f}" if state.cfg["weight"] else "等权"
            if not entry.times:
                title = "保留 " + entry.old + "    ·    跳过 " + entry.new
            else:
                title = entry.old + "  →  " + entry.new
            source = "手动" if entry.manual == entry.times and entry.times else ("手动和自动" if entry.manual else "自动")
            detail = f"{name}   ·   {source}   ·   确认 {entry.times} 次   ·   改回 {entry.misses} 次   ·   发音 {len(entry.samples)} 组"
            item = QListWidgetItem(title + "     " + stat + "\n" + detail)
            item.setSizeHint(QSize(15, 65))
            item.setData(Qt.UserRole, entry.key)
            item.setData(Qt.UserRole + 1, (title, detail, stat, "mic" if entry.samples else "learn"))
            item.setToolTip(item.text())
            self.list.addItem(item)
        self.profile_list()
        self.filter()
