"""TingYu desktop, tray and non-activating dictation panel. UI runs on the Qt thread."""
import math
import re
import time
from functools import lru_cache

from PySide6.QtCore import QEvent, Qt, QTimer, QSize, QRectF, Signal, QPointF, QThreadPool, QPropertyAnimation, QSignalBlocker
from PySide6.QtGui import (
    QColor, QCursor, QFont, QIcon, QLinearGradient, QPainter, QPixmap,
    QPainterPath, QPen, QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon,
    QStyle, QStyleOptionComboBox, QStylePainter, QVBoxLayout, QWidget, QSlider, QGraphicsDropShadowEffect,
)

from memory import DEFAULT_TRANSPARENCY, MAX_TRANSPARENCY

BLUE = "#0067c0"
INK = "#1b1b1b"
MUTED = "#606060"
# Windows 11 ships the Segoe Fluent Icons font. Keep glyphs vector-sharp at
# fractional display scale factors and inherit the system's disabled states.
ICONS = {
    "play": 0xE768, "pause": 0xE769, "sound": 0xE767,
    "dialect": 0xE774, "refresh": 0xE72C,
    "mic": 0xE720, "stop": 0xE71A, "book": 0xE8F1, "settings": 0xE713,
    "copy": 0xE8C8, "send": 0xE751, "edit": 0xE70F, "delete": 0xE74D,
    "plus": 0xE710, "arrow": 0xE72A, "history": 0xE81C, "key": 0xE765,
    "search": 0xE721, "chip": 0xE945, "down": 0xE70D, "model": 0xE930,
    "learn": 0xE8BC, "app": 0xE71D, "shield": 0xEA18, "tune": 0xE9E9,
}


@lru_cache(maxsize=96)
def icon(name, color=INK):
    glyph = chr(ICONS[name])
    font = QFont("Segoe Fluent Icons")
    font.setPixelSize(64)
    pix = QPixmap(68, 68)
    pix.fill(Qt.transparent)
    with QPainter(pix) as p:
        p.setPen(QColor(color))
        p.setFont(font)
        p.drawText(pix.rect(), Qt.AlignCenter, glyph)
    return QIcon(pix)


@lru_cache(maxsize=1)
def app_icon():
    result = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 80, 96, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        with QPainter(pix) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.scale(size / 100, size / 100)
            p.setPen(Qt.NoPen)
            grad = QLinearGradient(17, 0, 78, 100)
            grad.setColorAt(0, QColor("#55c6ff"))
            grad.setColorAt(.53, QColor("#206dff"))
            grad.setColorAt(1, QColor("#654ae9"))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(2, 2, 96, 96), 24, 24)
            p.setBrush(Qt.white)
            for i, h in enumerate((20, 42, 64, 32, 48, 22)):
                p.drawRoundedRect(QRectF(16 + i * 12, 50 - h / 2, 8, h), 4, 4)
        result.addPixmap(pix)
    return result


STYLE = """
QWidget { color:#1b1b1b; font-family:"Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI"; font-size:14px; }
QMainWindow,QDialog,QWidget#base { background:#f3f3f3; }
QStackedWidget#pages { background:#f9f9f9; border-top-left-radius:8px; border-top:1px solid #e5e5e5; border-left:1px solid #e5e5e5; }
QFrame#card { background:#fff; border:1px solid #e5e5e5; border-radius:8px; }
QFrame#line { background:#ededed; }
QSlider::groove:horizontal {height:4px; background:#c9c9c9; border-radius:2px;}
QSlider::sub-page:horizontal {background:#0067c0; border-radius:2px;}
QSlider::handle:horizontal {background:#0067c0; width:12px; border:4px solid white; border-radius:10px; margin:-8px 0;}
QSlider::handle:horizontal:hover {background:#005daa; border-color:#eef7ff;}
QSlider::handle:horizontal:focus {border-color:#d7eaff;}
QSlider::handle:horizontal:pressed {background:#004982;}
QLabel { background:transparent; }
QLabel#title { font-size:27px; font-weight:600; }
QLabel#section { font-size:15px; font-weight:600; }
QLabel#sub { font-size:12px; color:#606060; }
QPushButton { background:transparent; border:1px solid transparent; padding:5px 11px; border-radius:4px; min-height:20px; }
QPushButton:hover { background:rgba(0,0,0,9); }
QPushButton:pressed { background:rgba(0,0,0,16); }
QPushButton:focus { border-color:#777; }
QPushButton:disabled { color:#999; }
QPushButton#nav { text-align:left; padding:7px 12px; }
QPushButton#nav:focus { border-color:transparent; }
QPushButton#nav:checked { background:rgba(0,0,0,12); }
QPushButton#nav:checked:hover { background:rgba(0,0,0,17); }
QPushButton#tab { padding:6px 12px; color:#555; border-radius:5px; }
QPushButton#tab:checked { background:#e4effa; color:#005ea6; font-weight:600; }
QPushButton#tab:hover:!checked { background:rgba(0,0,0,12); }
QPushButton#main { background:#0067c0; padding:5px 15px; color:white; border-bottom:1px solid #005dad; }
QPushButton#main:hover { background:#1975c5; }
QPushButton#main:pressed { background:#3183ca; }
QPushButton#main:disabled { background:#c0c0c0; border-color:#c0c0c0; }
QPushButton#danger { background:#c42b1c; padding:5px 15px; color:white; border-bottom:1px solid #a62517; }
QPushButton#danger:hover { background:#cf4033; }
QPushButton#soft { background:white; border:1px solid #dedede; border-bottom-color:#cfcfcf; }
QPushButton#soft:hover { background:#f5f5f5; }
QPushButton#soft:disabled { background:#fafafa; color:#a8a8a8; }
QPushButton#quiet { color:#606060; padding:5px 8px; }
QPushButton#quiet:disabled { color:#999; }
QLineEdit,QComboBox { background:white; border:1px solid #dedede; border-bottom:1px solid #8a8a8a; border-radius:4px; padding:5px 11px; min-height:20px; selection-background-color:#0067c0; selection-color:white; }
QLineEdit:focus,QComboBox:focus { border-bottom:2px solid #0067c0; padding-bottom:4px; }
QComboBox { border-bottom:1px solid #cfcfcf; padding-right:24px; }
QComboBox:disabled { color:#8c8c8c; background:#f6f6f6; border-color:#e9e9e9; }
QComboBox::drop-down { border:none; width:24px; }
QComboBox::down-arrow { image:none; width:0; height:0; }
QPlainTextEdit { background:white; border:none; font-size:18px; selection-background-color:#0067c0; selection-color:white; }
QListWidget,QScrollArea { background:transparent; border:none; outline:0; }
QListWidget::item { border-radius:4px; padding:0 10px; }
QListWidget::item:hover { background:#f5f5f5; }
QListWidget::item:selected { background:#edf3fa; color:#1b1b1b; }
QMenu,QComboBox QAbstractItemView { background:white; color:#1b1b1b; padding:5px; border:1px solid #e5e5e5; selection-background-color:#edf3fa; selection-color:#1b1b1b; }
QMenu::item { padding:6px 16px; border-radius:4px; }
QMenu::item:selected { background:#f3f3f3; }
QMenu::separator { height:1px; background:#e5e5e5; margin:4px; }
QScrollBar:vertical { background:transparent; width:6px; margin:0; }
QScrollBar::handle:vertical { background:#b5b5b5; border-radius:3px; min-height:30px; }
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical { height:0; }
QToolTip { color:#1b1b1b; background:#fff; border:1px solid #dedede; padding:4px; }
"""


def box(parent, horizontal=False, margin=0, gap=0):
    layout = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    layout.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    layout.setSpacing(gap)
    return layout


def label(text, role="", parent=None):
    widget = QLabel(text, parent)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(role)
    return widget


def button(text, role="", name=None, color=INK, callback=None):
    widget = QPushButton((" " if name and text else "") + text)
    widget.setObjectName(role)
    widget.setCursor(Qt.PointingHandCursor)
    if callback:
        widget.clicked.connect(lambda _=False: callback())
    if name:
        widget.setIcon(icon(name, color))
        widget.setIconSize(QSize(16, 16))
    return widget


def mark(name, color=MUTED, size=18):
    widget = label("")
    widget.setPixmap(icon(name, color).pixmap(QSize(size, size), QApplication.primaryScreen().devicePixelRatio()))
    return widget


def card(outer, stretch=0, margin=16):
    panel = QFrame()
    panel.setObjectName("card")
    outer.addWidget(panel, stretch)
    return box(panel, margin=margin)


def divider(outer):
    line = QFrame()
    line.setObjectName("line")
    line.setFixedHeight(1)
    outer.addWidget(line)


class HoldButton(QPushButton):
    """Keep the press alive during a drag and pair every start with one end."""
    started = Signal()
    ended = Signal()

    def __init__(self):
        super().__init__()
        self.held = False
        self.setObjectName("main")
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(16, 16))
        self.setToolTip("按住按钮说话，松开结束听写")
        self.setAutoRepeat(False)
        self.pressed.connect(self._begin)
        self.released.connect(self._finish)

    def hitButton(self, pos):
        # QAbstractButton normally emits released on leaving the button and
        # pressed on re-entry. Qt's implicit mouse grab lasts until button-up.
        return self.held or super().hitButton(pos)

    def _begin(self):
        if not self.held:
            self.held = True
            self.started.emit()

    def _finish(self):
        if self.held:
            self.held = False
            self.setDown(False)
            self.ended.emit()

    def event(self, event):
        if self.held and (event.type() in (QEvent.WindowDeactivate, QEvent.FocusOut,
                                          QEvent.Hide, QEvent.UngrabMouse)
                          or (event.type() == QEvent.EnabledChange and not self.isEnabled())):
            self._finish()
        return super().event(event)


class Switch(QCheckBox):
    def __init__(self, title, callback):
        super().__init__()
        self.setFixedSize(40, 20)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(title)
        self.clicked.connect(callback)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            if self.isChecked():
                p.setBrush(QColor(BLUE))
                p.drawRoundedRect(self.rect(), 10, 10)
                p.setBrush(Qt.white)
            else:
                p.setPen(QColor("#606060"))
                p.drawRoundedRect(QRectF(.5, .5, 39, 19), 10, 10)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#606060"))
            p.drawEllipse(24 if self.isChecked() else 4, 4, 12, 12)


class Combo(QComboBox):
    opening = Signal()

    def showPopup(self):
        self.opening.emit()
        super().showPopup()

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.ElideRight, self.width() - 62)
        with QStylePainter(self) as p:
            p.drawComplexControl(QStyle.CC_ComboBox, option)
            p.drawControl(QStyle.CE_ComboBoxLabel, option)
            icon("down").paint(p, self.width() - 25, (self.height() - 12) // 2, 12, 12)


class Word(QLabel):
    def __init__(self, text):
        super().__init__(text)
        self.setTextFormat(Qt.PlainText)
        self.setToolTip(text)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def resizeEvent(self, event):
        self.setText(self.fontMetrics().elidedText(self.toolTip(), Qt.ElideRight, self.width()))
        super().resizeEvent(event)


class Wave(QWidget):
    def __init__(self, small=False):
        super().__init__()
        self.small = small
        self.level = 0.
        if small:
            self.setFixedSize(38, 30)
        else:
            self.setFixedHeight(80)
        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.update)

    def animate(self, active):
        if active:
            self.timer.start()
        else:
            self.timer.stop()
        self.update()

    def paintEvent(self, _):
        w, h = self.width(), self.height()
        count = 7 if self.small else 61
        step = 5 if self.small else min(7, (w - 4) / count)
        origin = w / 2 - step * (count - 1) / 2
        t = time.monotonic() * 6 if self.timer.isActive() else 0
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            grad = QLinearGradient(origin, 0, w - origin, 0)
            for i, color in enumerate(("#a3d7fa", "#148dc7", "#0067c0", "#1680cd", "#b3e3ff")):
                grad.setColorAt(i / 4, QColor(color))
            p.setBrush(QColor(BLUE) if self.small else grad)
            for i in range(count):
                x = i - (count - 1) / 2
                a = .6 + .4 * math.sin(.85 * x + t)
                if self.small:
                    size = 4 + 23 * a * (.1 + .9 * self.level)
                    thick = 3.
                else:
                    # A shallow envelope keeps quiet syllables visible at the edges.
                    y = .22 + .78 * math.cos(.27 * x - t * .25) ** 2
                    amp = (.28 + .72 * self.level) if t else .95
                    size = 3.5 + 75 * y * math.exp(-(x / 17) ** 2) * (.5 + .5 * a) * amp
                    thick = 3.5
                p.drawRoundedRect(QRectF(origin + i * step - thick / 2, (h - size) / 2, thick, size), 2, 2)


class SpeechGlyph(QWidget):
    """Live sound level when held. A rotating arc indicates decoding after release."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(44, 44)
        self.level = self.envelope = 0.
        self.listening = False
        self.opening = False
        self.dark = True
        self.timer = QTimer(self, interval=33)
        self.timer.timeout.connect(self.tick)

    def animate(self, listening, active, opening=False):
        self.listening = listening
        self.opening = opening
        if active and not self.timer.isActive():
            self.timer.start()
        elif not active:
            self.timer.stop()
            self.envelope = 0.
        self.update()

    def tick(self):
        target = min(1., self.level * 1.8)
        self.envelope += (target - self.envelope) * (.58 if target > self.envelope else .20)
        self.update()

    def paintEvent(self, _):
        phase = time.monotonic()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            gradient = QLinearGradient(3, 10, 41, 30)
            if self.opening:
                colors = ("#ffdb88", "#ffb869", "#ffd9b6") if self.dark else ("#a64700", "#b56700", "#c65500")
            elif self.listening:
                colors = ("#70efaf", "#47e8b1", "#7feced") if self.dark else ("#007e52", "#008762", "#007c83")
            else:
                colors = ("#63f1ed", "#72c1ff", "#bc9aff") if self.dark else ("#008fa7", "#126ada", "#7853d8")
            for offset, color in zip((0., .5, 1.), colors):
                gradient.setColorAt(offset, QColor(color))
            if not self.listening:
                track = QRectF(5,5,34,34)
                p.setPen(QPen(QColor(183,210,255,40) if self.dark else QColor(44,86,175,35), 2.2))
                p.drawEllipse(track)
                pen = QPen(gradient,2.4)
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                p.drawArc(track, int(-phase*260 % 360 * 16),
                          int((116 + 42*math.sin(phase*4)) * 16))
            p.setPen(Qt.NoPen)
            p.setBrush(gradient)
            shape = (.14,.42,.82,.55,1.,.72,.48,.60,.2) if self.listening else (.5,1.,.64)
            pitch, width = (4.65, 2.95) if self.listening else (5., 3.)
            for i, gain in enumerate(shape):
                x = 22 + (i-(len(shape)-1)/2)*pitch
                pulse = .5 + .5*math.sin(phase*7 + i*1.42)
                if self.listening:
                    height = 4 + gain * (4 + self.envelope * 28) * (.57 + .66*pulse)
                else:
                    height = 4 + gain * (7 + 4*pulse)
                p.drawRoundedRect(QRectF(x-width/2,22-height/2,width,height),width/2,width/2)


class StopButton(QPushButton):
    def __init__(self):
        super().__init__()
        self.dark = True
        self.setFixedSize(38,38)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("结束听写")
        self.setToolTip("结束听写")

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            alpha = 92 if self.isDown() else (64 if self.underMouse() else 31)
            p.setPen(QPen(QColor(255,152,163,78) if self.dark else QColor(191,31,60,45), 1))
            p.setBrush(QColor(255,94,117,alpha) if self.dark else QColor(226,32,62,alpha-10))
            p.drawEllipse(QRectF(1,1,36,36))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ff8e9c" if self.dark else "#cc2a47"))
            size = 11 if self.isDown() else 13
            p.drawRoundedRect(QRectF(19-size/2,19-size/2,size,size),3,3)


class Island(QWidget):
    """A no-activate tool window lets the editor below keep its keyboard focus."""
    stop = Signal()
    sampled = Signal(int,object)

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint |
                        Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("听屿 · 听写")
        self.setWindowIcon(app_icon())
        self.started = None
        self.transparency = DEFAULT_TRANSPARENCY
        self.demo_timer = QTimer(self, interval=1800, singleShot=True)
        self.demo_timer.timeout.connect(self.hide)
        self.clock = QTimer(self, interval=200)
        self.clock.timeout.connect(self._elapsed)
        row = box(self, True, (30, 13, 32, 17), 14)
        self.wave = SpeechGlyph()
        row.addWidget(self.wave)
        column = box(None, gap=2)
        column.setAlignment(Qt.AlignVCenter)
        row.addLayout(column, 1)
        header = box(None, True, gap=9)
        column.addLayout(header)
        self.state = label("")
        header.addWidget(self.state)
        self.detail = label("")
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        header.addWidget(self.detail, 1)
        self.queue_status = label("")
        header.addWidget(self.queue_status)
        self.preview = label("")
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        column.addWidget(self.preview)
        for text in (self.state, self.detail, self.preview):
            halo = QGraphicsDropShadowEffect(text)
            halo.setOffset(0, 0)
            halo.setBlurRadius(4)
            text.setGraphicsEffect(halo)
        self.end = StopButton()
        self.end.clicked.connect(self.stop.emit)
        row.addWidget(self.end)
        self.setFixedHeight(102)
        self.dark = None
        self._set_dark(self._system_dark())
        self._generation = 0
        self._sampling = False
        self.theme_timer = QTimer(self,interval=900)
        self.theme_timer.timeout.connect(self._sample)
        self.sampled.connect(self._apply_sample,Qt.QueuedConnection)
        self.fade = QPropertyAnimation(self,b'windowOpacity',self)
        self.fade.setDuration(145)
        self.fade.setStartValue(.05)
        self.fade.setEndValue(1.)

    @staticmethod
    def _system_dark():
        return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark

    def _set_dark(self,dark):
        if self.dark == dark:
            return
        self.dark = self.end.dark = self.wave.dark = dark
        for text in (self.state, self.detail, self.preview):
            text.graphicsEffect().setColor(QColor(0, 4, 12, 228) if dark else QColor(255, 255, 255, 248))
        detail, ink, badge, fill = (
            ('#d9e5fa','#fafbff','#e1ddff','rgba(163,145,255,40)') if dark else
            ('#424e64','#101921','#53449b','rgba(117,89,205,26)'))
        self._heading()
        self.detail.setStyleSheet(f'font:12px "Segoe UI","Microsoft YaHei UI";color:{detail};')
        self.preview.setStyleSheet(f'font:16px "Microsoft YaHei UI";color:{ink};')
        self.queue_status.setStyleSheet(f'font:12px "Microsoft YaHei UI";color:{badge};'
                                        f'background:{fill};border-radius:8px;padding:1px 8px;')
        self.end.update()
        self.wave.update()
        self.update()

    def _heading(self):
        if self.wave.opening:
            ink = "#ffd891" if self.dark else "#8c4600"
        elif self.wave.listening:
            ink = "#84efbd" if self.dark else "#006247"
        else:
            ink = "#99dcff" if self.dark else "#006296"
        self.state.setStyleSheet(f'font:600 12px "Microsoft YaHei UI";color:{ink};')

    def _sample(self):
        if self._sampling or not self.isVisible():
            return
        import desktop
        generation, handle = self._generation, int(self.winId())
        self._sampling = True

        def measure():
            try:
                level = desktop.page_brightness(handle)
            except Exception:
                level = None
            try:
                self.sampled.emit(generation,level)
            except RuntimeError:
                pass  # Window closed while the display was being sampled.
        QThreadPool.globalInstance().start(measure)

    def _apply_sample(self,generation,level):
        self._sampling = False
        if generation != self._generation or not self.isVisible():
            return
        # Hysteresis keeps mixed pages and scrolling text from flashing.
        if level is None:
            self._set_dark(self._system_dark())
        elif level < 118 or level > 154:
            self._set_dark(level < 118)

    def _elapsed(self):
        if self.started is not None:
            seconds = int(time.monotonic() - self.started)
            self.detail.setText(f"{seconds//60:02d}:{seconds%60:02d}")

    def set_transparency(self, value):
        self.transparency = max(0, min(MAX_TRANSPARENCY, value))
        self.update()

    def present(self, recording, pending, text, ready=True, *, demo=False, using_builtin=False):
        self.demo_timer.stop()
        listening, opening = recording and ready, recording and not ready
        changed = (listening, opening) != (self.wave.listening, self.wave.opening)
        self.wave.animate(listening, recording or pending, opening)
        if changed:
            self._heading()
        if listening and self.started is None:
            self.started = time.monotonic()
            self._elapsed()
            self.clock.start()
        elif not listening:
            self.clock.stop()
            self.started = None
            self.detail.clear()
        if not recording and not pending and not demo:
            self.hide()
            return
        if not self.isVisible():
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            area = screen.availableGeometry()
            self.setFixedWidth(min(488, area.width() - 12))
            self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 14)
            native = QApplication.platformName() == 'windows' and not self.testAttribute(Qt.WA_DontShowOnScreen)
            if native:
                self.setWindowOpacity(.05)
            self.show()
            if native:
                self._sample()
                self.theme_timer.start()
                self.fade.start()
        # Preserve the chosen background transparency. When a fast device
        # already delivered audio the ready indication need not finish fading in.
        if listening and self.fade.state() == QPropertyAnimation.Running:
            self.fade.stop()
            self.setWindowOpacity(1.)
        if QApplication.platformName() == 'windows' and not self.testAttribute(Qt.WA_DontShowOnScreen):
            import desktop
            desktop.ensure_shown(int(self.winId()), activate=False)
        self.end.setVisible(recording)
        self.state.setText("麦克风启动中" if opening else "内置麦补开头" if listening and using_builtin
                           else "正在聆听" if listening else "正在转写")
        self.queue_status.setText(f"待处理 {pending} 段" if recording else f"{pending} 段")
        self.queue_status.setVisible(bool(pending))
        if not recording:
            self.detail.setText("可继续按住说话" if text else "")
        if demo:
            self.state.setText("悬浮窗预览")
            self.detail.setText(f"透明度 {self.transparency}%")
            self.demo_timer.start()
        self.layout().activate()
        hint = "请稍候，声波变绿再开口" if opening else text or ("可以说话了" if listening else "可继续按住说话")
        self.preview.setText(self.preview.fontMetrics().elidedText(
            hint.replace("\n", " "), Qt.ElideLeft, max(0,self.preview.width()-2)))

    def hideEvent(self, event):
        self.demo_timer.stop()
        self._generation += 1
        self.theme_timer.stop()
        self.fade.stop()
        self.clock.stop()
        self.wave.animate(False,False)
        self.started = None
        super().hideEvent(event)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            body = QRectF(self.rect()).adjusted(14.5, 11.5, -14.5, -18.5)
            shell = QPainterPath()
            shell.addRoundedRect(body, 19, 19)
            p.setPen(Qt.NoPen)
            # Clip the shadow out of the panel, retaining real backdrop transparency.
            outside = QPainterPath()
            outside.addRect(QRectF(self.rect()))
            # Adjust the surface only. Do not fade the text, glyphs or stop button.
            alpha = round(255 * (100 - self.transparency) / 100)
            strength = min(1., alpha / 174)
            p.save()
            p.setClipPath(outside.subtracted(shell))
            for i in range(13,0,-1):
                p.setBrush(QColor(5,11,27,round((7 if self.dark else 5)*strength*(1-i/14)**1.3)))
                p.drawRoundedRect(body.adjusted(-i,4-i,i,4+i),19+i,19+i)
            p.restore()
            tint = QLinearGradient(body.topLeft(),body.bottomRight())
            edge = alpha - round(min(alpha, 255 - alpha) * .055)
            middle = min(255, alpha + (alpha - edge) // 2)
            tint.setColorAt(0, QColor(12,28,50,edge) if self.dark else QColor(224,241,255,edge))
            tint.setColorAt(.45, QColor(12,17,30,middle) if self.dark else QColor(251,253,255,middle))
            tint.setColorAt(1, QColor(22,20,42,edge) if self.dark else QColor(243,241,255,edge))
            p.fillPath(shell,tint)
            glow = QRadialGradient(QPointF(50,body.top()+4),120)
            glow.setColorAt(0,QColor(76,179,247,round((36 if self.dark else 21)*strength)))
            glow.setColorAt(1,QColor(90,125,230,0))
            p.fillPath(shell,glow)
            p.setOpacity(.40 + .60 * strength)
            rim = QLinearGradient(body.topLeft(),body.bottomLeft())
            rim.setColorAt(0,QColor(231,246,255,82) if self.dark else QColor(255,255,255,190))
            rim.setColorAt(.50,QColor(214,225,255,39) if self.dark else QColor(123,150,191,66))
            rim.setColorAt(1,QColor(220,230,255,56) if self.dark else QColor(93,118,155,70))
            p.setPen(QPen(rim,1))
            p.setBrush(Qt.NoBrush)
            p.drawPath(shell)


class Sheet(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(395)
        self.body = box(self, margin=24, gap=12)
        self.body.addWidget(label(title, "section"))

    def actions(self, confirm, danger=False):
        row = box(None, True, gap=8)
        row.addStretch()
        row.addWidget(button("取消", callback=self.reject))
        ok = button(confirm, "danger" if danger else "main", callback=self.accept)
        ok.setDefault(not danger)
        row.addWidget(ok)
        self.body.addSpacing(6)
        self.body.addLayout(row)
        return ok


class RuleSheet(Sheet):
    def __init__(self, parent, old, new, selected, rules, application="", region=""):
        super().__init__(parent, "纠正并记住" if selected else ("编辑词条" if old else "添加词条"))
        self.body.addWidget(label("识别成"))
        self.source = QLineEdit(old)
        self.source.setReadOnly(selected)
        self.body.addWidget(self.source)
        self.body.addWidget(label("希望输入" if selected else "自动改为"))
        self.target = QLineEdit(new)
        if selected and region:
            self.target.setPlaceholderText("填写你想要的普通话书面写法")
        self.body.addWidget(self.target)
        self.mode = Combo()
        if selected and region and re.search(r"[\u3400-\u9fff]", old):
            self.mode.addItem("方言学习 · " + region, "dialect")
        self.mode.addItem("按语境判断 · 所有应用", "smart")
        if application:
            self.mode.addItem("按语境判断 · 仅 " + application, "app")
        self.mode.addItem("固定替换 · 所有应用", "fixed")
        if selected:
            self.body.addWidget(label("下次遇到时"))
            self.body.addWidget(self.mode)
        if not selected or old in rules:
            self.mode.setCurrentIndex(self.mode.findData("fixed"))
        note = label("", "sub")
        self.body.addWidget(note)
        save = self.actions("记住")

        def validate():
            a, b = self.source.text().strip(), self.target.text().strip()
            exists = a in rules and (a != old or selected)
            if self.mode.currentData() == "dialect":
                note.setText("已有固定词条，固定写法优先。" if exists
                             else "只在当前方言下学习，结合语境判断。")
            elif self.mode.currentData() != "fixed":
                note.setText("已有固定词条，会优先使用固定写法。" if exists
                             else "结合前后文判断，同音词可以保留不同写法。")
            else:
                note.setText("已有相同的原词，保存后将更新这条记忆。" if exists else "遇到原词时始终替换，不区分使用场景。")
            too_long = selected and self.mode.currentData() != "fixed" and max(len(a),len(b)) > 64
            if too_long:
                note.setText("一次最多学习 64 个字，请选取较短的词语。")
            save.setEnabled(bool(a and b and a != b and not too_long))

        self.source.textChanged.connect(validate)
        self.target.textChanged.connect(validate)
        self.mode.currentIndexChanged.connect(validate)
        (self.target if old else self.source).setFocus()
        self.target.selectAll()
        validate()


class KeySheet(Sheet):
    """Pick without pressing the current global key combination."""
    def __init__(self, parent, current):
        super().__init__(parent, "全局快捷键")
        self.body.addWidget(label("选择 Win 可直接使用 Ctrl + Win，松开任意一键结束听写。", "sub"))
        row = box(None, True, gap=12)
        self.body.addLayout(row)
        self.modifiers = []
        for mod in ("Ctrl", "Alt", "Shift"):
            check = QCheckBox(mod)
            check.setChecked(mod in current.split("+"))
            self.modifiers.append(check)
            row.addWidget(check)
        row.addWidget(label("+"))
        self.key = Combo()
        self.key.addItems(["Win", "Space", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", *(f"F{i}" for i in range(1, 12))])
        self.key.setCurrentText(current.split("+")[-1])
        row.addWidget(self.key, 1)
        save = self.actions("保存")
        def configure():
            pair = self.key.currentText() == 'Win'
            for check in self.modifiers:
                check.setEnabled(not pair)
                if pair:
                    check.setChecked(check.text() == 'Ctrl')
            save.setEnabled(any(m.isChecked() for m in self.modifiers))
        self.key.currentTextChanged.connect(configure)
        for check in self.modifiers:
            check.toggled.connect(configure)
        configure()

    def shortcut(self):
        return "+".join([m.text() for m in self.modifiers if m.isChecked()] + [self.key.currentText()])


class Window(QMainWindow):
    toggle = Signal()
    hold_started = Signal()
    hold_ended = Signal()
    commit = Signal(str)
    remember = Signal(str, str)
    forget = Signal(str)
    settings_changed = Signal(dict)
    devices_requested = Signal()
    quit_requested = Signal()
    clear_history = Signal()
    recordings_requested = Signal()
    teach = Signal(object)
    learning_changed = Signal(str, object)
    practice_requested = Signal()
    reading_requested = Signal()
    voice_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("听屿")
        self.setWindowIcon(app_icon())
        self.setStyleSheet(STYLE)
        self.setMinimumSize(820, 550)
        self.resize(950, min(680, max(550, self.screen().availableGeometry().height() - 85)))
        self.recording = self.listening = self.processing = self.available = False
        self.using_builtin = False
        self._inputs = None
        self.pending = 0
        self.pending_copy = {}
        self.rules = {}
        self.settings = {}
        self.scope_for = lambda text, pos: ""
        self.island = Island()
        self.island.stop.connect(self.toggle.emit)
        base = QWidget()
        base.setObjectName("base")
        self.setCentralWidget(base)
        row = box(base, True)
        aside = QWidget()
        aside.setFixedWidth(204)
        aside.setObjectName("sidebar")
        row.addWidget(aside)
        side = box(aside, margin=(6, 18, 6, 18), gap=4)
        brand = box(None, True, (12, 0, 0, 0), 10)
        logo = label("")
        logo.setPixmap(app_icon().pixmap(QSize(34, 34), self.devicePixelRatioF()))
        brand.addWidget(logo)
        name = box(None)
        word = label("听屿")
        word.setStyleSheet("font-size:16px; font-weight:600;")
        name.addWidget(word)
        name.addWidget(label("本地语音输入", "sub"))
        brand.addLayout(name, 1)
        side.addLayout(brand)
        side.addSpacing(16)
        self.pages = QStackedWidget()
        self.pages.setObjectName("pages")
        self.nav = []
        for index, (title, glyph, build) in enumerate((
                ("听写台", "mic", self._studio),
                ("记忆词典", "book", self._dictionary),
                ("个人学习", "learn", self._learning),
                ("设置", "settings", self._preferences))):
            nav = button(" " + title, "nav", glyph, callback=lambda i=index: self._go(i))
            nav.setFocusPolicy(Qt.TabFocus)
            nav.setCheckable(True)
            nav.setAutoExclusive(True)
            nav.setIconSize(QSize(17, 17))
            if index == 3:
                side.addStretch()
            side.addWidget(nav)
            self.nav.append((nav, glyph))
            page = QWidget()
            self.pages.addWidget(page)
            build(box(page, margin=(32, 26, 32, 28), gap=14), title)
        self.indicator = QFrame(self.nav[0][0])
        self.indicator.setStyleSheet("background:#0067c0;border-radius:1px;")
        self.indicator.setGeometry(0, 10, 3, 16)
        side.addSpacing(12)
        info = box(None, margin=(14, 0, 8, 0), gap=5)
        machine = box(None, True, gap=7)
        self.dot = label("")
        self.dot.setFixedSize(8, 8)
        machine.addWidget(self.dot)
        self.state = label("")
        self.state.setStyleSheet("font-size:13px; font-weight:600;")
        machine.addWidget(self.state, 1)
        info.addLayout(machine)
        self.engine = label("", "sub")
        self.engine.setWordWrap(True)
        info.addWidget(self.engine)
        side.addLayout(info)
        row.addWidget(self.pages, 1)
        self._go(0)
        self._tray()
        self._toast()
        self.set_devices([(-1, "系统默认")])
        self.set_models([("qwen", "Qwen3-ASR 1.7B")])
        self.set_settings(dict(hotkey="Ctrl+Win", device=-1, model="qwen", auto_insert=True, history=True))
        self.set_engine("正在加载本地模型…", False)
        self.set_text("")
        self.set_history([])
        self.set_rules({})

    def _go(self, index):
        self.pages.setCurrentIndex(index)
        if index == 3:
            self.devices_requested.emit()
        for i, (nav, glyph) in enumerate(self.nav):
            nav.setChecked(i == index)
            if i == index:
                self.indicator.setParent(nav)
                self.indicator.show()

    def _studio(self, layout, title):
        row = box(None, True, gap=6)
        layout.addLayout(row)
        row.addWidget(label(title, "title"), 1)
        self.reading_button = button("朗读练习", "quiet", "book", BLUE, self.reading_requested.emit)
        self.reading_button.setToolTip("练习中英文常用词、专业例句和自己的发音")
        row.addWidget(self.reading_button)
        self.region_link = button("方言", "quiet", "dialect", BLUE, self._regions)
        row.addWidget(self.region_link)
        self.keys = button("", "quiet", "key", MUTED, callback=lambda: self._go(3))
        self.keys.setToolTip("更改全局快捷键")
        row.addWidget(self.keys)
        self.start = HoldButton()
        self.start.started.connect(self.hold_started.emit)
        self.start.ended.connect(self.hold_ended.emit)
        row.addWidget(self.start)
        editor = card(layout, 6, (16, 16, 16, 12))
        self.copy_bar = QFrame()
        self.copy_bar.setStyleSheet("QFrame {background:#fff4ce;border-radius:6px;} QLabel {color:#694600;}")
        warning = box(self.copy_bar, True, (10, 3, 5, 3), 4)
        self.copy_note = label("", "sub")
        self.copy_note.setTextFormat(Qt.PlainText)
        self.copy_note.setMinimumWidth(0)
        warning.addWidget(self.copy_note, 1)
        self.copy_result = button("复制全文", "quiet", "copy", INK, self._copy_pending)
        warning.addWidget(self.copy_result)
        warning.addWidget(button("忽略", "quiet", callback=self._dismiss_pending))
        editor.addWidget(self.copy_bar)
        self.copy_bar.hide()
        self.stack = QStackedWidget()
        editor.addWidget(self.stack, 1)
        welcome = QWidget()
        self.stack.addWidget(welcome)
        idle = box(welcome, gap=13)
        idle.addStretch()
        self.wave = Wave()
        idle.addWidget(self.wave)
        self.prompt = label("")
        self.prompt.setAlignment(Qt.AlignCenter)
        self.prompt.setStyleSheet("color:#606060;")
        idle.addWidget(self.prompt)
        idle.addStretch()
        self.editor = QPlainTextEdit()
        self.editor.setAccessibleName("听写文字，可直接编辑")
        self.editor.setTabChangesFocus(True)
        self.editor.textChanged.connect(self._toolbar)
        self.editor.selectionChanged.connect(self._toolbar)
        self.stack.addWidget(self.editor)
        editor.addSpacing(9)
        divider(editor)
        tools = box(None, True, (0, 11, 0, 0), 5)
        editor.addLayout(tools)
        self.learn = button("标记纠错", "", "edit", INK, self._correct)
        self.learn.setToolTip("选中识别错误的文字，纠正并加入记忆词典")
        tools.addWidget(self.learn)
        self.queue_status = label("", "sub")
        self.queue_status.setStyleSheet("color:#0067c0; padding-left:6px;")
        tools.addWidget(self.queue_status)
        self.profile_hint = label("", "sub")
        tools.addWidget(self.profile_hint)
        tools.addStretch()
        self.copy = button("复制", "", "copy", INK, self._copy)
        tools.addWidget(self.copy)
        self.send = button("输入", "soft", "send", INK, lambda: self.commit.emit(self.editor.toPlainText()))
        self.send.setToolTip("将当前文字输入到之前的目标窗口")
        tools.addWidget(self.send)
        history = box(None, True, (1, 4, 0, 0))
        layout.addLayout(history)
        history.addWidget(label("最近听写", "section"), 1)
        self.recordings_button = button("录音回放", "soft", "play", BLUE, self.recordings_requested.emit)
        self.recordings_button.setToolTip("对比原声与识别用音频、试听新版处理或核对文字。录音合计最多 10 GB。")
        history.addWidget(self.recordings_button)
        history.addSpacing(7)
        self.clear = button("清空文字", "quiet", "delete", MUTED, self._clear)
        history.addWidget(self.clear)
        past = card(layout, 4, 9)
        self.history = QListWidget()
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.history.setTextElideMode(Qt.ElideRight)
        self.history.setIconSize(QSize(16, 16))
        self.history.setSpacing(1)
        self.history.itemClicked.connect(self._load)
        self.history.itemActivated.connect(self._load)
        past.addWidget(self.history)
        self.history_hint = label("")
        self.history_hint.setAlignment(Qt.AlignCenter)
        self.history_hint.setStyleSheet("color:#606060;")
        past.addWidget(self.history_hint)

    def _load(self, item):
        if self.recording or self.processing:
            return
        self.set_text(item.data(Qt.UserRole))
        self.editor.setFocus()

    def _copy(self):
        QApplication.clipboard().setText(self.editor.toPlainText())
        self.notify("已复制到剪贴板")

    def keep_for_copy(self, number, text, reason):
        """Hold the final locally without refocusing the app or changing the clipboard."""
        if not text:
            return
        self.pending_copy[number] = (text,reason)
        if len(self.pending_copy)>30:
            self.pending_copy.pop(min(self.pending_copy))
        self._pending_state()
        self.notify(reason + "，已停止自动输入。请到听写台复制全文。")

    def _pending_state(self):
        self.copy_bar.setVisible(bool(self.pending_copy))
        if self.pending_copy:
            text,reason = self.pending_copy[min(self.pending_copy)]
            count = len(self.pending_copy)
            status = f"待复制 {count} 条" if count>1 else reason
            preview = self.copy_note.fontMetrics().elidedText(text.replace("\n"," "),Qt.ElideRight,150)
            self.copy_note.setText(f"{status}  ·  {preview}")
            self.copy_result.setToolTip("复制这次的完整定稿。原输入框可能保留了部分草稿。")
        else:
            self.copy_note.clear()

    def _copy_pending(self):
        if self.pending_copy:
            QApplication.clipboard().setText(self.pending_copy[min(self.pending_copy)][0])
            self._dismiss_pending()
            self.notify("已复制完整定稿，粘贴前请检查原输入框是否已有草稿")

    def _dismiss_pending(self):
        if self.pending_copy:
            self.pending_copy.pop(min(self.pending_copy))
        self._pending_state()

    def clear_pending_copy(self):
        self.pending_copy.clear()
        self._pending_state()

    def _clear(self):
        sheet = Sheet(self, "清空最近听写的文字？")
        sheet.body.addWidget(label("文字无法恢复。录音和记忆词典会保留。"))
        sheet.actions("清空", True)
        if sheet.exec():
            self.clear_history.emit()

    def _correct(self):
        cursor = self.editor.textCursor()
        picked = cursor.selectedText().replace("\u2029", "\n")
        word = picked.strip()
        if not word:
            self.editor.setFocus()
            self.notify("请先选中听写文字中需要纠正的部分")
            return
        if "\n" in word:
            self.notify("请选择同一行中的错词")
            return
        original = self.editor.toPlainText()
        # Qt positions count UTF-16 code units. Python indexes Unicode code points.
        at = len(original.encode("utf-16-le")[:2*cursor.selectionStart()].decode("utf-16-le"))
        at += len(picked) - len(picked.lstrip())
        profile = self.personal.data.region
        sheet = RuleSheet(self, word, self.rules.get(word, ""), True, self.rules,
                          self.scope_for(original, at), profile.name if profile else "")
        if sheet.exec():
            new = sheet.target.text().strip()
            if original == self.editor.toPlainText() and not self.recording and not self.processing:
                cursor.insertText(picked.replace(word, new, 1))
                self.editor.setTextCursor(cursor)
            self.teach.emit((original, at, word, new, sheet.mode.currentData()))

    def _toolbar(self):
        enabled = bool(self.editor.toPlainText().strip()) and not self.recording and not self.processing
        self.learn.setEnabled(enabled)
        self.send.setEnabled(enabled)
        self.copy.setEnabled(enabled)
        self.learn.setText(" 纠正并记住" if self.editor.textCursor().hasSelection() else " 标记纠错")

    def _dictionary(self, layout, title):
        header = box(None, True)
        layout.addLayout(header)
        header.addWidget(label(title, "title"), 1)
        header.addWidget(button("添加词条", "main", "plus", "white", self._rule))
        layout.addWidget(label("这里的词条始终替换。按语境判断的纠错记录可在「个人学习」中查看。", "sub"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索原词或纠正后的词语")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        panel = card(layout, 1, (16, 16, 16, 10))
        fields = box(None, True, (9, 0, 0, 12))
        fields.addWidget(label("识别成", "sub"), 1)
        fields.addSpacing(37)
        fields.addWidget(label("自动改为", "sub"), 1)
        fields.addSpacing(84)
        panel.addLayout(fields)
        divider(panel)
        self.words = QListWidget()
        self.words.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        panel.addWidget(self.words)
        self.word_hint = label("", "sub")
        self.word_hint.setAlignment(Qt.AlignCenter)
        panel.addWidget(self.word_hint, 1)

    def _rule(self, old=""):
        dialog = RuleSheet(self, old, self.rules.get(old, ""), False, self.rules)
        if dialog.exec():
            word = dialog.source.text().strip()
            corrected = dialog.target.text().strip()
            if old and old != word:
                self.forget.emit(old)
            self.search.clear()
            self.remember.emit(word, corrected)

    def _remove(self, old):
        target = self.rules[old]
        self.forget.emit(old)
        self.notify("已删除词条", lambda: self.remember.emit(old, target))

    def _filter(self):
        query = self.search.text().casefold().strip()
        visible = 0
        for i in range(self.words.count()):
            item = self.words.item(i)
            hide = query not in item.data(Qt.UserRole)
            item.setHidden(hide)
            visible += not hide
        self.words.setVisible(bool(visible))
        self.word_hint.setVisible(not visible)
        self.word_hint.setText("没有匹配的词条" if query else "添加固定词条后，每次听写都会使用你指定的写法。")

    def set_rules(self, rules):
        self.rules = dict(rules)
        self.words.clear()
        for old, new in self.rules.items():
            item = QListWidgetItem(self.words)
            item.setSizeHint(QSize(10, 52))
            item.setData(Qt.UserRole, (old + "\n" + new).casefold())
            pane = QWidget()
            row = box(pane, True, gap=4)
            for word in (old, new):
                field = Word(word)
                if word == new:
                    field.setStyleSheet("font-weight:600;")
                row.addWidget(field, 1)
                if word == old:
                    arrow = mark("arrow", BLUE)
                    arrow.setFixedWidth(30)
                    row.addWidget(arrow)
            for glyph, title, callback in (("edit", "编辑", self._rule), ("delete", "删除", self._remove)):
                action = button("", "quiet", glyph, MUTED, lambda f=callback, key=old: f(key))
                action.setToolTip(title)
                action.setAccessibleName(title + old)
                row.addWidget(action)
            self.words.setItemWidget(item, pane)
        self._filter()

    def _learning(self, layout, title):
        from learning_ui import LearningPanel
        self.personal = LearningPanel(self, layout, title)

    def _regions(self):
        self._go(2)
        self.personal.go(3)

    def set_learning(self, state, app):
        self.personal.refresh(state, app)
        name = state.region.name if state.region else "方言已关"
        self.region_link.setText(" " + self.region_link.fontMetrics().elidedText(name, Qt.ElideRight, 96))
        self.region_link.setToolTip("方言学习 · " + name)
        self.audio_mode.setCurrentIndex(self.audio_mode.findData(state.cfg["audio"]))
        self.voice_mode.setCurrentIndex(self.voice_mode.findData(state.cfg["voice"]))
        self.prosody.setChecked(state.cfg["prosody"])
        self.punctuation.setChecked(state.cfg["punctuation"])
        self._voice_state()
        self.set_application(state.profile(app))

    def _voice_state(self):
        from isolation import resolve
        mode = self.voice_mode.currentData()
        actual = resolve(mode, self.devices.currentText())
        if mode == "auto":
            hint = ("当前 DJI 麦克风使用近讲优先" if actual == "near" else "连接并选用 DJI Mic 后自动优先近讲")
        elif mode == "mine":
            hint = "可在「管理我的声音」中补录轻声、短句和常用口音"
        elif mode == "near":
            hint = "优先保留靠近麦克风的人声，降低远处说话声"
        else:
            hint = "保留麦克风拾取的所有人声"
        self.voice_hint.setText(hint)
        if actual != "off":
            dual = self.models.currentData()=="dual" and self.audio_mode.currentData()!="off"
            audio_hint = ("双模型分别识别筛选后的人声和自适应降噪版" if dual
                          else "使用筛选后的人声，避免再次降噪")
        else:
            audio_hint = {"off":"不额外处理麦克风信号", "strong":"强降噪可能削弱轻声或词尾，可切换回智能增强"}.get(
                self.audio_mode.currentData(),"随底噪调节，减轻风声、衣领摩擦和回声")
        self.audio_hint.setText(audio_hint)
        active = self.recording or self.processing
        self.audio_mode.setEnabled(not active and actual == "off")
        self.voice_mode.setEnabled(not active)
        self.manage_voice.setEnabled(not active)
        self.prosody.setEnabled(not active)
        self.punctuation.setEnabled(not active)
        if hasattr(self, "voice_choices"):
            self.voice_menu.setEnabled(not active)
            for key, action in self.voice_choices.items():
                action.setChecked(key == mode)

    def _ask_voice(self, index):
        key = self.voice_mode.itemData(index)
        # Commit only after enrollment or a successful profile write.
        self.voice_requested.emit(key)

    def set_application(self, profile):
        self.personal.set_application(profile)
        self.profile_hint.setText(("  " + profile.label + "词库") if profile.app else "")
        self.profile_hint.setToolTip(profile.app)

    def observation_status(self, message):
        self.personal.observed.setText(message)

    def _preferences(self, layout, title):
        layout.addWidget(label(title, "title"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        content.setStyleSheet("QWidget#settingsPage {background:#f9f9f9;}")
        content.setObjectName("settingsPage")
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        prefs = box(content, margin=(0, 0, 8, 0), gap=8)

        def option(panel, glyph, title, hint, control):
            row = box(None, True, (0, 8, 0, 8), 12)
            panel.addLayout(row)
            row.addWidget(mark(glyph, INK, 20))
            titles = box(None, gap=2)
            titles.addWidget(label(title))
            if hint:
                sub = hint if isinstance(hint, QLabel) else label(hint, "sub")
                sub.setWordWrap(True)
                titles.addWidget(sub)
            row.addLayout(titles, 1)
            row.addWidget(control)

        prefs.addWidget(label("听写", "section"))
        audio = card(prefs, margin=(20, 3, 20, 3))
        self.hotkey = button("", "soft", callback=self._shortcut)
        option(audio, "key", "全局快捷键", "按住快捷键说话，松开结束听写", self.hotkey)
        divider(audio)
        slider_row = QWidget()
        line = box(slider_row, True, gap=12)
        self.transparency = QSlider(Qt.Horizontal)
        self.transparency.setAccessibleName("悬浮窗透明度")
        self.transparency.setRange(0, MAX_TRANSPARENCY)
        self.transparency.setPageStep(5)
        self.transparency.setFixedSize(218, 32)
        self.transparency.setTracking(False)
        self.transparency.sliderMoved.connect(self._preview_transparency)
        self.transparency.valueChanged.connect(self._save_transparency)
        self.transparency_value = label("")
        self.transparency_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.transparency_value.setFixedWidth(44)
        line.addWidget(self.transparency)
        line.addWidget(self.transparency_value)
        option(audio, "app", "悬浮窗透明度", "向右拖动更透明，文字保持清晰", slider_row)
        divider(audio)
        self.devices = Combo()
        self.devices.setFixedWidth(284)
        self.devices.setMaxVisibleItems(10)
        self.devices.setAccessibleName("麦克风")
        self.devices.opening.connect(self.devices_requested.emit)
        self.devices.activated.connect(lambda index: self._change("device", self.devices.itemData(index)))
        self.device_hint = label("插拔时自动刷新", "sub")
        picker = QWidget()
        line = box(picker, True, gap=4)
        line.addWidget(self.devices)
        self.refresh_devices = button("", "quiet", "refresh", BLUE, self.devices_requested.emit)
        self.refresh_devices.setFixedSize(32, 32)
        self.refresh_devices.setAccessibleName("刷新麦克风列表")
        self.refresh_devices.setToolTip("刷新麦克风列表")
        line.addWidget(self.refresh_devices)
        option(audio, "mic", "麦克风", self.device_hint, picker)
        divider(audio)
        self.builtin_lead = Switch("内置麦补开头", lambda on: self._change("builtin_lead", on))
        self.lead_hint = label("", "sub")
        self.builtin_lead.setToolTip("仅按住听写时临时打开内置阵列，最多 1.5 秒。开头可能包含周围声音。")
        option(audio, "mic", "内置麦补开头", self.lead_hint, self.builtin_lead)
        divider(audio)
        from isolation import MODES as VOICE_MODES
        self.voice_mode = Combo()
        self.voice_mode.setFixedWidth(166)
        self.voice_mode.setAccessibleName("人声筛选")
        for mode, name in VOICE_MODES.items():
            self.voice_mode.addItem(name, mode)
        self.voice_mode.activated.connect(self._ask_voice)
        self.voice_hint = label("", "sub")
        self.manage_voice = button("录入我的声音", "soft", callback=lambda: self.voice_requested.emit("manage"))
        voice_picker = QWidget()
        voice_row = box(voice_picker, True, gap=8)
        voice_row.addWidget(self.manage_voice)
        voice_row.addWidget(self.voice_mode)
        option(audio, "shield", "人声筛选", self.voice_hint, voice_picker)
        divider(audio)
        from frontend import MODES
        self.audio_mode = Combo()
        self.audio_mode.setFixedWidth(166)
        self.audio_mode.setAccessibleName("麦克风增强")
        for mode, mode_name in MODES.items():
            self.audio_mode.addItem(mode_name, mode)
        self.audio_mode.activated.connect(lambda i: self.learning_changed.emit(
            "configure", ({"audio": self.audio_mode.itemData(i)},)))
        self.audio_hint = label("", "sub")
        option(audio, "tune", "麦克风增强", self.audio_hint, self.audio_mode)
        divider(audio)
        self.models = Combo()
        self.models.setFixedWidth(284)
        self.models.setAccessibleName("定稿模型")
        self.models.activated.connect(lambda index: self._change("model", self.models.itemData(index)))
        option(audio, "model", "定稿模型", "逐段生成最终文字", self.models)
        divider(audio)
        self.punctuation = Switch("中英文智能标点", lambda on: self.learning_changed.emit(
            "configure", ({"punctuation": on},)))
        option(audio, "edit", "中英文智能标点", "结合中英文标点模型和说话停顿，补充漏掉的标点", self.punctuation)
        divider(audio)
        self.prosody = Switch("语气辅助标点", lambda on: self.learning_changed.emit(
            "configure", ({"prosody": on},)))
        option(audio, "edit", "语气辅助标点", "结合中文句意和句尾升调进一步复核问号", self.prosody)
        divider(audio)
        self.auto = Switch("自动输入", lambda on: self._change("auto_insert", on))
        option(audio, "send", "自动输入", "只写入开始听写时的输入框。失焦后无法安全写入时，留在听写台。", self.auto)
        divider(audio)
        self.live = Switch("边说边写", lambda on: self._change("live_insert", on))
        option(audio, "edit", "边说边写", "先写入草稿，定稿时修正。部分输入框只支持追加稳定文字。", self.live)
        prefs.addSpacing(7)
        prefs.addWidget(label("隐私与设备", "section"))
        privacy = card(prefs, margin=(20, 3, 20, 3))
        option(privacy, "learn", "个人学习", "管理发音、应用词库和跨软件纠错",
               button("学习选项", "soft", callback=lambda: (self._go(2), self.personal.go(2))))
        divider(privacy)
        self.save_history = Switch("保存听写文字", lambda on: self._change("history", on))
        option(privacy, "history", "保存听写文字", "仅在本机加密保存最近 30 条文字", self.save_history)
        divider(privacy)
        self.save_recordings = Switch("保存听写录音", lambda on: self._change("recordings", on))
        self.save_recordings.setToolTip("关闭后停止保存新录音。可在听写台的「录音回放」中清空已有录音")
        option(privacy, "sound", "保存听写录音", "原声与识别用音频在本机加密，合计最多 10 GB。原声可能包含旁人。",
               self.save_recordings)
        divider(privacy)
        self.engine_detail = label("", "sub")
        self.engine_detail.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.engine_detail.setFixedWidth(285)
        self.engine_detail.setWordWrap(True)
        option(privacy, "chip", "本地识别引擎", "", self.engine_detail)
        prefs.addStretch()

    def _shortcut(self):
        sheet = KeySheet(self, self.settings["hotkey"])
        if sheet.exec():
            self._change("hotkey", sheet.shortcut())

    def _preview_transparency(self, value):
        self.transparency_value.setText(f"{value}%")
        self.island.set_transparency(value)
        if not (self.recording or self.processing) and self.transparency.isVisible():
            self.island.present(False, 0, "听写文字会显示在这里", demo=True)

    def _save_transparency(self, value):
        if value != self.settings.get("transparency"):
            self._change("transparency", value)
        self._preview_transparency(self.settings["transparency"])

    def _change(self, key, value):
        if key == "history" and not value and self.history.count():
            sheet = Sheet(self, "关闭保存并清空听写文字？")
            sheet.body.addWidget(label("文字无法恢复。录音和记忆词典会保留。"))
            sheet.actions("关闭并清空", True)
            if not sheet.exec():
                self.save_history.setChecked(True)
                return
        options = {**self.settings, key: value}
        self.set_settings(options)
        self.settings_changed.emit(options)

    def set_settings(self, settings):
        self.settings.update(settings)
        self.settings.setdefault("transparency", DEFAULT_TRANSPARENCY)
        self.settings.setdefault("recordings", True)
        self.settings.setdefault("builtin_lead", False)
        self.settings.setdefault("live_insert", True)
        value = self.settings["transparency"]
        with QSignalBlocker(self.transparency):
            self.transparency.setValue(value)
        self.transparency_value.setText(f"{value}%")
        self.island.set_transparency(value)
        keys = self.settings["hotkey"].replace("+", " + ")
        self.hotkey.setText(keys)
        self.keys.setText(" " + keys)
        self.auto.setChecked(self.settings["auto_insert"])
        self.live.setChecked(self.settings["live_insert"])
        self.live.setEnabled(self.auto.isChecked() and not (self.recording or self.processing))
        self.builtin_lead.setChecked(self.settings["builtin_lead"])
        self.save_history.setChecked(self.settings["history"])
        self.save_recordings.setChecked(self.settings["recordings"])
        self._select_device()
        self._select_model()
        self._history_label()
        self._prompt()

    def set_models(self, options: list[tuple[str, str]]):
        self.models.clear()
        for key, name in options:
            self.models.addItem(name, key)
            self.models.setItemData(self.models.count() - 1, name, Qt.ToolTipRole)
        self._select_model()

    def _select_model(self):
        # Settings may arrive before the backend reports the available models.
        key = self.settings.get("model", "qwen")
        self.models.setCurrentIndex(max(0, self.models.findData(key)))
        self.models.setToolTip(self.models.currentText())
        self.models.setEnabled(bool(self.models.count()) and not (self.recording or self.processing))
        self._voice_state()

    def set_devices(self, devices, *, inputs=None):
        self._inputs = inputs
        if devices == [(self.devices.itemData(i), self.devices.itemText(i))
                       for i in range(self.devices.count())]:
            self._lead_state()
            return
        view = self.devices.view()
        hover = view.currentIndex().data(Qt.UserRole) if view.isVisible() else None
        self.devices.clear()
        for key, name in devices:
            self.devices.addItem(name, key)
            self.devices.setItemData(self.devices.count() - 1, name, Qt.ToolTipRole)
        self._select_device()
        if view.isVisible():
            # Qt keeps the old popup height after a model change. Recompute it
            # in place without firing the opening signal or closing the menu.
            QComboBox.showPopup(self.devices)
            if hover is not None:
                index = self.devices.findData(hover)
                if index >= 0:
                    view.setCurrentIndex(self.devices.model().index(index, 0))

    def _select_device(self):
        index = self.devices.findData(self.settings.get("device", -1))
        self.devices.setCurrentIndex(max(0, index))
        self.devices.setToolTip(self.devices.currentText())
        self._lead_state()
        self._voice_state()
        if self.devices.count() == 1 and "未检测到" in self.devices.currentText():
            self.device_hint.setText("请连接麦克风")
        else:
            self.device_hint.setText("暂用系统默认，重连后恢复" if index < 0 else "插拔时自动刷新")

    def _lead_state(self):
        selected = self.settings.get("device", -1)
        pair = self._inputs and self._inputs.lead_for(selected)
        if not self.builtin_lead.isChecked():
            hint = "按住听写时用内置麦接开头，蓝牙麦就绪后切换。开头可能收进环境声。"
        elif pair:
            hint = "按住时两支麦同时启动，蓝牙麦就绪后关闭内置麦。开头可能收进环境声。"
        else:
            hint = "本次仅用所选麦克风。需选用蓝牙麦，并连接一支可识别的内置阵列。"
        self.lead_hint.setText(hint)

    def _history_label(self):
        self.history_hint.setText("听写完成后，最近的文字会显示在这里" if self.settings["history"] else "已关闭文字保存，可在设置中开启")

    def set_history(self, texts):
        self.history.clear()
        for text in texts:
            item = QListWidgetItem(icon("history", "#929cad"), "  " + " ".join(text.splitlines()))
            item.setSizeHint(QSize(10, 42))
            item.setData(Qt.UserRole, text)
            item.setToolTip("点击载入听写台")
            self.history.addItem(item)
        self.clear.setEnabled(bool(texts))
        self.history.setVisible(bool(texts))
        self.history_hint.setVisible(not texts)

    def set_engine(self, name, available):
        if self.engine_detail.text() == name and self.available == available:
            return
        self.available = available
        short_name = name.replace(" / ", "\n").replace(" + ", "\n").replace(" | ", "\n")
        self.engine.setText(short_name)
        self.engine.setToolTip(name)
        self.engine_detail.setText(name)
        self.state.setText("本地引擎就绪" if available else "引擎未就绪")
        self.dot.setStyleSheet("border-radius:4px;background:" + ("#20ba7a" if available else "#efa438") + ";")
        self._refresh()

    def set_level(self, level):
        self.island.wave.level = self.wave.level = max(0., min(float(level), 1.))

    def set_recording(self, active):
        self.set_capture_state(active, self.pending)

    def set_processing(self, active):
        self.set_capture_state(self.recording, max(1, self.pending) if active else 0, self.listening)

    def set_capture_state(self, recording: bool, pending: int, ready=True, *, using_builtin=False):
        """Pending counts released segments still awaiting recognition or output."""
        self.recording = bool(recording)
        self.listening = self.recording and bool(ready)
        self.using_builtin = self.listening and using_builtin
        self.pending = max(0, int(pending))
        self.processing = bool(self.pending)
        self._refresh()

    def _refresh(self):
        active = self.recording or self.processing
        phase = "内置麦补开头" if self.using_builtin else "正在聆听" if self.listening else "麦克风启动中"
        title = "按住听写"
        if self.recording:
            title = "启动中…" if not self.listening else "松开结束" if self.start.held else "正在听写"
        enabled = self.recording or self.available
        self.start.setEnabled(enabled and (not self.recording or self.start.held))
        self.start.setText(" " + title)
        self.start.setIcon(icon("stop" if self.recording else "mic", "white"))
        self.start.setObjectName("danger" if self.recording else "main")
        self.start.style().unpolish(self.start)
        self.start.style().polish(self.start)
        self.tray_toggle.setText("手动结束听写" if self.recording else "手动开始听写（再次点击结束）")
        self.tray_toggle.setEnabled(enabled)
        status = (f"{phase} · 待处理 {self.pending} 段" if self.recording
                  else f"正在整理 {self.pending} 段 · 可继续按住说话")
        self.queue_status.setText(status)
        self.queue_status.setVisible(self.processing)
        self.profile_hint.setVisible(not self.processing)
        self.learn.setVisible(not self.processing)
        self.tray_queue.setText(status)
        self.tray_queue.setVisible(self.processing)
        self.tray.setToolTip("听屿 · " + (status if self.processing else (
            phase if self.recording else "本地语音输入")))
        self.wave.animate(self.listening)
        self.history.setEnabled(not active)
        self.save_recordings.setEnabled(not active)
        self.recordings_button.setEnabled(not active)
        self.tray_recordings.setEnabled(not active)
        self.reading_button.setEnabled(not active)
        self.tray_reading.setEnabled(not active)
        self.personal.reading_button.setEnabled(not active)
        self.editor.setReadOnly(active)
        self.hotkey.setEnabled(not active)
        self.auto.setEnabled(not active)
        self.live.setEnabled(not active and self.auto.isChecked())
        self.devices.setEnabled(not self.recording)
        self.builtin_lead.setEnabled(not self.recording)
        self._voice_state()
        self.models.setEnabled(not active and bool(self.models.count()))
        self.personal.stack.widget(3).setEnabled(not active)
        self._toolbar()
        self._prompt()
        self._preview(self.editor.toPlainText())

    def _preview(self, text):
        # The held main button already has a live preview. Showing a second
        # top-level widget during this grab can cause a premature focus loss.
        if self.start.held:
            self.island.hide()
        else:
            self.island.present(self.recording, self.pending, text, self.listening,
                                using_builtin=self.using_builtin)

    def _prompt(self):
        if self.recording and not self.listening:
            hint = "麦克风启动中，请稍候…"
        elif self.using_builtin:
            hint = "可以说话了 · 内置麦补开头"
        elif self.listening:
            hint = "可以说话了，松开按钮结束" if self.start.held else "可以说话了"
        elif self.processing:
            hint = "文字会按听写顺序显示"
        elif not self.available:
            hint = "本地引擎暂未就绪"
        elif self.settings["auto_insert"] and self.settings.get("live_insert"):
            hint = "按住快捷键，看到绿色声波后开口，文字会写入原输入框"
        elif self.settings["auto_insert"]:
            hint = "按住快捷键，等麦克风就绪后说话，松开即可输入"
        else:
            hint = "按住快捷键说话，松开后文字会显示在这里"
        ink = "#006247" if self.listening else "#8c4600" if self.recording else "#606060"
        self.prompt.setStyleSheet(f"color:{ink};")
        self.prompt.setText(hint)

    def set_text(self, text):
        self.editor.setPlainText(text)
        self.stack.setCurrentIndex(int(bool(text)))
        self.editor.verticalScrollBar().setValue(self.editor.verticalScrollBar().maximum())
        self._preview(text)

    def _tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip("听屿 · 本地语音输入")
        self.menu = QMenu(self)
        self.menu.addAction("打开听屿", self.reveal)
        self.tray_reading = self.menu.addAction("朗读练习…", self.reading_requested.emit)
        self.tray_recordings = self.menu.addAction("录音回放…", self.recordings_requested.emit)
        from isolation import MODES
        self.voice_menu = self.menu.addMenu("人声筛选")
        self.voice_choices = {}
        for key, title in MODES.items():
            action = self.voice_menu.addAction(title)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, k=key: self.voice_requested.emit(k))
            self.voice_choices[key] = action
        self.voice_menu.addSeparator()
        self.voice_menu.addAction("管理我的声音…", lambda: self.voice_requested.emit("manage"))
        self.tray_toggle = self.menu.addAction("手动开始听写（再次点击结束）", self.toggle.emit)
        self.tray_queue = self.menu.addAction("")
        self.tray_queue.setEnabled(False)
        self.menu.addSeparator()
        self.menu.addAction("退出听屿", self.quit_requested.emit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(lambda reason: self.reveal() if reason in (
            QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        # At sign-in Explorer may still be starting. Qt will add the icon as
        # soon as the native notification area becomes available.
        if QApplication.platformName() == "windows" or QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def reveal(self):
        if self.pages.currentIndex() == 3:
            self.devices_requested.emit()
        if self.isMinimized():
            self.showNormal()
        self.show()
        target = QApplication.activeModalWidget() or self
        for view in ([self] if target is self else [self, target]):
            frame = view.frameGeometry()
            title = frame.adjusted(0, 0, 0, 36 - frame.height())
            if not any(title.intersected(screen.availableGeometry()).width() >= 80
                       for screen in QApplication.screens()):
                screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
                if screen:
                    area = screen.availableGeometry()
                    frame.moveCenter(area.center())
                    view.move(max(area.left(), frame.left()), max(area.top(), frame.top()))
            if QApplication.platformName() == "windows" and not view.testAttribute(Qt.WA_DontShowOnScreen):
                import desktop
                desktop.ensure_shown(int(view.winId()), activate=view is target)
        target.raise_()
        target.activateWindow()

    def closeEvent(self, event):
        if self.tray.isVisible():
            event.ignore()
            self.hide()
        else:
            self.quit_requested.emit()
            event.accept()

    def _toast(self):
        self.toast = QFrame(self)
        self.toast.setStyleSheet("QFrame{background:#e8f3ff;border:1px solid #bfddfa;border-radius:5px;} QLabel{border:none;} QPushButton{color:#0067c0;} QPushButton:hover{background:#d1e8ff;}")
        row = box(self.toast, True, (17, 9, 17, 9), 12)
        self.message = label("")
        self.message.setWordWrap(True)
        self.message.setMaximumWidth(495)
        row.addWidget(self.message)
        self.undo = button("撤销", callback=self._undo)
        row.addWidget(self.undo)
        self.toast.hide()
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.toast.hide)

    def _undo(self):
        self.toast.hide()
        if self.action:
            self.action()

    def notify(self, message, undo=None):
        if not self.isVisible() or self.isMinimized():
            self.tray.showMessage("听屿", message, QSystemTrayIcon.Information, 3000)
            return
        self.action = undo
        self.message.setText(message)
        self.undo.setVisible(bool(undo))
        self.toast.show()
        self.toast.adjustSize()
        self.toast.move((self.width() - self.toast.width()) // 2, self.height() - self.toast.height() - 35)
        self.toast.raise_()
        self.timeout.start(5000 if undo else 3000)
