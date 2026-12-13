"""Read-only Windows Core Audio input discovery. No audio streams or capture permissions.

Core Audio sees hot-plug events even when PortAudio still has its startup list.
Keep opaque endpoint IDs across reordering. PortAudio indices are local to one
initialization of its DLL and are resolved only by the stream owner.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes as ct
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID


@dataclass(frozen=True)
class Inputs:
    names: dict[str, str]
    default: str | None

    def rows(self):
        title = "系统默认"
        if self.default in self.names:
            title += " · " + self.names[self.default]
        elif not self.names:
            title += "（未检测到麦克风）"
        else:
            title += "（未设置）"
        rows = [(-1, title)]
        # Identically named USB devices still have independent endpoint IDs.
        counts = {}
        for name in self.names.values():
            counts[name] = counts.get(name, 0) + 1
        order = {}
        for key, name in sorted(self.names.items(), key=lambda pair: (pair[1].casefold(), pair[0])):
            if counts[name] > 1:
                order[name] = order.get(name, 0) + 1
                name = f"{name} ({order[name]})"
            rows.append((key, name))
        return rows


_P = ct.c_void_p
_OUT = ct.POINTER(_P)
_UINT = ct.c_uint32
_MM_DEVICE_ENUMERATOR = UUID("bcde0395-e52f-467c-8e3d-c4579291692e").bytes_le
_IID_ENUMERATOR = UUID("a95664d2-9614-4f35-a746-de8db63617e6").bytes_le
_FRIENDLY_NAME = UUID("a45c254e-df1c-4efd-8020-67d146a850e0").bytes_le + (14).to_bytes(4, 'little')
_NOT_FOUND = 0x80070490
_CHANGED_MODE = 0x80010106


class _Variant(ct.Structure):
    # PROPVARIANT header and the largest union member (two pointers on Windows x64).
    _fields_ = [("vt", ct.c_ushort), ("reserved", ct.c_ushort * 3), ("value", _P), ("extra", _P)]


_ole = ct.WinDLL("ole32")
_ole.CoInitializeEx.argtypes = [_P, _UINT]
_ole.CoCreateInstance.argtypes = [ct.c_char_p, _P, _UINT, ct.c_char_p, _OUT]
_ole.CoTaskMemFree.argtypes = [_P]
_ole.CoTaskMemFree.restype = None
_ole.CoUninitialize.restype = None
_ole.PropVariantClear.argtypes = [ct.POINTER(_Variant)]


def _check(hr):
    if hr < 0:
        raise OSError(f"Core Audio HRESULT 0x{hr & 0xffffffff:08x}")


def _method(obj, slot, *args):
    table = ct.cast(obj, ct.POINTER(ct.POINTER(_P))).contents
    return ct.WINFUNCTYPE(ct.c_long, _P, *args)(table[slot])


@contextmanager
def _owned(hr, obj):
    _check(hr)
    if not obj.value:
        raise OSError("Core Audio returned an empty interface")
    try:
        yield obj
    finally:
        _method(obj, 2)(obj)  # IUnknown::Release


def _key(device):
    value = _P()
    _check(_method(device, 5, _OUT)(device, ct.byref(value)))  # IMMDevice::GetId
    try:
        if not value.value:
            raise OSError("Missing endpoint ID")
        return "wasapi:" + ct.wstring_at(value)
    finally:
        _ole.CoTaskMemFree(value)


def _name(device):
    store, data = _P(), _Variant()
    hr = _method(device, 4, _UINT, _OUT)(device, 0, ct.byref(store))  # STGM_READ
    with _owned(hr, store):
        get_value = _method(store, 5, ct.c_char_p, ct.POINTER(_Variant))
        try:
            _check(get_value(store, _FRIENDLY_NAME, ct.byref(data)))
            if data.vt != 31 or not data.value:  # VT_LPWSTR
                raise OSError("Missing input name")
            return ct.wstring_at(data.value)
        finally:
            _ole.PropVariantClear(ct.byref(data))


def scan() -> Inputs:
    """One independent snapshot. Never pass an IMMDevice to another thread."""
    result = _ole.CoInitializeEx(None, 0)
    if result & 0xffffffff != _CHANGED_MODE:  # Qt may already own an STA
        _check(result)
    try:
        obj, items, count = _P(), _P(), _UINT()
        hr = _ole.CoCreateInstance(_MM_DEVICE_ENUMERATOR, None, 1, _IID_ENUMERATOR, ct.byref(obj))
        with _owned(hr, obj):
            # IMMDeviceEnumerator::EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE)
            hr = _method(obj, 3, _UINT, _UINT, _OUT)(obj, 1, 1, ct.byref(items))
            names = {}
            with _owned(hr, items):
                _check(_method(items, 3, ct.POINTER(_UINT))(items, ct.byref(count)))
                item = _method(items, 4, _UINT, _OUT)
                for index in range(count.value):
                    device = _P()
                    with _owned(item(items, index, ct.byref(device)), device):
                        names[_key(device)] = _name(device)
            # Follow the Windows multimedia input, not the communications-only role.
            device, default = _P(), None
            hr = _method(obj, 4, _UINT, _UINT, _OUT)(obj, 1, 1, ct.byref(device))
            if hr & 0xffffffff != _NOT_FOUND:
                with _owned(hr, device):
                    default = _key(device)
            if default and default not in names:
                raise OSError("Input devices changed while enumerating")
            return Inputs(names, default)
    finally:
        if result >= 0:
            _ole.CoUninitialize()


@lru_cache(maxsize=1)
def _lookup(library):
    get = ct.CDLL(library).PaWasapi_GetIMMDevice
    get.argtypes = [ct.c_int, _OUT]
    get.restype = ct.c_int
    return get


def portaudio_keys(sd, indices):
    """Map WASAPI endpoint IDs to current PortAudio indices. Pa owns the IMMDevice."""
    read_device = _lookup(sd._libname)
    result = {}
    for index in indices:
        device = _P()
        if read_device(index, ct.byref(device)) == 0 and device.value:
            result[_key(device)] = index
    return result
