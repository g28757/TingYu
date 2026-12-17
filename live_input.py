"""Send coalesced revisions only while the original editor retains focus.

The Windows helper owns the binding. The GUI owns utterance order and the last
acknowledged string. Losing a binding is terminal. Never retry a possibly
delivered edit, reactivate a window or retarget an outstanding utterance.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
import re
import time

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

import desktop

ROOT = Path(__file__).resolve().parent
WRITER = ROOT / "TingYuInput.exe"
if not WRITER.is_file() and (ROOT / "InputWriter.cpp").is_file():
    WRITER = ROOT / "work" / "TingYuInput.exe"

REASON = {
    "FOCUS": "原输入框已失焦",
    "CLOSED": "原输入框已关闭或不可用",
    "UNSAFE": "无法安全定位原输入框",
    "CHANGED": "原文字或光标位置已改变",
    "INITIAL": "开始听写时的光标位置已改变",
    "SELECT": "原输入框不支持选中草稿",
    "VERIFY": "未能确认原草稿的选区",
    "TIMEOUT": "原输入框响应超时",
    "CONFLICT": "此输入框无法安全修正草稿",
    "REFUSED": "原输入框未确认写入",
    "FAILED": "本次听写未能完全定稿",
}


def clean(text):
    # Never send a control key, tab, line break or submission shortcut.
    return re.sub(r"[\x00-\x1f\x7f\u2028\u2029]", " ", text.replace("\r\n","\n"))


def units(text):
    return len(text.encode("utf-16-le")) // 2


def encode(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii") if text else "-"


def prefix(a, b):
    if a.startswith(b):
        return b
    if b.startswith(a):
        return a
    return a[:next(i for i,(x,y) in enumerate(zip(a,b)) if x!=y)]


def agreed(previous, current):
    """For append-only fields wait for agreement, keeping the variable end back."""
    common = prefix(previous,current).rstrip()
    if not common:
        return ""
    if common[-1].isascii() and common[-1].isalnum():
        # Do not lock in half of an English word.
        if len(common)==len(current) or current[len(common)].isalnum() and current[len(common)].isascii():
            common = re.sub(r"[a-zA-Z0-9_]+$", "", common)
    elif common == current:
        common = common[:-1]
    return common.rstrip(" ，。！？,.!?、；;：:")


def delta(sent, desired, replace):
    """Make one checked UTF-16 suffix edit. No whole-field replacement."""
    keep = len(prefix(sent,desired))
    if keep != len(sent) and not replace:
        return None
    tail = sent[keep:]
    check = sent[max(0,keep-32):]
    add = desired[keep:]
    if units(check)>4096 or units(add)>4096:
        return None
    return f"WRITE {units(tail)} {encode(check)} {encode(add)}"


@dataclass
class Turn:
    number: int
    live: bool
    hotkey: bool
    preview: str = ""
    confirmed: str = ""
    agreed: str = ""
    closed: bool = False
    trace: object = None
    guarded: bool = False

    def change(self, text, protected):
        if self.closed or not self.live:
            return
        text = clean(text)
        if text != self.preview:
            self.agreed = agreed(self.preview,text)
        self.preview = text
        self.guarded = protected

    def value(self, replace, selected):
        if self.closed or not self.live or selected:
            return self.confirmed
        candidate = self.preview if replace else ("" if self.guarded else self.agreed)
        return candidate if candidate.startswith(self.confirmed) else self.confirmed


def compose(turns, replace, selected):
    """Consecutive presses into a single field stay in spoken order."""
    parts=[]
    for turn in turns:
        part = turn.value(replace,selected)
        if part:
            parts.append(part)
        # An empty predecessor with no preview must not be overtaken. If the
        # field is append-only, its next turn waits for the preceding final.
        if not turn.closed and (not replace or not part):
            break
    return "".join(parts)


class Channel(QObject):
    """A single helper, at most one outstanding request, and the newest desired edit."""
    def __init__(self, manager, target, cursor):
        super().__init__(manager)
        self.manager, self.target = manager, target
        self.cursor = cursor
        self.position = cursor
        self.turns = []
        # A new press may refer to a different editor sharing this HWND. Do
        # not combine its text with the preceding hold until UIA confirms it.
        self.waiting = []
        self.probing = None
        self.checked = 0.
        self.deferred_at = 0.
        self.sent = ""
        self.mode = ""
        self.selected = False
        self.inflight = None
        self.closed = False
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(lambda: self.stop("TIMEOUT"))
        self.defer = QTimer(self, interval=35, singleShot=True)
        self.defer.timeout.connect(self.flush)
        self.client = QProcess(self)
        self.client.setProgram(str(manager.writer))
        self.client.readyReadStandardOutput.connect(self.reply)
        self.client.finished.connect(self.exited)
        self.client.errorOccurred.connect(lambda *_: self.stop("REFUSED"))
        self.reap = QTimer(self, interval=500, singleShot=True)
        self.reap.timeout.connect(self.client.kill)

    def open(self):
        t = self.target
        args = (t.window,t.pid,t.focus,t.thread,t.edit_pid,t.edit_thread,
                int(self.cursor is not None),*(self.cursor or (0,0,0)),t.input_stamp)
        self.client.start()
        self.request("BIND "+" ".join(map(str,args)))

    def request(self, command):
        if self.closed:
            return
        # A final, a deferred edit or a bind can arrive between focus polls.
        if desktop.focus_target()!=self.target:
            self.stop("FOCUS")
            return
        # Slow rich-text providers can acknowledge selection and insertion
        # separately. Only the isolated helper waits. Capture never stalls.
        self.timer.start(6400 if command.startswith("WRITE ") else 2500)
        data = (command+"\n").encode("ascii")
        if self.client.write(data)!=len(data):
            self.stop("REFUSED")

    def reply(self):
        while not self.closed and self.client.canReadLine():
            fields = bytes(self.client.readLine(128)).decode("ascii","replace").strip().split()
            if len(fields)==2 and fields[0]=="STOP":
                self.stop(fields[1])
                return
            if (not self.mode and len(fields) in (2,3) and fields[0]=="READY" and
                    fields[1] in ("EDIT","RANGE","PLAIN","STABLE")):
                self.mode = fields[1]
                self.selected = fields[2:]==["SELECTED"]
            elif fields==["SAME"] and self.probing is not None:
                if self.probing:
                    _,turn=self.waiting.pop(0)
                    self.turns.append(turn)
                self.probing=None
            elif fields==["OK"] and self.inflight is not None:
                if self.cursor is not None:
                    lo,hi,length=self.cursor
                    end=lo+units(self.inflight)
                    self.position=(end,end,length-hi+end)
                self.sent, self.inflight = self.inflight, None
                self.selected = False
                if any(t.closed for t in self.turns):
                    self.manager.changed.emit()
            else:
                self.stop("REFUSED")
                return
            self.timer.stop()
            self.checked=time.monotonic()
            self.flush()

    def probe(self):
        if (self.closed or not self.mode or self.cursor is not None or
                self.inflight is not None or self.probing is not None):
            return
        self.probing=bool(self.waiting)
        self.request("CHECK "+str(self.waiting[0][0].input_stamp) if self.probing else "CHECK")

    def flush(self):
        if (self.closed or not self.mode or self.inflight is not None or
                self.probing is not None or not self.turns):
            return
        if self.waiting:
            self.probe()
            return
        replace = self.mode in ("EDIT","RANGE")
        desired = compose(self.turns,replace,self.selected)
        if not replace and not desired.startswith(self.sent) and not all(t.closed for t in self.turns):
            # A changed hypothesis might still settle on the prefix already
            # sent. Only a conflicting final should trigger manual recovery.
            desired = self.sent
        if self.sent != desired:
            if not self.manager.can_send(self.turns[-1].hotkey):
                self.deferred_at=self.deferred_at or time.monotonic()
                if time.monotonic()-self.deferred_at>2.5:
                    self.stop("TIMEOUT")
                    return
                self.defer.start()
                return
            self.deferred_at=0.
            command = delta(self.sent,desired,replace)
            if not command:
                self.stop("CONFLICT")
                return
            self.inflight = desired
            self.request(command)
            return
        # Observe only an acknowledged final at the caret, never the replaceable
        # drafts. If a subsequent hold has already written, skip the older trace.
        turn=self.turns[-1]
        if turn.trace and turn.confirmed and self.sent.endswith(turn.confirmed):
            trace,turn.trace=turn.trace,None
            self.manager.committed(self.target,trace,self.cursor==(0,0,0) and self.sent==turn.confirmed)
        if all(t.closed for t in self.turns):
            self.stop()

    def exited(self,*_):
        if not self.closed:
            self.reply()
            self.stop("REFUSED")
        self.deleteLater()

    def stop(self,reason=""):
        if self.closed:
            return
        self.closed=True
        abort=reason or self.timer.isActive() or self.probing is not None
        self.timer.stop()
        self.defer.stop()
        self.manager.detach(self,reason)
        self.turns.clear()
        self.waiting.clear()
        self.sent=self.inflight=None
        if self.client.state()!=QProcess.NotRunning:
            if abort:
                self.client.kill()
            else:
                self.client.closeWriteChannel()
                self.reap.start()
        else:
            self.deleteLater()


class Delivery(QObject):
    """Each press binds once. Losing focus permanently ends that hold's writes."""
    changed = Signal()

    def __init__(self,parent,can_send,committed,manual,*,writer=None):
        super().__init__(parent)
        self.writer=writer or WRITER
        self.can_send=can_send
        self.committed=committed
        self.manual=manual
        self.channels={}
        self.active={}
        self.stopped={}
        self.watch=QTimer(self,interval=60)
        self.watch.timeout.connect(self.check_focus)

    def bind(self,number,target,hotkey,live):
        turn=Turn(number,live,hotkey)
        if self.check_focus()!=target:
            self.reject(turn,"FOCUS")
            return
        self.attach(target,turn)

    def finishing(self):
        """Closed holds whose last edit has not yet been acknowledged."""
        pending=set()
        for channel in self.channels.values():
            sent=channel.sent
            for turn in channel.turns:
                if turn.closed and sent.startswith(turn.confirmed):
                    sent=sent[len(turn.confirmed):]
                else:
                    if turn.closed:
                        pending.add(turn.number)
                    sent=""
            pending.update(t.number for _,t in channel.waiting if t.closed)
            if channel.inflight is not None and all(t.closed for t in channel.turns):
                pending.add(channel.turns[-1].number)
        return pending

    def attach(self,target,turn):
        number=turn.number
        channel=self.channels.get(target)
        if channel is not None and (channel.target.thread!=target.thread or
                                    channel.target.edit_thread!=target.edit_thread or
                                    channel.target.edit_pid!=target.edit_pid):
            channel.stop("CLOSED")
            channel=None
        if channel is None or (channel.cursor is not None and channel.inflight is None):
            try:
                cursor=desktop.native_cursor(target)
            except RuntimeError:
                if channel:
                    channel.stop("UNSAFE")
                self.reject(turn,"UNSAFE")
                return
            if channel and channel.position!=cursor:
                # The user deliberately began a new hold at another position
                # within this edit. Do not drag the older draft to that caret.
                channel.stop("CHANGED")
                channel=None
        if channel is None:
            if not self.writer.is_file():
                self.reject(turn,"REFUSED")
                return
            channel=self.channels[target]=Channel(self,target,cursor)
        if not turn.closed:
            self.active[number]=(channel,turn)
        if channel.turns and channel.cursor is None:
            channel.waiting.append((target,turn))
            channel.flush()
            return
        channel.turns.append(turn)
        if len(channel.turns)==1:
            channel.open()
        else:
            channel.flush()
        if not channel.closed:
            self.watch.start()

    def reject(self,turn,reason):
        if not turn.closed:
            self.stopped[turn.number]=reason
        elif turn.confirmed:
            self.manual(turn.number,turn.confirmed,REASON[reason])

    def check_focus(self):
        foreground=desktop.focus_target()
        for channel in list(self.channels.values()):
            if channel.target!=foreground:
                channel.stop("FOCUS")
            elif channel.cursor is None and time.monotonic()-channel.checked>=.15:
                channel.probe()
        return foreground

    def preview(self,number,text,protected=False):
        if number in self.active:
            channel,turn=self.active[number]
            turn.change(text,protected)
            channel.flush()

    def segment(self,number,text,trace):
        if number in self.active:
            channel,turn=self.active[number]
            turn.confirmed=clean(text)
            turn.trace=trace
            channel.flush()

    def finish(self,number,text,failed=False):
        reason=self.stopped.pop(number,"")
        if reason and text:
            self.manual(number,text,REASON.get(reason,REASON["REFUSED"]))
        item=self.active.pop(number,None)
        if item:
            channel,turn=item
            if failed:
                channel.stop("FAILED")
                if text:
                    self.manual(number,text,REASON["FAILED"])
                return
            turn.confirmed=clean(text)
            turn.closed=True
            channel.flush()

    def detach(self,channel,reason):
        if self.channels.get(channel.target) is channel:
            self.channels.pop(channel.target)
        if not self.channels:
            self.watch.stop()
        acknowledged=channel.sent
        for turn in channel.turns:
            pending=self.active.pop(turn.number,None)
            if reason and pending:
                self.stopped[turn.number]=reason
            if turn.closed and acknowledged.startswith(turn.confirmed):
                acknowledged=acknowledged[len(turn.confirmed):]
            elif reason and turn.closed and turn.confirmed:
                self.manual(turn.number,turn.confirmed,REASON.get(reason,REASON["REFUSED"]))
        for target,turn in channel.waiting:
            # No character of these holds has ever been offered to the old
            # writer. Bind only with their own original press and input stamp.
            pending=self.active.pop(turn.number,None)
            if reason and (pending or turn.closed):
                if reason in ("FOCUS","CHANGED") and desktop.focus_target()==target:
                    self.attach(target,turn)
                else:
                    self.reject(turn,reason if reason in REASON else "REFUSED")
        self.changed.emit()

    def cancel(self):
        self.watch.stop()
        for channel in list(self.channels.values()):
            channel.stop()
        self.stopped.clear()
        self.active.clear()

    def shutdown(self):
        self.cancel()
        for client in self.findChildren(QProcess):
            if client.state()!=QProcess.NotRunning:
                client.kill()
                client.waitForFinished(300)
