"""Event-driven shared-mode capture for the lifetime of one push to talk.

No stream exists between presses. All COM calls and releases happen on the
same dedicated input thread. PortAudio remains available as a compatibility path.
"""
from __future__ import annotations
from contextlib import contextmanager
import ctypes as ct
import struct
from uuid import UUID
import numpy as np
import endpoints as ep

_CLIENT = UUID("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2").bytes_le
_CLIENT2 = UUID("726778cd-f60a-4eda-82de-e47610cd78aa").bytes_le
_CAPTURE = UUID("c8adbd64-e71e-48a0-a4de-185c395cd317").bytes_le
_UNIFORM_SPEECH, _VOICE_TYPING = 13, 14  # AUDIO_STREAM_CATEGORY
TICKS_PER_SAMPLE = 10_000_000 // 16_000  # WASAPI packet positions use 100 ns units
_P, _UINT, _OUT = ep._P, ep._UINT, ep._OUT
_LONG = ct.c_int64
_FLAGS = 0x80000000 | 0x08000000 | 0x00040000  # convert PCM, rate conversion, event-driven
_FORMAT = struct.pack("<HHIIHHH", 3, 1, 16000, 64000, 4, 32, 0)  # mono IEEE float
_kernel = ct.WinDLL("kernel32", use_last_error=True)
_kernel.CreateEventW.argtypes = [_P,ct.c_int,ct.c_int,ct.c_wchar_p]
_kernel.CreateEventW.restype = _P
_kernel.WaitForSingleObject.argtypes = [_P,_UINT]
_kernel.WaitForSingleObject.restype = _UINT
_kernel.CloseHandle.argtypes = [_P]


@contextmanager
def _endpoint(selection):
    co = ep._ole.CoInitializeEx(None, 0)
    if co & 0xffffffff != ep._CHANGED_MODE:
        ep._check(co)
    try:
        obj, device = _P(), _P()
        hr = ep._ole.CoCreateInstance(ep._MM_DEVICE_ENUMERATOR,None,1,ep._IID_ENUMERATOR,ct.byref(obj))
        with ep._owned(hr,obj):
            if selection == -1:
                hr = ep._method(obj,4,_UINT,_UINT,_OUT)(obj,1,1,ct.byref(device))
            elif isinstance(selection,str) and selection.startswith("wasapi:{0.0.1."):
                hr = ep._method(obj,5,ct.c_wchar_p,_OUT)(obj,selection[7:],ct.byref(device))
            else:
                raise OSError("Legacy device route")
            with ep._owned(hr,device):
                key = ep._key(device)
                if selection != -1 and key != selection:
                    raise OSError("Changed microphone")
                state = _UINT()
                ep._check(ep._method(device,6,ct.POINTER(_UINT))(device,ct.byref(state)))
                if state.value & 1 != 1:
                    raise OSError("Disconnected microphone")
                yield device, key
    finally:
        if co>=0:
            ep._ole.CoUninitialize()


def _run(device, owner, event, category, deliver, cancelled):
    """Open a fresh client. Never leave an initialized stream between holds."""
    client = _P()
    iid = _CLIENT2 if category else _CLIENT
    hr = ep._method(device,3,ct.c_char_p,_UINT,_P,_OUT)(device,iid,23,None,ct.byref(client))
    with ep._owned(hr,client):
        if cancelled():
            return
        if category:
            # AudioClientProperties { cbSize, bIsOffload, eCategory, Options }.
            # This is a driver hint only. No raw mode or system-wide changes.
            props = (_UINT * 4)(16, 0, category, 0)
            ep._check(ep._method(client,16,_P)(client,ct.byref(props)))
            if cancelled():
                return
        initialize = ep._method(client,3,_UINT,_UINT,_LONG,_LONG,ct.c_char_p,_P)
        # Capacity protects the first packets against a delayed wake-up. Drain
        # each engine period instead of waiting for a full buffer.
        ep._check(initialize(client,0,_FLAGS,800000,0,_FORMAT,None))
        if cancelled():
            return
        ep._check(ep._method(client,13,_P)(client,event))
        reader = _P()
        hr = ep._method(client,14,ct.c_char_p,_OUT)(client,_CAPTURE,ct.byref(reader))
        with ep._owned(hr, reader):
            if cancelled():
                return
            ep._check(ep._method(client,10)(client))
            owner.stream_started = True
            try:
                _pump(owner,reader,event,deliver,cancelled)
            finally:
                ep._method(client,11)(client)


def capture(owner, selection, known, deliver, cancelled, *, on_resolved=None):
    """Publish each available device packet, including the first and the tail."""
    if cancelled():
        return
    with _endpoint(selection) as (device,key):
        owner.active_key = key
        owner.active_name = known.names.get(key) or ep._name(device)
        owner.overflowed = False
        owner.stream_started = False
        owner.packet_time = None
        if on_resolved is not None and not cancelled():
            on_resolved(key)
        if cancelled():
            return
        category = (_UNIFORM_SPEECH if key in known.builtins else
                    _VOICE_TYPING if key in known.bluetooth else 0)
        event = _kernel.CreateEventW(None,False,False,None)
        if not event:
            raise ct.WinError(ct.get_last_error())
        try:
            try:
                _run(device,owner,event,category,deliver,cancelled)
            except OSError:
                if not category or owner.stream_started:
                    raise
                # Older Windows versions and some drivers reject the speech
                # categories. Release the failed client before a normal open.
                if not cancelled():
                    _run(device,owner,event,0,deliver,cancelled)
        finally:
            _kernel.CloseHandle(event)


def _pump(owner, reader, event, deliver, cancelled):
    get = ep._method(reader,3,_OUT,ct.POINTER(_UINT),ct.POINTER(_UINT),_P,_P)
    release = ep._method(reader,4,_UINT)
    data, frames, flags, qpc = _P(), _UINT(), _UINT(), ct.c_uint64()
    seen = False
    ticks = 0
    while not cancelled():
        # Check the buffer even on timeout. Some Bluetooth drivers do not
        # signal their first event until the second hardware period.
        status = _kernel.WaitForSingleObject(event,10)
        if status not in (0,258):
            raise OSError("Capture event unavailable")
        if cancelled():
            return
        ticks += 1
        while not cancelled():
            qpc.value = 0
            hr = get(reader,ct.byref(data),ct.byref(frames),ct.byref(flags),None,ct.byref(qpc))
            ep._check(hr)
            if hr == 0x08890001 or not frames.value:  # AUDCLNT_S_BUFFER_EMPTY
                break
            try:
                if seen and flags.value & 1:
                    owner.overflowed = True
                n = frames.value
                if n > 32000 or (not data and not flags.value & 2):
                    raise OSError("Invalid input buffer")
                buf = (np.zeros(n,'f') if flags.value & 2 else
                       np.ctypeslib.as_array((ct.c_float*n).from_address(data.value)).copy())
            finally:
                ep._check(release(reader,frames))
            if cancelled():
                return
            seen = True
            ticks = 0
            for pos in range(0,n,320):
                if cancelled():
                    return
                owner.packet_time = (qpc.value + pos * TICKS_PER_SAMPLE
                                     if qpc.value and not flags.value & 4 else None)
                deliver(buf[pos:pos+320])
        if ticks >= 230:
            raise OSError("No microphone data")
