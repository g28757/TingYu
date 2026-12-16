"""Windows session integration. The boot-time inference process never opens a microphone."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import logging
import os
import threading
import time
from typing import Callable

import numpy as np
from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, QThreadPool, QTimer, Qt, Signal

import endpoints
import wasapi


class _Keyboard(ct.Structure):
    _fields_ = [
        ("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
        ("time", wt.DWORD), ("extra", ct.c_size_t),
    ]


class _Mouse(ct.Structure):
    _fields_ = [
        ("dx", wt.LONG), ("dy", wt.LONG), ("data", wt.DWORD),
        ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ct.c_size_t),
    ]


class _InputData(ct.Union):
    # Including MOUSEINPUT gives INPUT the correct size and alignment on x64 and x86.
    _fields_ = [("keyboard", _Keyboard), ("mouse", _Mouse)]


class _Input(ct.Structure):
    _fields_ = [("type", wt.DWORD), ("data", _InputData)]


class _GuiInfo(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("flags", wt.DWORD), ("active", wt.HWND),
        ("focus", wt.HWND), ("capture", wt.HWND), ("menu", wt.HWND),
        ("move", wt.HWND), ("caret", wt.HWND), ("rect", wt.RECT),
    ]


class _LastInput(ct.Structure):
    _fields_ = [("size", wt.UINT), ("time", wt.DWORD)]


_user32 = ct.WinDLL("user32", use_last_error=True)


def _function(name, result, *arguments):
    function = getattr(_user32, name)
    function.argtypes = arguments
    function.restype = result
    return function


_register = _function("RegisterHotKey", wt.BOOL, wt.HWND, ct.c_int, wt.UINT, wt.UINT)
_unregister = _function("UnregisterHotKey", wt.BOOL, wt.HWND, ct.c_int)
_foreground = _function("GetForegroundWindow", wt.HWND)
_activate = _function("SetForegroundWindow", wt.BOOL, wt.HWND)
_visible = _function("IsWindowVisible", wt.BOOL, wt.HWND)
_iconic = _function("IsIconic", wt.BOOL, wt.HWND)
_show = _function("ShowWindow", wt.BOOL, wt.HWND, ct.c_int)
_thread_of = _function("GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
_gui_info = _function("GetGUIThreadInfo", wt.BOOL, wt.DWORD, ct.POINTER(_GuiInfo))
_last_input = _function("GetLastInputInfo", wt.BOOL, ct.POINTER(_LastInput))
_classname = _function("GetClassNameW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
_style = _function("GetWindowLongW", wt.LONG, wt.HWND, ct.c_int)
_message_timeout = _function("SendMessageTimeoutW", wt.LPARAM, wt.HWND, wt.UINT, wt.WPARAM,
                             wt.LPARAM, wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t))
_key_state = _function("GetAsyncKeyState", ct.c_short, ct.c_int)
_send = _function("SendInput", wt.UINT, wt.UINT, ct.POINTER(_Input), ct.c_int)
_client_rect = _function("GetClientRect", wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
_screen_point = _function("ClientToScreen", wt.BOOL, wt.HWND, ct.POINTER(wt.POINT))
_window_rect = _function("GetWindowRect", wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
_get_dc = _function("GetDC", wt.HDC, wt.HWND)
_release_dc = _function("ReleaseDC", ct.c_int, wt.HWND, wt.HDC)
_pixel = ct.WinDLL('gdi32').GetPixel
_pixel.restype = wt.DWORD
_pixel.argtypes = (wt.HDC, ct.c_int, ct.c_int)


def ensure_shown(hwnd, *, activate):
    """The process startup show flag can hide a window Qt believes is visible."""
    if _identity(hwnd)[1] != os.getpid():
        return
    if activate and _iconic(hwnd):
        _show(hwnd, 9)  # SW_RESTORE
    if not _visible(hwnd):
        _show(hwnd, 5 if activate else 4)  # SW_SHOW / SW_SHOWNOACTIVATE


def page_brightness(overlay: int) -> int | None:
    """Return one median brightness value. No screen images or text are captured."""
    window = _foreground()
    area, skip, origin = wt.RECT(), wt.RECT(), wt.POINT()
    if not window or window == overlay or not _client_rect(window, ct.byref(area)):
        return None
    if not _screen_point(window, ct.byref(origin)) or min(area.right, area.bottom) < 80:
        return None
    _window_rect(overlay, ct.byref(skip))
    dc = _get_dc(None)
    if not dc:
        return None
    levels = []
    try:
        # Stagger sampling points away from title bars, sidebars and our own panel.
        for u,v in ((29,35),(51,31),(74,39),(34,53),(55,58),(76,50),(31,73),(49,77),(70,71)):
            x = origin.x + area.right*u//100
            y = origin.y + area.bottom*v//100
            if skip.left <= x < skip.right and skip.top <= y < skip.bottom:
                continue
            color = _pixel(dc,x,y)
            if color != 0xffffffff:
                levels.append((54*(color&255) + 183*((color>>8)&255) + 19*((color>>16)&255)) >> 8)
    finally:
        _release_dc(None,dc)
    if len(levels) < 3 or _foreground() != window:
        return None
    return sorted(levels)[len(levels)//2]

_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
_CTRL_WIN = (_MOD_NOREPEAT | 2 | 8, 0)
_MODIFIERS = {"ALT": 1, "CTRL": 2, "CONTROL": 2, "SHIFT": 4, "WIN": 8}
_MODIFIER_KEYS = ((1, (0x12,)), (2, (0x11,)), (4, (0x10,)), (8, (0x5B, 0x5C)))
_KEYS = {
    "SPACE": 0x20, "空格": 0x20, "ENTER": 0x0D, "RETURN": 0x0D,
    "TAB": 0x09, "INSERT": 0x2D, "HOME": 0x24, "END": 0x23,
    "BACKSPACE": 0x08, "SCROLLLOCK": 0x91, "PAUSE": 0x13,
    **{f"F{number}": 0x6F + number for number in range(1, 12)},
    **{key: ord(key) for key in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
}


def _parse_hotkey(combination: str) -> tuple[int, int]:
    *prefixes, key = [part.strip().upper() for part in combination.split("+")]
    if len(prefixes) == 1 and {key, prefixes[0]} in ({"CTRL","WIN"}, {"CONTROL","WIN"}):
        return _CTRL_WIN
    modifiers = 0
    for prefix in prefixes:
        value = _MODIFIERS.get(prefix)
        if not value or modifiers & value:
            raise ValueError("请使用 Ctrl、Alt、Shift 或 Win 作为修饰键")
        modifiers |= value
    if key not in _KEYS:
        raise ValueError("请使用字母、数字、空格或 F1 到 F11")
    if not modifiers and not 0x70 <= _KEYS[key] <= 0x7A:
        raise ValueError("请至少搭配一个修饰键")
    return modifiers | _MOD_NOREPEAT, _KEYS[key]


class _HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def nativeEventFilter(self, event_type, message):
        msg = wt.MSG.from_address(int(message))
        if msg.message == _WM_HOTKEY and not msg.hWnd and msg.wParam == self.owner._id:
            self.owner._press()
            return True
        return False


class Hotkey(QObject):
    """Use RegisterHotKey for normal chords. Poll just Ctrl and Win for the pair."""

    pressed = Signal()
    released = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._id = None
        self._keys = None
        self._filter = _HotkeyFilter(self)
        self._app = QCoreApplication.instance()
        self._poll = QTimer(self, interval=6)
        self._poll.setTimerType(Qt.PreciseTimer)
        self._poll.timeout.connect(self._check_release)
        self._pair = QTimer(self, interval=15)
        self._pair.timeout.connect(self._scan_pair)
        self._app.aboutToQuit.connect(self.close)

    def _scan_pair(self):
        # Keep the usual idle cadence. While just one modifier is down, react
        # faster to the second one without opening a microphone on a partial chord.
        if self._poll.isActive() or self._keys != _CTRL_WIN:
            return
        ctrl = bool(_key_state(0x11) & 0x8000)
        win = any(_key_state(key) & 0x8000 for key in (0x5B, 0x5C))
        interval = 4 if ctrl != win else 15
        if self._pair.interval() != interval:
            self._pair.setTimerType(Qt.PreciseTimer if interval == 4 else Qt.CoarseTimer)
            self._pair.setInterval(interval)
        if ctrl and win:
            self._press()

    def _chord_down(self):
        if not self._keys:
            return False
        mask, key = self._keys
        return (not key or bool(_key_state(key) & 0x8000)) and all(
            any(_key_state(vk) & 0x8000 for vk in group)
            for flag, group in _MODIFIER_KEYS if mask & flag
        )

    def held(self):
        return self._poll.isActive() and self._chord_down()

    def _press(self):
        if self._poll.isActive() or not self._chord_down():
            return
        if self._keys == _CTRL_WIN:
            # Mark Win as part of a chord so lifting it doesn't open Start.
            mask = (_Input * 2)(_virtual(0xE8), _virtual(0xE8, up=True))
            _send(2, mask, ct.sizeof(_Input))
        self._poll.start()
        self.pressed.emit()

    def _check_release(self):
        if not self._chord_down():
            self._end_hold()

    def _end_hold(self):
        if self._poll.isActive():
            self._poll.stop()
            self.released.emit()

    def register(self, combination: str) -> None:
        keys = _parse_hotkey(combination)
        if self._keys == keys:
            return
        if keys == _CTRL_WIN:
            self.close()
            self._keys = keys
            self._pair.start()
            return
        # Keep the old registration while probing the new one.
        new_id = 0x5A01 if self._id != 0x5A01 else 0x5A02
        if not _register(None, new_id, *keys):
            raise RuntimeError(f"无法注册 {combination}，请换一个未被占用的组合")
        self._pair.stop()
        self._end_hold()
        if self._id is None:
            self._app.installNativeEventFilter(self._filter)
        else:
            _unregister(None, self._id)
        self._id, self._keys = new_id, keys

    def close(self) -> None:
        self._pair.stop()
        self._end_hold()
        if self._id is not None:
            _unregister(None, self._id)
            self._app.removeNativeEventFilter(self._filter)
        self._id = self._keys = None

    def only_shortcut_modifiers(self):
        mask = self._keys[0] if self._keys else 0
        return all(mask & flag or not any(_key_state(vk) & 0x8000 for vk in group)
                   for flag, group in _MODIFIER_KEYS)


@dataclass(frozen=True)
class Target:
    window: int
    pid: int
    focus: int
    # Collected from Windows at the original key-down. Legacy explicit targets
    # (e.g. manual "Input") need only the window and control identity.
    thread: int = field(default=0, compare=False)
    edit_pid: int = field(default=0, compare=False)
    edit_thread: int = field(default=0, compare=False)
    input_stamp: int = field(default=0, compare=False)


def _window_class(hwnd: int) -> str:
    name = ct.create_unicode_buffer(256)
    _classname(hwnd, name, len(name))
    return name.value.casefold()


def _identity(hwnd: int) -> tuple[int, int]:
    process = wt.DWORD()
    thread = _thread_of(hwnd, ct.byref(process))
    return thread, process.value


def application_name(target: Target | None) -> str:
    """Query the executable basename only, and only for an actual dictation target."""
    if not isinstance(target, Target) or not target.pid or _identity(target.window)[1] != target.pid:
        return ""
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, target.pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ct.create_unicode_buffer(4096)
        size = wt.DWORD(len(buf))
        if kernel.QueryFullProcessImageNameW(handle, 0, buf, ct.byref(size)):
            return os.path.basename(buf.value).casefold()
        return ""
    finally:
        kernel.CloseHandle(handle)


def empty_classic_edit(target: Target | None) -> bool:
    """Check length only before sending. No text is requested here, even on an empty control."""
    if not isinstance(target, Target) or not target.focus or focus_target() != target:
        return False
    control = _window_class(target.focus)
    if (control != "edit" and not control.startswith("windowsforms10.edit.")) or (
            _style(target.focus, -16) & (0x20 | 0x800 | 0x4)):
        return False
    length = ct.c_size_t()
    return bool(_message_timeout(target.focus, 0x000E, 0, 0, 2, 18, ct.byref(length))
                and length.value == 0)


def native_cursor(target: Target):
    """Snapshot selection and length, never field text. None means a shared/custom HWND."""
    control = _window_class(target.focus).removeprefix("windowsforms10.")
    if not (control == "edit" or control.startswith(("edit.", "richedit"))):
        return None
    if _style(target.focus, -16) & (0x20 | 0x800):
        raise RuntimeError("此输入框受保护或只读")
    lo, hi, length, result = wt.DWORD(), wt.DWORD(), ct.c_size_t(), ct.c_size_t()
    if (not _message_timeout(target.focus, 0x000E, 0, 0, 0x22, 18, ct.byref(length))
            or not _message_timeout(target.focus, 0x00B0, ct.addressof(lo), ct.addressof(hi),
                                    0x22, 18, ct.byref(result))
            or not lo.value <= hi.value <= length.value):
        raise RuntimeError("无法确认原输入位置")
    return lo.value, hi.value, length.value


def focus_target() -> Target | None:
    """Capture the foreground application and focused control, without reading its text."""
    last = _LastInput(ct.sizeof(_LastInput))
    if not _last_input(ct.byref(last)):
        return None
    hwnd = _foreground()
    if not hwnd:
        return None
    thread, pid = _identity(hwnd)
    if not thread or pid in (0, os.getpid()):
        return None
    if _window_class(hwnd) in {"shell_traywnd", "shell_secondarytraywnd", "progman", "workerw", "#32768"}:
        return None
    info = _GuiInfo(size=ct.sizeof(_GuiInfo))
    if not _gui_info(thread, ct.byref(info)) or not info.focus or info.flags & 0x1E:
        return None
    # Don't target Win32 password fields (ES_PASSWORD).
    control = _window_class(info.focus)
    if (control == "edit" or control.startswith(("richedit", "windowsforms10.edit.",
            "windowsforms10.richedit"))) and _style(info.focus, -16) & 0x20:
        return None
    edit_thread, edit_pid = _identity(info.focus)
    if not edit_thread or not edit_pid or _foreground() != hwnd:
        return None
    return Target(hwnd, pid, info.focus, thread, edit_pid, edit_thread, last.time)


def _virtual(vk, up=False):
    event = _Input()
    event.type = 1
    event.data.keyboard.vk = vk
    event.data.keyboard.flags = (1 if vk in (0x5B, 0x5C, 0xA3, 0xA5) else 0) | (2 if up else 0)
    return event


def _keyboard_events(text: str, held=()):
    # VK_PACKET takes single UTF-16 units, including paired surrogates.
    units = memoryview(text.encode("utf-16-le")).cast("H")
    before, after = [], []
    if held:
        # Send one atomic batch, with the same side-specific modifier state
        # restored before the next physical key can enter the input stream.
        mask = [_virtual(0xE8), _virtual(0xE8, up=True)] if any(
            vk in (0x5B, 0x5C, 0xA4, 0xA5) for vk in held) else []
        before = mask + [_virtual(vk, up=True) for vk in reversed(held)]
        after = [_virtual(vk) for vk in held] + mask
    events = (_Input * (len(before) + 2 * len(units) + len(after)))()
    if held:
        events[:len(before)] = before
        events[-len(after):] = after
    for i, unit in enumerate(units):
        for up in (0, 1):
            item = events[len(before) + 2 * i + up]
            item.type = 1  # INPUT_KEYBOARD
            item.data.keyboard.scan = unit
            item.data.keyboard.flags = 0x04 | (up << 1)  # UNICODE, KEYUP
    return events


def _modifiers_down() -> bool:
    return any(_key_state(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C))


def modifiers_down() -> bool:
    """Let the controller defer queued output without blocking Qt."""
    return _modifiers_down()


def insert_text(target: Target | None, text: str, *, restore: bool = False,
                dictating: bool = False) -> None:
    """Type into the original control only. Manual insertion may request foreground focus."""
    if not target or _identity(target.window)[1] != target.pid:
        raise RuntimeError("没有可用的输入窗口，请复制文字或在输入框中使用快捷键")
    if not text:
        return
    if restore and _foreground() != target.window:
        _activate(target.window)
        deadline = time.monotonic() + 0.2
        while time.monotonic() < deadline and focus_target() != target:
            time.sleep(0.01)
    if not dictating:
        deadline = time.monotonic() + 0.25
        while _modifiers_down() and time.monotonic() < deadline:
            time.sleep(0.01)
        if _modifiers_down():
            raise RuntimeError("请松开快捷键，再点击输入")
    # Control characters could change focus or submit a message in the destination.
    text = "".join(" " if ord(c) < 32 or c == "\x7f" else c for c in text.replace("\r\n", "\n"))
    for pos in range(0, len(text), 128):
        held = tuple(vk for vk in (0xA2,0xA3,0xA0,0xA1,0xA4,0xA5,0x5B,0x5C)
                     if _key_state(vk) & 0x8000) if dictating else ()
        events = _keyboard_events(text[pos:pos + 128], held)
        if focus_target() != target:
            raise RuntimeError("输入焦点已改变，已停止输入。可在听写台复制文字")
        if _send(len(events), events, ct.sizeof(_Input)) != len(events):
            raise RuntimeError("目标窗口拒绝输入，请在听写台复制文字后粘贴")


class _DeviceEvents(QAbstractNativeEventFilter):
    """USB/BT changes can arrive in bursts, before the input itself becomes active."""

    def __init__(self, timer):
        super().__init__()
        self.timer = timer

    def nativeEventFilter(self, event_type, message):
        msg = wt.MSG.from_address(int(message))
        if msg.message == 0x0219 or (msg.message == 0x0218 and msg.wParam in (7, 18)):
            self.timer.start()
        return False  # let Qt and other applications handle the event as usual


class InputWatcher(QObject):
    """Single-flight scans of endpoint metadata, independent of the recording stream."""

    updated = Signal(object)
    _result = Signal(object)

    def __init__(self, parent, foreground):
        super().__init__(parent)
        self.foreground = foreground
        self.running = self.busy = self.again = self.failed = False
        self._result.connect(self._complete, Qt.QueuedConnection)
        self.debounce = QTimer(self, singleShot=True, interval=300)
        self.debounce.timeout.connect(self.request)
        self.events = _DeviceEvents(self.debounce)
        # Also catch default-input changes, headsets that connect in stages,
        # and driver changes for which Windows sent no WM_DEVICECHANGE.
        self.poll = QTimer(self, singleShot=True)
        self.poll.timeout.connect(self.request)

    def start(self):
        if not self.running:
            self.running = True
            QCoreApplication.instance().installNativeEventFilter(self.events)
            self.request()

    def request(self):
        if not self.running:
            return
        if self.busy:
            self.again = True
            return
        self.busy = True
        self.poll.stop()
        QThreadPool.globalInstance().start(self._read)

    def _read(self):
        try:
            result = endpoints.scan()
        except Exception:
            result = None
        if self.running:
            self._result.emit(result)

    def _complete(self, result):
        self.busy = False
        if not self.running:
            return
        if result is None and not self.failed:
            logging.getLogger(__name__).warning("无法读取 Windows 麦克风列表，将自动重试")
        self.failed = result is None
        self.updated.emit(result)
        if self.again:
            self.again = False
            self.request()
        elif self.running:
            self.poll.start(1000 if self.failed or self.foreground() else 5000)

    def close(self):
        if self.running:
            self.running = False
            QCoreApplication.instance().removeNativeEventFilter(self.events)
        self.debounce.stop()
        self.poll.stop()


def _audio_devices():
    import sounddevice as sd

    hosts = sd.query_hostapis()
    devices = sd.query_devices()
    for backend in ("Windows WASAPI", "MME", "Windows DirectSound"):
        for host in hosts:
            if host["name"] != backend:
                continue
            inputs = {
                idx: devices[idx]["name"] for idx in host["devices"]
                if devices[idx]["max_input_channels"] > 0
            }
            if inputs:
                return backend, host["default_input_device"], inputs
    return "", -1, {}


def list_devices() -> list[tuple[int, str]]:
    """Legacy numeric fallback if Core Audio discovery is unavailable at launch."""
    result = [(-1, "系统默认")]
    try:
        result.extend(_audio_devices()[2].items())
    except Exception:
        # Still let the UI open. Report device errors on explicit capture.
        logging.getLogger(__name__).warning("无法枚举音频设备", exc_info=True)
    return result


def _restart_audio(sd):
    # sounddevice 0.5.6 initializes PortAudio only on import. Its bundled Windows
    # build exports PaWasapi_UpdateDeviceList but returns paInternalError. Only
    # one device worker owns PortAudio. Never reset during a hold or a practice take.
    if sd._initialized == 1:
        sd._terminate()
    if sd._initialized == 0:
        sd._initialize()


def _route(sd, selection, current):
    backend, default, names = _audio_devices()
    if current is not None:
        key = selection if selection in current.names else current.default
        if key is None:
            raise RuntimeError("没有可用的默认麦克风，请连接设备或在设置中指定麦克风")
        if backend == "Windows WASAPI":
            return backend, endpoints.portaudio_keys(sd, names).get(key), key
        # If WASAPI is absent, never open a stale device merely because an old
        # numeric index happened to be recycled. Only trust a unique name.
        matches = [i for i, name in names.items() if name == current.names[key]]
        return backend, matches[0] if len(matches) == 1 else None, key
    if isinstance(selection, str):
        # Never reinterpret an endpoint identity as a PortAudio number.
        if backend == "Windows WASAPI":
            return backend, endpoints.portaudio_keys(sd, names).get(selection), selection
        return backend, None, None
    index = default if selection == -1 else selection
    return backend, index if index in names else None, None


class AudioDevice:
    """Serial PortAudio operations. Audio callbacks run on PortAudio's thread."""

    def __init__(self):
        self._stream = None
        self._session = None
        self.active_key = None
        self.active_name = ""
        self.packet_time = None
        self.overflowed = False

    def prepare(self, inputs: endpoints.Inputs):
        """Warm the device table while idle. Never open a stream during discovery."""
        if self._stream is not None:
            return {}
        import sounddevice as sd

        if not sd._initialized:
            _restart_audio(sd)
        backend, _, names = _audio_devices()
        keys = endpoints.portaudio_keys(sd, names) if backend == "Windows WASAPI" else {}
        if inputs.names.keys() - keys.keys():
            _restart_audio(sd)
            backend, _, names = _audio_devices()
            keys = endpoints.portaudio_keys(sd, names) if backend == "Windows WASAPI" else {}
        return {number: key for key, number in keys.items() if key in inputs.names}

    def start(self, device: int | str, on_audio: Callable[[np.ndarray], None],
              on_error: Callable[[str], None], *, cancelled=lambda: False) -> None:
        if self._stream is not None:
            raise RuntimeError("麦克风已开启")
        try:
            import sounddevice as sd

            # A press can arrive before the queued UI refresh, including from the
            # tray or the dialect practice sheet. Resolve the live input now.
            native = hasattr(sd, "_libname")
            for attempt in range(2 if native else 1):
                if cancelled():
                    return
                if native and (attempt or not sd._initialized):
                    _restart_audio(sd)
                current = None
                if native and (device == -1 or isinstance(device, str)):
                    try:
                        current = endpoints.scan()
                    except OSError:
                        if not attempt:
                            continue
                try:
                    backend, index, key = _route(sd, device, current)
                    if index is None:
                        continue
                    if cancelled():
                        return
                    self.active_key = key
                    self.active_name = current.names.get(key, "") if current is not None else ""
                    self._open(sd, backend, index, on_audio, on_error, cancelled)
                    return
                except (sd.PortAudioError, OSError):
                    self.stop()
                    if attempt or not native:
                        raise
            raise RuntimeError("所选麦克风不可用，请检查设备连接并在设置中重新选择")
        except Exception as error:
            self.stop()
            if isinstance(error, RuntimeError):
                raise
            raise RuntimeError("无法打开麦克风，请检查 Windows 麦克风权限和音频设备") from error

    def _open(self, sd, backend, index, on_audio, on_error, cancelled):
        settings = sd.WasapiSettings(auto_convert=True) if backend == "Windows WASAPI" else None
        session = self._session = object()
        self.overflowed = False

        def report(message):
            if self._session is session and not cancelled():
                self._session = None
                on_error(message)

        def capture(data, frames, clock, status):
            if self._session is not session or cancelled():
                raise sd.CallbackAbort
            try:
                if status and getattr(status, "input_overflow", False):
                    self.overflowed = True
                # PortAudio reuses its memory immediately after returning.
                on_audio(data[:, 0].copy())
            except Exception:
                report("无法处理麦克风数据，请重新开始听写")
                raise sd.CallbackAbort

        self._stream = sd.InputStream(
            device=index, samplerate=16000, channels=1, dtype="float32",
            blocksize=320, extra_settings=settings, callback=capture,
            finished_callback=lambda: report("麦克风连接中断，请检查设备后重新开始听写"),
        )
        if cancelled():
            self.stop()
            return
        self._stream.start()
        if cancelled():
            self.stop()

    def stop(self) -> None:
        self._session = None
        self.active_key = None
        self.active_name = ""
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close(ignore_errors=True)


class _MicHandoff:
    """One-way switch from a local array to the requested Bluetooth input.

    Methods run under Microphone._guard. The array is streamed immediately,
    so even a release before Bluetooth is ready retains the short utterance.
    """
    LIMIT = 1.5

    def __init__(self):
        self.finished = threading.Event()
        self.deadline = time.monotonic() + self.LIMIT
        self.end = self.last = None
        self.sent = self.skip = 0

    def stopped(self):
        return self.finished.is_set() or time.monotonic() >= self.deadline

    def prefix(self, samples, stamp):
        self.sent += len(samples)
        self.end = stamp + len(samples)*wasapi.TICKS_PER_SAMPLE if stamp else None
        self.last = float(samples[-1])

    def primary(self, samples, stamp):
        if not self.finished.is_set():
            self.finished.set()
            # Do not interleave two copies of the same time interval. Ignore
            # missing or implausibly distant clocks rather than cutting speech.
            if self.end and stamp:
                overlap = round((self.end - stamp) / wasapi.TICKS_PER_SAMPLE)
                if 0 < overlap <= min(1280, self.sent):  # at most 80 ms
                    self.skip = overlap
        if self.skip:
            trim = min(self.skip, len(samples))
            samples = samples[trim:]
            self.skip -= trim
        if self.last is not None and len(samples):
            # Smooth just the first millisecond of the splice, with no holdback.
            n = min(16, len(samples))
            samples = samples.copy()
            samples[:n] += (self.last-samples[:n])*np.linspace(1,0,n+1,dtype='f')[1:]
            self.last = None
        return samples


class Microphone:
    """Keep driver open and close latency off the UI thread. No idle stream."""

    def __init__(self):
        self._io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="TingYu-input")
        # A driver may spend hundreds of milliseconds releasing the previous
        # audio client. The next press can acquire its own shared endpoint.
        self._direct = ThreadPoolExecutor(max_workers=2, thread_name_prefix="TingYu-capture")
        self._lead = ThreadPoolExecutor(max_workers=1, thread_name_prefix="TingYu-array")
        self.inputs = None
        self._device = AudioDevice()
        self._guard = threading.Lock()
        self._cancel = None
        self.active_key = None
        self.active_name = ""
        self.using_builtin = False
        self.overflowed = False

    def prepare(self, inputs):
        # Metadata only. Do not queue any discovery work behind an active take.
        if self._cancel is not None:
            return {}
        self.inputs = inputs
        return self._io.submit(self._device.prepare, inputs).result()

    def start(self, device, on_audio, on_error, *, on_switch=None):
        if self._cancel is not None:
            raise RuntimeError("麦克风已开启")
        cancel = self._cancel = threading.Event()
        self.using_builtin = False
        self.overflowed = False
        native = self._device
        known = self.inputs
        route = (known.default if device == -1 else device) if known else None
        direct = (isinstance(route,str) and route.startswith("wasapi:{0.0.1.")
                  and route in known.names)
        delivered = False
        handoff = None

        def publish(samples=None, owner=native, *, array=None):
            nonlocal delivered
            # The first buffer can arrive inside Pa_StartStream, or much later.
            # Publish the actual endpoint before passing any samples downstream.
            with self._guard:
                if cancel.is_set():
                    return
                if array is not None:
                    if handoff.stopped() or not len(samples):
                        return
                    handoff.prefix(samples, array.packet_time)
                    self.using_builtin = True
                    self.overflowed |= array.overflowed
                elif handoff and samples is not None and owner is not native:
                    samples = handoff.primary(samples, owner.packet_time)
                    if self.using_builtin:
                        self.using_builtin = False
                        on_switch()
                    if not len(samples):
                        return
                # Keep the selected mic's voice filter and disconnection checks
                # for the entire hold, including any array samples.
                self.active_key, self.active_name = owner.active_key, owner.active_name
                self.overflowed |= owner.overflowed
                if samples is not None:
                    delivered = True
                    on_audio(samples)

        def error(message):
            if not cancel.is_set():
                on_error(message)

        def start_array(owner, key, internal):
            def stopped():
                return cancel.is_set() or handoff.stopped()
            try:
                if stopped():
                    return
                # Re-check both exact endpoints. Never use a default device
                # or a PortAudio fallback for the optional array.
                live = endpoints.scan()
                if stopped() or live.lead_for(key) != internal:
                    return
                aux = AudioDevice()
                wasapi.capture(aux,internal,live,lambda x:publish(x,owner,array=aux),stopped)
            except Exception as exc:
                logging.info("Array lead-in unavailable: %s", type(exc).__name__)
            finally:
                with self._guard:
                    lost = not cancel.is_set() and not handoff.finished.is_set() and handoff.sent
                    if lost:
                        handoff.finished.set()
                        cancel.set()
                if lost:
                    on_error("内置麦补录已结束，蓝牙麦克风尚未就绪，请检查连接")

        def connect():
            if cancel.is_set():
                return
            try:
                native.start(device, publish, error, cancelled=cancel.is_set)
                publish()
            except Exception as exc:
                error(str(exc) if isinstance(exc, RuntimeError) else "无法打开麦克风，请检查设备")
        def capture():
            owner = AudioDevice()
            def resolved(key):
                nonlocal handoff
                internal = known.lead_for(key)
                if internal and not cancel.is_set():
                    handoff = _MicHandoff()
                    self._lead.submit(start_array, owner, key, internal)
            try:
                options = {"on_resolved": resolved} if on_switch is not None else {}
                wasapi.capture(owner,device,known,lambda x:publish(x,owner),cancel.is_set,**options)
            except Exception as exc:
                # Never open a second route after audio has been delivered.
                with self._guard:
                    if handoff:
                        handoff.finished.set()
                    if cancel.is_set():
                        return
                    if not delivered:
                        logging.warning("Shared capture unavailable, retrying via PortAudio: %s",type(exc).__name__)
                        self._io.submit(connect)
                        return
                error("麦克风连接中断，请检查设备后重新开始听写")
        if direct:
            self._direct.submit(capture)
        else:
            self._io.submit(connect)

    def stop(self):
        # No more data can enter the last session after this point. The driver
        # may still take hundreds of milliseconds to release its resources.
        with self._guard:
            if self._cancel is None:
                return
            self._cancel.set()
            self._cancel = None
            self.active_key = None
            self.active_name = ""
            self.using_builtin = False
        self._io.submit(self._device.stop)

    def shutdown(self):
        self.stop()
        self._lead.shutdown(wait=False)
        self._direct.shutdown(wait=False)
        self._io.shutdown(wait=False)
