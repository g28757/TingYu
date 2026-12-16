"""TingYu interactive client. Only this process has access to the microphone."""
from __future__ import annotations
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import os
import logging
from logging.handlers import RotatingFileHandler
import threading
import time
import ctypes
import hashlib
from dataclasses import dataclass, field

import pywintypes
from PySide6.QtCore import QObject, QTimer, Signal, Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

import desktop
import live_input
import ipc
import language
import frontend
from engine import MODEL_NAMES
from memory import Memory
from learning import Trace, Edit
from practice import Practice
from voice_ui import VoiceSetup
from recordings import Take
from replay_ui import Recordings
from observer import Observer
from stream import Detector, Session, SessionWorkers, join_parts
import ui

DATA = Path(os.environ['LOCALAPPDATA'])/'TingYu'


class Backend:
    def __init__(self, report):
        self.report = report
        self.local = None
        self.adaptive = False
        self.fusion_alignment = False
        self.vad = None
        self.last = None
        self.closed = threading.Event()

    def _describe(self, status):
        self.adaptive = bool(status.get("adaptive"))
        self.fusion_alignment = bool(status.get("fusion_alignment"))
        preview, final = status['preview'], status['final']
        labels = []
        if preview:
            labels.append('SenseVoice · '+preview.split('.')[0])
        if final:
            labels.append('Qwen3-ASR · '+final.split('.')[0])
        if self.vad is not None and getattr(self.vad, 'device', '').startswith('NPU'):
            labels.append('语音检测 · NPU')
        enabled = bool(status['loaded'] and (preview or final) and self.vad is not None)
        message = '\n'.join(labels) or ('引擎加载失败' if status['loaded'] else '正在加载模型…')
        if not status['loaded']:
            message = '正在加载模型…'
        modes = tuple(m for m in status.get('models',['qwen']) if m in MODEL_NAMES)
        if (message,enabled,modes) != self.last:
            self.last = message,enabled,modes
            self.report(message, enabled, modes)

    def start(self):
        try:
            try:
                from vad_npu import Detector as NpuDetector
                self.vad = NpuDetector(DATA/'vad-cache')
            except Exception:
                logging.exception("NPU speech detector unavailable")
                self.vad = Detector()
            if ipc.service_pid():
                while not self.closed.is_set():
                    try:
                        status = ipc.request('status')
                        self._describe(status)
                        if status['loaded'] and not (status['preview'] or status['final']):
                            break
                    except Exception:
                        if not ipc.service_pid():
                            break
                        self.report("正在连接服务…", False, ())
                        self.last = None
                    self.closed.wait(5 if self.last and self.last[1] else .55)
            if self.closed.is_set():
                return
            # Standalone mode for source checkout or if the machine service isn't available.
            from engine import Engine
            self.local = Engine(DATA/'cache')
            loader = threading.Thread(target=self.local.load, daemon=True)
            loader.start()
            while loader.is_alive() and not self.closed.wait(.6):
                self._describe(self.local.status())
            if not self.closed.is_set():
                status = self.local.status()
                status['loaded'] = True
                self._describe(status)
        except Exception:
            logging.exception("Engine setup failed")
            self.report('启动失败，请重启听屿', False, ())

    def process(self, kind, data):
        if self.local is not None:
            return self.local.process(kind, data)
        if not self.adaptive and len(data) >= 2 and data[1] & 0x40:
            data = data[:1] + bytes([data[1] & ~0x40]) + data[2:]
        # A single ASR worker serves all clients. A cancelled decode can still
        # occupy its pipe. Retry only a busy connection, never submitted audio.
        for attempt in range(5):
            try:
                return ipc.request(kind, data)
            except pywintypes.error as exc:
                busy = (exc.funcname, exc.winerror) in (("WaitNamedPipe", 121), ("CreateFile", 231))
                if kind != "final" or not busy or attempt == 4 or self.closed.wait(.04):
                    raise


@dataclass
class Utterance:
    session: Session
    target: desktop.Target | None
    hotkey: bool
    bound: bool = False
    parts: list[str] = field(default_factory=list)
    traces: list[Trace] = field(default_factory=list)
    delivered: int = 0
    text: str | None = None
    error: str = ''


class Controller(QObject):
    pressed_target = Signal(object)
    revision = Signal(int, str)
    status = Signal(str, bool, tuple)
    changed = Signal(str)
    draft = Signal(int, str)
    segment = Signal(int, object)
    completed = Signal(int, str, bool)
    level = Signal(int, float)
    input_ready = Signal(int)
    audio_error = Signal(int, str)

    def __init__(self, window):
        super().__init__(window)
        self.window = w = window
        self.memory = m = Memory(DATA/'profile.bin')
        self.backend = Backend(self.status.emit)
        self.mic = desktop.Microphone()
        self.hotkey = desktop.Hotkey(self)
        self.session = None
        self.source = None
        self.last_target = None
        self.ready = False
        self.workers = SessionWorkers()
        self.serial = 0
        self.jobs: dict[int, Utterance] = {}
        self.transcripts = []
        self.batch_traces = []
        self.recent = []
        self.active_app = ""
        self.observer = Observer(self)
        self.delivery = live_input.Delivery(
            self, lambda hotkey: (hotkey and self.hotkey.only_shortcut_modifiers()) or
            not desktop.modifiers_down(), self.written, w.keep_for_copy)
        self.delivery.changed.connect(self.sync_state)
        self.practice = Practice(self)
        w.practice_requested.connect(self.practice.open)
        w.reading_requested.connect(self.practice.open_reading)
        self.observer.learned.connect(self.external_learn)
        self.observer.status.connect(w.observation_status)
        self.show_when_done = False
        self.retry = QTimer(self, interval=40, singleShot=True)
        self.retry.timeout.connect(self.drain)
        self.open_timeout = QTimer(self, interval=6000, singleShot=True)
        self.open_timeout.timeout.connect(self.input_timeout)
        self.modes = ()
        self.backend_label = ''
        self.started = 0.
        w.set_history(m.history)
        w.set_rules(m.rules)
        w.scope_for = self.scope_for
        w.set_learning(m.learning, self.active_app)
        w.set_settings(m.settings)
        self.voice = VoiceSetup(self, DATA / "speaker.bin")
        self.recordings = Recordings(self, DATA / "recordings")
        w.recordings_requested.connect(self.recordings.open)
        w.set_engine("正在加载模型…", False)
        w.toggle.connect(self.toggle)
        w.hold_started.connect(lambda: self.begin('button'))
        w.hold_ended.connect(lambda: self.release('button'))
        w.commit.connect(self.commit)
        w.remember.connect(self.remember)
        w.teach.connect(self.teach)
        w.learning_changed.connect(self.personalize)
        w.forget.connect(self.forget)
        w.settings_changed.connect(self.apply_settings)
        w.clear_history.connect(self.clear_history)
        w.quit_requested.connect(QApplication.quit)
        # Take the window identity in the key-down callback, before the queued
        # startup can be delayed by UI work or a focus change.
        self.hotkey.pressed.connect(lambda: self.pressed_target.emit(desktop.focus_target()))
        self.pressed_target.connect(self.press_hotkey, Qt.QueuedConnection)
        self.hotkey.released.connect(self.release_hotkey, Qt.QueuedConnection)
        self.status.connect(self.on_status)
        self.draft.connect(self.preview, Qt.QueuedConnection)
        self.revision.connect(self.write_revision, Qt.QueuedConnection)
        self.segment.connect(self.accept_segment, Qt.QueuedConnection)
        self.changed.connect(w.set_text)
        self.completed.connect(self.finish, Qt.QueuedConnection)
        self.level.connect(self.show_level, Qt.QueuedConnection)
        self.input_ready.connect(self.input_started, Qt.QueuedConnection)
        self.audio_error.connect(self.audio_failed, Qt.QueuedConnection)
        self.inputs = None
        self.missing_capture = None
        self.legacy_listed = False
        self.input_watcher = desktop.InputWatcher(
            self, lambda: w.devices.isVisible() or bool(self.session or self.practice.source or self.voice.recording))
        self.input_watcher.updated.connect(self.set_devices)
        w.devices_requested.connect(self.input_watcher.request)
        try:
            self.hotkey.register(m.settings['hotkey'])
        except RuntimeError as e:
            message = str(e)
            QTimer.singleShot(800, lambda: w.notify(message))
        self.watch = QTimer(self, interval=350)
        self.watch.timeout.connect(self.check_focus)
        self.watch.start()
        QApplication.instance().aboutToQuit.connect(self.shutdown)

    def launch(self):
        def prepare():
            from isolation import network
            mode = self.memory.learning.cfg["voice"]
            # Prepare the filters offline, with no recording, live endpoint
            # or user reference. Opening the mic still requires a press.
            if mode!="off":
                try:
                    if mode=="mine":
                        network("vox-c.onnx")
                    network("camp.onnx")
                    network("n22b.onnx")
                except Exception as exc:
                    logging.warning("Voice model preload deferred: %s",type(exc).__name__)
            if self.memory.learning.cfg["context"]:
                language.warmup()
            if self.memory.learning.cfg["punctuation"]:
                from punctuation import warmup
                warmup()
            _ = self.memory.learning.head
            if self.memory.learning.cfg["audio"] == "strong":
                frontend.network()
        threading.Thread(target=prepare, daemon=True).start()
        threading.Thread(target=self.backend.start, daemon=True).start()
        self.input_watcher.start()

    def check_focus(self):
        if self.recent and time.monotonic() - self.recent[0][0] > 900:
            self.recent = [r for r in self.recent if time.monotonic() - r[0] <= 900]
        target = desktop.focus_target()
        if target and not self.jobs:
            self.last_target = target
        if (self.jobs or self.delivery.channels or self.window.pending_copy or self.recent or self.observer.target or self.practice.session
                or self.voice.recording or self.recordings.dialog):
            # Stop recording when the interactive desktop is locked or switched.
            user = ctypes.windll.user32
            user.OpenInputDesktop.restype = ctypes.c_void_p
            front = user.OpenInputDesktop(0,False,0x0100)
            if front:
                user.CloseDesktop(ctypes.c_void_p(front))
            if not front:
                self.delivery.cancel()
                self.window.clear_pending_copy()
                self.voice.interrupt()
                self.practice.abort()
                self.recordings.interrupt()
                self.recent.clear()
                self.observer.reset()
                for item in self.jobs.values():
                    item.target = None
                    item.session.take = None
                self.stop()
            elif self.session and time.monotonic()-self.started >= 900:
                self.jobs[self.serial].target = None
                self.delivery.cancel()
                self.stop()

    def set_devices(self, inputs):
        if inputs is None:
            # A partial Bluetooth change or a restarting audio service is not a
            # reason to discard a working list or change the saved preference.
            if (self.inputs is None and not self.legacy_listed and not self.session
                    and not self.practice.source and not self.voice.recording):
                self.window.set_devices(desktop.list_devices())
                self.legacy_listed = True
            return
        key = getattr(self.mic, "active_key", None)
        if isinstance(key, str) and key not in inputs.names:
            # Some audio drivers stop sending frames without a finished callback.
            # Confirm the loss twice and finish only the affected recording.
            current = (key, self.serial, self.practice.serial, self.voice.serial)
            if current == self.missing_capture:
                reason = "麦克风已断开，请重新按住开始听写"
                if self.voice.recording:
                    self.voice.fail(self.voice.serial, "麦克风已断开，请重新录入")
                elif self.practice.source:
                    self.practice.error(self.practice.serial, reason)
                elif self.session:
                    self.audio_failed(self.serial, reason)
            self.missing_capture = current
        else:
            self.missing_capture = None

        previous = self.inputs
        selected = self.memory.settings["device"]
        legacy = isinstance(selected, int) and selected >= 0 and bool(inputs.names)
        if inputs == previous and not legacy:
            return
        self.inputs = inputs
        # Capture has its own per-hold snapshot. Cache default changes and
        # hot-plug events for the next press even during another recording.
        self.mic.inputs = inputs
        if not self.session and not self.practice.source and not self.voice.recording and (
                legacy or previous is None or inputs.names.keys() - previous.names.keys()):
            try:
                mapping = self.mic.prepare(inputs)
            except Exception:
                logging.warning("麦克风设备初始化暂未完成，开始听写时将重试")
            else:
                if legacy and mapping:
                    mapped = mapping.get(selected, -1)
                    if self.save(self.memory.update_settings, {"device": mapped}):
                        selected = mapped
                        self.window.set_settings(self.memory.settings)
                        if mapped == -1:
                            self.window.notify("之前的麦克风编号已失效，已切换至系统默认")
        self.window.set_devices(inputs.rows(), inputs=inputs)
        if isinstance(selected, str) and selected not in inputs.names:
            if previous is None or selected in previous.names:
                self.window.notify("所选麦克风已断开，暂用系统默认，重新连接后自动恢复"
                                   if inputs.default else "未检测到可用麦克风，请连接后重试")

    def on_status(self, label, ready, modes):
        self.modes = modes
        self.ready = ready
        self.backend_label = label
        self.window.set_models([(key, MODEL_NAMES[key]) for key in modes])
        self.refresh_engine()

    def selected_model(self):
        key = self.memory.settings['model']
        return key if key in self.modes else (self.modes[0] if self.modes else 'qwen')

    def refresh_engine(self):
        label, ready = self.backend_label, self.ready
        mode = self.selected_model()
        if ready and mode == 'dual':
            lines = label.splitlines()
            lines.insert(1,'FireRedASR2 · CPU')
            label = '\n'.join(lines)
        self.window.set_engine(label, ready)

    def save(self, fn, *args):
        try:
            fn(*args)
            return True
        except ValueError as e:
            self.window.notify(str(e))
        except Exception as e:
            logging.error('Local storage error: %s',type(e).__name__)
            self.window.notify('未能保存本地数据，请检查磁盘权限和可用空间')
        return False

    def remember(self, wrong, right):
        if self.save(self.memory.remember, wrong, right):
            self.window.set_rules(self.memory.rules)
            self.window.notify('已记住，下次将优先使用正确写法')

    def forget(self, wrong):
        self.save(self.memory.forget, wrong)
        self.window.set_rules(self.memory.rules)

    def personalize(self, action, args):
        previous = self.memory.learning
        ok = self.save(self.memory.update_learning, action, *args)
        learned = self.memory.learning
        if ok and previous != learned:
            if action in ("forget", "clear", "drop_profile", "customize", "save_dialect",
                          "select_dialect", "drop_dialect") or not learned.cfg["observe"]:
                self.observer.reset()
            if not learned.cfg["accent"] or action in ("clear", "drop_dialect") or learned.dialect != previous.dialect:
                self.recent.clear()
                self.observer.reset()
            if action == "configure" and learned.cfg["context"] and not previous.cfg["context"]:
                threading.Thread(target=language.warmup, daemon=True).start()
            if action in ("read_aloud","confirm_recording","untrain","forget","remove_card","clear"):
                threading.Thread(target=lambda:getattr(learned,"head"),daemon=True).start()
        self.window.set_learning(learned, self.active_app)
        if ok and action == "drop_dialect":
            self.window.notify("已删除方言档案和对应学习记录")
        if ok and action in ("customize", "forget", "drop_profile", "clear"):
            self.window.notify({"customize":"应用词库已保存", "forget":"已忘记这条学习记录",
                                "drop_profile":"已恢复自动匹配", "clear":"已清除所选学习数据"}[action])
        return ok

    def external_learn(self, edits):
        previous = self.memory.learning
        if not self.memory.learning.cfg["observe"]:
            return
        if self.save(self.memory.learn_many, edits) and self.memory.learning != previous:
            self.window.set_learning(self.memory.learning, self.active_app)
            self.window.observation_status("已学习本次修改")
            if self.window.isVisible():
                self.window.notify("已根据输入框中的修改更新词典")

    def scope_for(self, text, at):
        for when, original, trace, start in reversed(self.recent):
            if (time.monotonic() - when < 900 and original == text
                    and start <= at < start + len(trace.text)):
                return trace.app
        return ""

    def teach(self, data):
        original, pos, old, new, mode = data
        if mode == "fixed":
            self.remember(old, new)
            return
        dialect = self.memory.learning.dialect if mode == "dialect" else ""
        selection = Edit(original, pos, old, new, dialect=dialect)
        # Select only the exact original and the corrected occurrence, never a similar sentence.
        for created, text, trace, offset in reversed(self.recent):
            if (time.monotonic() - created < 900 and text == original
                    and offset <= pos and pos + len(old) <= offset + len(trace.text)):
                selection = trace.edit(pos - offset, old, new, scope=trace.app if mode == "app" else "",
                                       dialect=dialect)
                break
        if mode == "app" and not selection.app:
            self.window.notify("这条听写没有对应应用，请选择按语境纠错")
            return
        if self.save(self.memory.update_learning, "learn", selection):
            self.revise_cache(original, pos, old, new, selection.dialect)
            self.window.set_learning(self.memory.learning, self.active_app)
            if selection.undo:
                self.window.notify("已降低这次自动纠正的权重")
            elif selection.dialect:
                learned = self.memory.learning
                extra = "和发音" if selection.sound and learned.cfg["accent"] else ""
                self.window.notify(f"{learned.region.name} · 已记住写法{extra}")
            else:
                self.window.notify("已记住语境和发音" if selection.sound and self.memory.learning.cfg["accent"]
                                   else "已记住，下次会结合语境判断")

    def revise_cache(self, original, pos, old, new, dialect):
        if not self.recent or not self.memory.learning.cfg["accent"]:
            return
        edited = original[:pos] + new + original[pos + len(old):]
        delta = len(new) - len(old)
        fresh = {}
        for created, text, trace, start in reversed(self.recent):
            if text != original or time.monotonic() - created >= 900 or start in fresh:
                continue
            offset = start
            if start >= pos + len(old):
                offset += delta
            elif start + len(trace.text) > pos:
                if not (start <= pos and pos + len(old) <= start + len(trace.text)):
                    continue
                trace = trace.revised(pos - start, old, new, dialect)
            # Carry the original expiry time over to the edited draft.
            fresh[start] = created, edited, trace, offset
        self.recent = [*self.recent, *reversed(fresh.values())][-90:]

    def cache_traces(self, text, traces):
        pos, now = 0, time.monotonic()
        if len(traces) > 45:
            pos = max(0, len(text) - len(join_parts(t.text for t in traces[-45:])))
        for trace in traces[-45:]:
            start = text.find(trace.text, pos)
            if start >= 0:
                self.recent.append((now, text, trace, start))
                pos = start + len(trace.text)
        self.recent = self.recent[-90:]

    def clear_history(self):
        self.save(self.memory.clear_history)
        self.window.clear_pending_copy()
        self.recent.clear()
        self.observer.reset()
        self.window.set_history(self.memory.history)

    def apply_settings(self, options):
        old = self.memory.settings.copy()
        try:
            self.hotkey.register(options['hotkey'])
            if not self.save(self.memory.update_settings, options):
                self.hotkey.register(old['hotkey'])
        except (RuntimeError, ValueError) as e:
            self.window.notify(str(e))
        self.window.set_settings(self.memory.settings)
        if old["history"] and not self.memory.settings["history"]:
            self.recent.clear()
            self.window.clear_pending_copy()
        if not self.memory.settings["auto_insert"]:
            self.delivery.cancel()
            self.observer.reset()
        self.window.set_history(self.memory.history)
        self.refresh_engine()

    def toggle(self):
        """The tray menu and the floating stop control are explicit clicks."""
        if self.session:
            self.stop()
        else:
            self.begin('tray')

    def press_hotkey(self, target):
        # WM_HOTKEY may have waited behind a modal dialog or a busy UI thread.
        if self.hotkey.held():
            if self.practice.dialog:
                self.practice.start("hotkey")
            else:
                self.begin('hotkey', target)

    def release_hotkey(self):
        self.practice.end("hotkey")
        self.release('hotkey')

    def release(self, source):
        if self.source == source:
            self.stop()

    def begin(self, source, target=None):
        if self.session or self.voice.dialog:
            return
        if not self.ready:
            self.window.notify("本地识别引擎还在准备，请稍候")
            return
        if QApplication.activeModalWidget():
            return
        if source != 'hotkey':
            target = desktop.focus_target()
        number = self.serial + 1
        if self.memory.learning.cfg["voice"] == "mine" and not self.voice.store.exists:
            self.window.notify("只听我需要声音档案，请先在设置中录入")
            return

        def audio_error(message):
            self.audio_error.emit(number, message)

        session = Session(self.backend.vad, self.backend.process, "",
                          lambda text: self.draft.emit(number, text),
                          lambda text, failed: self.completed.emit(number, text, failed),
                          lambda value: self.level.emit(number, value), audio_error,
                          model=self.selected_model(), voice_store=self.voice.store,
                          segment=lambda text: self.segment.emit(number, text))
        if self.memory.settings["recordings"]:
            session.take = Take()
        item = Utterance(session, target, source=='hotkey')
        try:
            session.open_input(self.mic, self.memory.settings['device'],
                               lambda: self.input_ready.emit(number),
                               builtin_lead=(source in ('hotkey', 'button') and
                                             self.memory.settings.get("builtin_lead") is True))
            # Start binding immediately after the non-blocking mic request.
            # Never wait for a model, audio packet or personalization lookup.
            if self.memory.settings["auto_insert"]:
                if isinstance(target, desktop.Target) and target.thread:
                    item.bound = True
                    live = self.memory.settings["live_insert"]
                    if live:
                        session.live = lambda text: self.revision.emit(number,text)
                    self.delivery.bind(number,target,item.hotkey,live)
                elif item.hotkey and not target:
                    item.bound = True
                    self.delivery.stopped[number] = "UNSAFE"
            # Prepare personalization while the endpoint starts. The complete
            # first packet can already queue, but workers start only below.
            plan = session.plan = self.memory.plan(desktop.application_name(target))
        except Exception as e:
            self.mic.stop()
            session.cancel()
            if item.bound:
                self.delivery.finish(number,"")
            self.input_watcher.request()
            self.window.notify(str(e))
            return
        self.input_watcher.request()
        if not self.jobs:
            self.transcripts.clear()
            self.batch_traces.clear()
            if not self.memory.settings["history"]:
                self.recent.clear()
            self.show_when_done = False
        if target:
            self.last_target = target
        self.active_app = plan.profile.app
        self.window.set_application(plan.profile)
        self.serial = number
        self.jobs[number] = item
        self.started = time.monotonic()
        self.session = session
        self.source = source
        self.open_timeout.start()
        self.window.set_text('')
        self.sync_state()
        session.start(self.workers)
        # The user can release the keys while Windows opens the audio device.
        if source == 'hotkey' and not self.hotkey.held():
            self.stop()

    def stop(self):
        if not self.session:
            return
        session, self.session = self.session, None
        self.source = None
        self.open_timeout.stop()
        self.mic.stop()
        item = self.jobs[self.serial]
        if not session.received and not item.error:
            item.error = "麦克风还没就绪。请按住快捷键，看到「可以说话」再开口"
        if getattr(self.mic, "overflowed", False) is True:
            self.window.notify("刚才麦克风丢失了部分声音，请检查听写结果")
        if not session.received:
            session.cancel()
            item.text = ""
            if item.bound:
                self.delivery.finish(self.serial,"")
        else:
            session.stop()
        self.window.set_level(0)
        self.drain()

    def sync_state(self):
        active = self.session is not None
        ready = active and self.session.received
        using_builtin = ready and getattr(self.mic, "using_builtin", False) is True
        pending = len(self.jobs.keys() | self.delivery.finishing()) - int(active)
        w = self.window
        if (w.recording, w.pending, w.listening, w.using_builtin) != (active, pending, ready, using_builtin):
            w.set_capture_state(active, pending, ready, using_builtin=using_builtin)

    def input_started(self, number):
        if self.session and number == self.serial:
            # The switch to Bluetooth updates the label, not the recording clock.
            if self.open_timeout.isActive():
                self.open_timeout.stop()
                self.started = time.monotonic()
            self.sync_state()

    def input_timeout(self):
        if self.session and not self.session.received:
            self.audio_failed(self.serial, "未收到麦克风数据，请检查蓝牙或重新连接设备")

    def preview(self, number, text):
        item = self.jobs.get(number)
        if number == self.serial and item and item.text is None:
            self.changed.emit(text)

    def write_revision(self, number, text):
        item = self.jobs.get(number)
        if item and item.bound and not item.error and item.target and item.text is None:
            self.delivery.preview(number,text,item.session.voice_mode=="mine")

    def written(self, target, trace, empty):
        learning = self.memory.learning
        if learning.cfg["observe"] and desktop.focus_target()==target:
            profile = learning.profile(trace.app)
            if profile.observe:
                self.observe_write(target,trace,profile,empty)

    def show_level(self, number, value):
        if number == self.serial and self.session:
            self.window.set_level(value)

    def audio_failed(self, number, message):
        item = self.jobs.get(number)
        if item:
            item.error = message
            if item.session is self.session:
                self.stop()
                self.input_watcher.request()

    def accept_segment(self, number, raw):
        item = self.jobs.get(number)
        if not item or item.text is not None:
            return
        trace = raw if isinstance(raw, Trace) else Trace(self.memory.apply(raw).strip(), item.session.plan.profile.app)
        if trace.text:
            item.parts.append(trace.text)
            item.traces.append(trace)
            if item.bound and not item.error and item.target:
                self.delivery.segment(number,join_parts(item.parts),trace)
            self.drain()

    def finish(self, number, raw, failed):
        item = self.jobs.get(number)
        if not item or item.text is not None:
            return
        if item.session is self.session:
            self.stop()
        # A finished hold is a history boundary, never a second insertion.
        item.text = (raw.strip() if failed else join_parts(item.parts))
        if failed and not item.error:
            item.error = "有片段识别失败，请在听写台检查文字"
        if item.bound:
            self.delivery.finish(number,item.text,failed or bool(item.error))
        self.drain()

    def observe_write(self, target, trace, profile, empty=False):
        try:
            self.observer.observe(target, trace, profile, empty)
        except Exception as error:
            # The input has already succeeded. An optional observer must never
            # prevent the delivery counter from advancing or cause a second write.
            logging.warning("Correction observation unavailable: %s", type(error).__name__)
            self.observer.reset("此输入框暂不支持自动学习")

    def drain(self):
        """Write each stable fragment in order, even during subsequent capture."""
        self.retry.stop()
        w, m = self.window, self.memory
        while self.jobs:
            number = next(iter(self.jobs))
            item = self.jobs[number]
            auto = bool(not item.error and m.settings['auto_insert'] and item.target)
            while item.delivered < len(item.parts):
                if auto and not item.bound:
                    dictating = item.hotkey and self.hotkey.only_shortcut_modifiers()
                    if not dictating and desktop.modifiers_down():
                        self.retry.start()
                        self.sync_state()
                        return
                    part = item.parts[item.delivered]
                    if item.delivered:
                        last = item.parts[item.delivered - 1]
                        part = join_parts([last, part])[len(last):]
                    try:
                        profile = m.learning.profile(item.session.plan.profile.app)
                        learn = m.learning.cfg["observe"] and profile.observe
                        empty = learn and desktop.empty_classic_edit(item.target)
                        desktop.insert_text(item.target, part, dictating=dictating)
                    except RuntimeError as e:
                        # Never retry a fragment that may already be partially typed.
                        item.error = str(e)
                        auto = False
                    else:
                        if learn:
                            self.observe_write(item.target, item.traces[item.delivered], profile, empty)
                item.delivered += 1
            if item.text is None:
                break
            text = item.text
            if item.target and m.settings['auto_insert']:
                self.show_when_done = False
            del self.jobs[number]
            take, item.session.take = item.session.take, None
            recording_id = ""
            if take is not None and m.settings["recordings"]:
                if take.failed:
                    w.notify("本次录音未能保存，听写继续")
                elif take.raw:
                    mode = item.session.voice_mode
                    if mode == "off":
                        mode = item.session.plan.cfg["audio"]
                    self.recordings.save(take, mode)
                    recording_id = take.uid
            if text:
                self.transcripts.append(text)
                self.cache_traces(text, item.traces)
                self.batch_traces.extend(item.traces)
                self.batch_traces = self.batch_traces[-45:]
                self.save(m.add_history, text, recording_id)
                w.set_history(m.history)
            front = item.session.frontend
            if front and front.frames and front.clipped / front.frames > .006:
                w.notify("麦克风声音过载，请稍微离远一点")
            elif front and front.degraded:
                w.notify("强降噪暂不可用，本次已保留原声")
            if item.error:
                w.notify(item.error)
            elif not text and item.session.voice_mode == "mine":
                w.notify(item.session.match_hint or "没有匹配到你的声音，未输入文字")
            elif not text and item.session.voice_mode == "near":
                w.notify("没有听到清晰的近讲人声")
            elif not text:
                w.notify('没有听到清晰的语音，请检查麦克风')
            elif not auto and not (item.hotkey and m.settings["auto_insert"]):
                self.show_when_done = True
        self.sync_state()
        if not self.jobs:
            merged = join_parts(self.transcripts)
            if len(self.transcripts) > 1:
                self.cache_traces(merged, self.batch_traces)
            self.batch_traces.clear()
            w.set_text(merged)
            if self.show_when_done and not w.isActiveWindow():
                w.reveal()

    def commit(self, text):
        try:
            profile = self.memory.learning.profile(desktop.application_name(self.last_target))
            desktop.insert_text(self.last_target, text, restore=True)
        except RuntimeError as e:
            self.window.notify(str(e))
        else:
            if self.memory.learning.cfg["observe"] and profile.observe:
                self.observe_write(self.last_target, Trace(text, profile.app), profile)

    def shutdown(self):
        self.delivery.shutdown()
        self.input_watcher.close()
        self.voice.abort()
        self.practice.abort()
        self.observer.reset()
        self.recent.clear()
        self.backend.closed.set()
        self.retry.stop()
        self.open_timeout.stop()
        self.watch.stop()
        self.hotkey.close()
        self.mic.stop()
        if hasattr(self.mic, "shutdown"):
            self.mic.shutdown()
        for item in self.jobs.values():
            item.session.cancel()
        self.jobs.clear()
        self.session = self.source = None
        self.workers.close()
        self.recordings.shutdown()
        self.window.tray.hide()


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(handlers=[RotatingFileHandler(DATA/'client.log',maxBytes=200000,
                    backupCount=1,encoding='utf-8')], level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
    def exception(kind, error, tb):
        logging.error('Unhandled desktop error',exc_info=(kind,error,tb))
    sys.excepthook = exception
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('TingYu.Dictation')
    app = QApplication(sys.argv)
    app.setApplicationName('听屿')
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(ui.app_icon())
    name = 'TingYuUI-' + hashlib.sha256(str(DATA).encode()).hexdigest()[:16]
    peer = QLocalSocket()
    peer.connectToServer(name)
    if peer.waitForConnected(400):
        peer.disconnectFromServer()
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(name):
        return 1
    window = ui.Window()
    controller = Controller(window)
    def activate():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        window.reveal()
    server.newConnection.connect(activate)
    if '--tray' not in sys.argv:
        window.reveal()
    controller.launch()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
