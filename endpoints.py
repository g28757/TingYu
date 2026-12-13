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
    builtins: tuple[str, ...] = ()
    bluetooth: frozenset[str] = frozenset()

    def lead_for(self, selection):
        """Never guess a second input from a name, a list index or a default."""
        key = self.default if selection == -1 else selection
        if key not in self.names or key not in self.bluetooth or len(self.builtins) != 1:
            return None
        mic = self.builtins[0]
        if mic in self.names and mic != key and mic not in self.bluetooth:
            return mic
        return None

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
_CONTAINER = UUID("8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c").bytes_le + (2).to_bytes(4, "little")
_JACK = UUID("1da5d803-d492-4edd-8c23-e0c0ffee7f0e").bytes_le + (8).to_bytes(4, "little")
_HOST = UUID("00000000-0000-0000-ffff-ffffffffffff").bytes_le
_ARRAY_JACKS = {"{dff21be5-f70f-11d0-b917-00a0c9223196}",
                "{dff21be6-f70f-11d0-b917-00a0c9223196}"}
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
_cfg = ct.WinDLL("cfgmgr32")
_cfg.CM_Locate_DevNodeW.argtypes = [ct.POINTER(_UINT), ct.c_wchar_p, _UINT]
_cfg.CM_Get_Parent.argtypes = [ct.POINTER(_UINT), _UINT, _UINT]
_cfg.CM_Get_Device_IDW.argtypes = [_UINT, ct.c_wchar_p, _UINT, _UINT]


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


def _is_bluetooth(key):
    # A Bluetooth input can share the Intel audio controller with the array.
    # Check the endpoint's actual parent on the PnP tree. Fail closed on
    # unsupported drivers, unplug or a change in the Windows instance format.
    node, parent = _UINT(), _UINT()
    instance = "SWD\\MMDEVAPI\\" + key.removeprefix("wasapi:")
    name = ct.create_unicode_buffer(256)
    if (_cfg.CM_Locate_DevNodeW(ct.byref(node), instance, 0) or
            _cfg.CM_Get_Parent(ct.byref(parent), node, 0) or
            _cfg.CM_Get_Device_IDW(parent, name, len(name), 0)):
        return False
    return name.value.partition("\\")[0].upper() in {"BTHENUM", "BTHHFENUM", "BTHLEDEVICE", "BTHLE"}


def _describe(device):
    store = _P()
    hr = _method(device, 4, _UINT, _OUT)(device, 0, ct.byref(store))  # STGM_READ
    with _owned(hr, store):
        get_value = _method(store, 5, ct.c_char_p, ct.POINTER(_Variant))
        def read(prop, kind):
            data = _Variant()
            try:
                hr = get_value(store, prop, ct.byref(data))
                if hr < 0 or data.vt != kind or not data.value:
                    return None
                return ct.wstring_at(data.value) if kind == 31 else ct.string_at(data.value, 16)
            finally:
                _ole.PropVariantClear(ct.byref(data))

        name = read(_FRIENDLY_NAME, 31)  # VT_LPWSTR
        if not name:
            raise OSError("Missing input name")
        # Require both the local machine container and an actual array jack.
        # A USB webcam, virtual mic or renamed headset is never a substitute.
        internal = (read(_CONTAINER, 72) == _HOST and  # VT_CLSID
                    (read(_JACK, 31) or "").casefold() in _ARRAY_JACKS)
        return name, internal


def _name(device):
    return _describe(device)[0]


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
            names, arrays, wireless = {}, [], set()
            with _owned(hr, items):
                _check(_method(items, 3, ct.POINTER(_UINT))(items, ct.byref(count)))
                item = _method(items, 4, _UINT, _OUT)
                for index in range(count.value):
                    device = _P()
                    with _owned(item(items, index, ct.byref(device)), device):
                        key = _key(device)
                        names[key], internal = _describe(device)
                        if _is_bluetooth(key):
                            wireless.add(key)
                        elif internal:
                            arrays.append(key)
            # Follow the Windows multimedia input, not the communications-only role.
            device, default = _P(), None
            hr = _method(obj, 4, _UINT, _UINT, _OUT)(obj, 1, 1, ct.byref(device))
            if hr & 0xffffffff != _NOT_FOUND:
                with _owned(hr, device):
                    default = _key(device)
            if default and default not in names:
                raise OSError("Input devices changed while enumerating")
            return Inputs(names, default, tuple(sorted(arrays)), frozenset(wireless))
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
