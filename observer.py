"""Short, bounded observations of successful dictation writes using Windows TextPattern."""
from __future__ import annotations

import base64
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
import re
import time
import unicodedata

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

import desktop
from learning import Trace
from phonetics import close_sound, same_sound

_BOUND = re.compile(r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z .+#'-]{0,23}\Z")
_SENSITIVE = re.compile(
    r"密码|口令|密钥|验证码|动态码|银行卡|身份证|安全码|助记词|登录码|"
    r"\b(?:password|passphrase|pin|secret|otp|token|cvv|api[-_ ]?key)\b|"
    r"@|https?://|www\.|\\|[0-9][\s-]*(?:[0-9][\s-]*){3}|[a-z0-9_+-]{26,}", re.I)
_CJK = re.compile(r"[\u3400-\u9fff]+")
_ASCII = re.compile(r"[a-z]+(?:[ .+#'-][a-z]*)*", re.I | re.ASCII)
_ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:[.'-][A-Za-z]+)*|.", re.S)
MAX_AGE = 45.
STABLE = 1.45
ROOT = Path(__file__).resolve().parent


def _u16(text):
    return len(text.encode("utf-16-le")) // 2


def eligible(text):
    return (2 <= _u16(text) <= 220 and not _SENSITIVE.search(text)
            and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in text))


def _safe_pair(old, new, terms):
    if not _BOUND.fullmatch(old) or not _BOUND.fullmatch(new) or old == new:
        return False
    if _CJK.fullmatch(old) and _CJK.fullmatch(new):
        return len(old) <= 8 and close_sound(old, new)
    a = re.sub("[^a-z]", "", old.casefold())
    b = re.sub("[^a-z]", "", new.casefold())
    if _ASCII.fullmatch(old) and _ASCII.fullmatch(new):
        compact = min(len(a), len(b))
        return (compact >= 2 and max(len(old.split()), len(new.split())) <= 3 and
                (a == b or (compact >= 3 and SequenceMatcher(None, a, b).ratio() >= .67)))
    # Mixed-script transliterations are only accepted for an already declared term.
    return (new.casefold() in terms and 1 < len(old) <= 10 and
            bool(_CJK.fullmatch(old) or _ASCII.fullmatch(old)))


def edits(trace: Trace, changed: str, terms=()):
    """Extract a few local substitutions. Reject appends, fresh messages and arbitrary rewrites."""
    original = trace.text
    if (original == changed or not eligible(original) or not eligible(changed)
            or abs(_u16(original) - _u16(changed)) > 8):
        return []
    # A literal reversal of a known rewrite is unambiguous, even when the two
    # expressions have different lengths or share only a suffix. Never turn
    # arbitrary edits into a fresh dialect translation.
    if trace.dialect:
        for change in trace.changes:
            a, b = change.start, change.start + len(change.after)
            if (change.dialect == trace.dialect and original[a:b] == change.after and
                    original[:a] + change.before + original[b:] == changed):
                return [trace.edit(a, change.after, change.before, "external")]
        for old, new in trace.known:
            if not (_CJK.fullmatch(old) and _CJK.fullmatch(new) and max(len(old), len(new)) <= 12):
                continue
            for match in re.finditer(old, original):
                if (len(original) - len(old) >= 2 and
                        original[:match.start()] + new + original[match.end():] == changed):
                    return [trace.edit(match.start(), old, new, "external")]
    a, b = list(_ENGLISH_WORD.finditer(original)), list(_ENGLISH_WORD.finditer(changed))
    before = [s[0] for s in a]
    after = [s[0] for s in b]
    matcher = SequenceMatcher(a=before, b=after, autojunk=False)
    blocks = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    if not blocks or len(blocks) > 3:
        return []
    answers = []
    protected = {t.casefold() for t in terms}
    for op, i, j, x, y in blocks:
        if op != "replace":
            continue
        old, new = "".join(before[i:j]), "".join(after[x:y])
        pos = a[i].start()
        while old and new and old[0] == new[0] == " ":
            old, new, pos = old[1:], new[1:], pos + 1
        old, new = old.rstrip(), new.rstrip()
        if not _safe_pair(old, new, protected):
            continue
        # Require unchanged context around a short diff, never a wholesale replacement.
        left = min(pos, b[x].start())
        right = min(len(original) - a[j-1].end(), len(changed) - b[y-1].end())
        if left + right < (1 if len(original) <= 4 else 2):
            continue
        # Keep bilingual and ordinary spelling corrections independent of the dialect.
        regional = trace.dialect if _CJK.fullmatch(old) and _CJK.fullmatch(new) and not (
            len(old) == len(new) and all(same_sound(a, b) for a, b in zip(old, new))) else ""
        edit = trace.edit(pos, old, new, "external", dialect=regional)
        if edit.valid():
            answers.append(edit)
    return answers


def _changed(text, lead, tail, encoded):
    data = text.encode("utf-16-le")
    if lead < 0 or tail < 0 or (lead + tail) * 2 > len(data):
        raise ValueError("invalid span")
    delta = base64.b64decode(encoded, validate=True).decode("utf8")
    return (data[:2*lead].decode("utf-16-le") + delta
            + data[len(data) - 2*tail:].decode("utf-16-le"))


@dataclass
class Observation:
    trace: Trace
    terms: tuple
    since: float
    ready: bool = False
    pending: str = ""
    modified: float = 0.
    applied: tuple = ()

    def stage(self, new, now):
        self.pending = new
        self.modified = now

    def settle(self, now):
        if not self.pending or now - self.modified < STABLE:
            return []
        current = tuple(edits(self.trace, self.pending, self.terms))
        self.pending = ""
        result = [e for e in current if e not in self.applied]
        for prior in self.applied:
            if prior in current or prior.undo:
                continue
            # A user undo within the observation period is negative evidence, not a new rule.
            text = prior.text[:prior.pos] + prior.new + prior.text[prior.pos + len(prior.old):]
            result.append(replace(prior, text=text, old=prior.new, new=prior.old, sound="", undo=True))
        self.applied = current
        return result


class Observer(QObject):
    learned = Signal(object)
    status = Signal(str)

    def __init__(self, parent=None, reader=None):
        super().__init__(parent)
        self.reader = reader or ROOT / "TingYuRange.exe"
        if reader is None and not self.reader.is_file() and (ROOT / "RangeReader.cpp").is_file():
            self.reader = ROOT / "work" / "TingYuRange.exe"
        self.target = None
        self.observations = {}
        self.serial = 0
        self.process = None
        self.outstanding = 0
        self.last_reply = 0.
        self.timer = QTimer(self, interval=320)
        self.timer.timeout.connect(self.tick)

    def observe(self, target, trace, profile, empty=False):
        if (not profile.observe or not trace.app or trace.app != profile.app
                or not isinstance(target, desktop.Target) or not eligible(trace.text)
                or desktop.focus_target() != target or desktop.application_name(target) != trace.app):
            return
        if not self.reader.is_file():
            self.status.emit("缺少输入框读取组件")
            return
        if self.target and self.target != target:
            self.reset()
        if self.process is None:
            self.target = target
            client = self.process = QProcess(self)
            client.setProgram(str(self.reader))
            client.readyReadStandardOutput.connect(lambda: self.read(client))
            client.finished.connect(lambda *_: self.ended(client))
            client.errorOccurred.connect(lambda *_: self.ended(client))
            client.start()
            self.last_reply = time.monotonic()
            self.timer.start()
        while len(self.observations) >= 6:
            number = next(iter(self.observations))
            self.drop(number)
        self.serial += 1
        self.observations[self.serial] = Observation(trace, tuple(profile.terms), time.monotonic())
        encoded = base64.b64encode(trace.text.encode()).decode("ascii")
        self.send(f"BEGIN {self.serial} {target.window} {target.pid} {target.focus} {encoded} {int(empty)}")

    def ended(self, client):
        if self.process is client:
            self.reset("输入框暂不支持学习")
        client.deleteLater()

    def send(self, command):
        if self.process:
            if not self.outstanding:
                self.last_reply = time.monotonic()
            self.outstanding += 1
            self.process.write((command + "\n").encode("ascii"))

    def read(self, client):
        if self.process is not client:
            return
        while client.canReadLine():
            line = bytes(client.readLine(2048)).rstrip(b"\r\n").split(b" ")
            if line[0] == b"OK":
                self.outstanding = max(0, self.outstanding - 1)
                self.last_reply = time.monotonic()
                continue
            try:
                key = int(line[1])
                item = self.observations.get(key)
                if not item:
                    continue
                if line[0] == b"END":
                    self.observations.pop(key, None)
                    if not self.observations:
                        self.reset("观察已结束" if item.ready else "此输入框不支持自动学习")
                        return
                elif line[0] == b"READY":
                    item.ready = True
                    self.status.emit("仅观察刚输入的片段")
                elif line[0] == b"EDIT" and item.ready:
                    new = _changed(item.trace.text, int(line[2]), int(line[3]), line[4])
                    if not eligible(new):
                        self.drop(key)
                    else:
                        item.stage(new, time.monotonic())
            except (IndexError, ValueError, UnicodeError):
                self.reset("已停止观察")
                return

    def drop(self, key):
        self.observations.pop(key, None)
        self.send(f"DROP {key}")

    def tick(self):
        now = time.monotonic()
        if not self.target or desktop.focus_target() != self.target:
            self.reset()
            return
        if self.outstanding:
            if now - self.last_reply > 3.:
                self.reset("输入框响应超时，已停止观察")
            return
        feedback = []
        for key, item in list(self.observations.items()):
            if now - item.since >= MAX_AGE:
                self.drop(key)
                continue
            if item.ready:
                feedback.extend(item.settle(now))
        if feedback:
            self.learned.emit(feedback)
        if not self.observations:
            self.reset()
        else:
            self.send("POLL")

    def reset(self, message=""):
        self.timer.stop()
        self.observations.clear()
        self.target = None
        self.outstanding = 0
        client, self.process = self.process, None
        if client:
            if client.state() != QProcess.NotRunning:
                client.kill()
            else:
                client.deleteLater()
        self.status.emit(message)
