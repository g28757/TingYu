"""Output only. WinMM reads a pinned in-memory PCM buffer until reset or completion."""
from __future__ import annotations
import ctypes as C
import logging
import struct

from recordings import RATE

_dll = C.WinDLL("winmm")
_fmt = struct.pack("<HHIIHHH", 1, 1, RATE, RATE * 2, 2, 16, 0)
WAVE_MAPPER = 0xffffffff
WHDR_DONE = 1
TIME_MS, TIME_SAMPLES, TIME_BYTES = 1, 2, 4


class _Header(C.Structure):
    _fields_ = [("data", C.c_void_p), ("length", C.c_uint32), ("recorded", C.c_uint32),
                ("user", C.c_size_t), ("flags", C.c_uint32), ("loops", C.c_uint32),
                ("next", C.c_void_p), ("reserved", C.c_size_t)]


def _check(code):
    if code:
        raise OSError(code, "Windows audio output failed")


class Player:
    def __init__(self):
        self.handle = C.c_void_p()
        self.header = None
        self.buffer = None
        self.origin = self.end = 0

    @property
    def playing(self):
        return self.header is not None

    def start(self, pcm: bytes, at: int):
        self.stop()
        if not isinstance(pcm, bytes) or len(pcm) % 2 or not 0 <= at < len(pcm) // 2:
            raise ValueError("Invalid playback range")
        _check(_dll.waveOutOpen(C.byref(self.handle), WAVE_MAPPER, _fmt, 0, 0, 0))
        try:
            self.origin, self.end = at, len(pcm) // 2
            self.buffer = C.c_char_p(pcm)
            addr = C.cast(self.buffer, C.c_void_p).value
            header = _Header(data=addr + at * 2, length=len(pcm) - at * 2)
            _check(_dll.waveOutPrepareHeader(self.handle, C.byref(header), C.sizeof(header)))
            self.header = header
            _check(_dll.waveOutWrite(self.handle, C.byref(header), C.sizeof(header)))
        except Exception:
            self.stop()
            raise

    def position(self):
        if not self.playing:
            return self.origin
        if self.header.flags & WHDR_DONE:
            return self.end
        value = (C.c_uint32 * 3)(TIME_SAMPLES)
        _check(_dll.waveOutGetPosition(self.handle, C.byref(value), C.sizeof(value)))
        unit, offset = value[0], value[1]
        if unit == TIME_MS:
            offset = offset * RATE // 1000
        elif unit == TIME_BYTES:
            offset //= 2
        elif unit != TIME_SAMPLES:
            raise OSError("Unsupported output clock")
        return min(self.end, self.origin + offset)

    def stop(self):
        if not self.handle.value:
            return
        if self.header is not None:
            _dll.waveOutReset(self.handle)
            status = _dll.waveOutUnprepareHeader(self.handle, C.byref(self.header), C.sizeof(self.header))
            if status and not self.header.flags & WHDR_DONE:
                # Keep the buffer pinned if a disconnected driver still owns it.
                logging.warning("Audio driver did not release playback buffer (%d)", status)
                _pending.append((self.handle, self.header, self.buffer))
                self.handle = C.c_void_p()
            self.header = None
        if self.handle.value:
            _dll.waveOutClose(self.handle)
            self.handle = C.c_void_p()
        self.buffer = None


_pending = []
