"""One pair of time-aligned, locally encrypted tracks per completed dictation."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import logging
import os
import shutil
from pathlib import Path
import re
import struct
import time
import uuid

import numpy as np
import pywintypes
import win32crypt

from memory import _atomic_write, _FLAGS

RATE = 16_000
MAX_BYTES = 10_000_000_000  # Decimal GB, both channels including encryption and block padding.
PAGE_SIZE = 40
_FILENAME = re.compile(r"take-(?:[0-9]{2}|[0-9]{16})\.bin\Z")
MAX_SAMPLES = RATE * 900
_BLOCK = RATE * 16 * 2  # bytes per channel. Limit memory use while encrypting long takes.
_LENGTH = struct.Struct("<I")
_DESCRIPTION = "TingYu paired recording v1"
_MODES = ("auto", "strong", "off", "near", "mine")


def _pcm(audio):
    samples = np.asarray(audio, dtype="f").reshape(-1)
    if not np.isfinite(samples).all():
        samples = np.nan_to_num(samples, nan=0., posinf=0., neginf=0.)
    return np.clip(np.rint(samples * 32767), -32767, 32767).astype("<i2").tobytes()


class Take:
    """Owned by the collector until the hold finishes. Do not retain any text here."""
    def __init__(self):
        self.uid = uuid.uuid4().hex
        self.created = time.time()
        self.raw = bytearray()
        self.clean = bytearray()
        self.kept = 0
        self.failed = False

    def capture(self, audio, start=None):
        if self.failed:
            return
        try:
            if start is None:
                remaining = MAX_SAMPLES - len(self.raw) // 2
                if remaining > 0:
                    self.raw.extend(_pcm(audio[:remaining]))
                return
            # The last VAD frame can include synthetic tail padding. Never include
            # it on the shared timeline, and never fill a rejected gap with raw PCM.
            at = 2 * start
            if at >= len(self.raw):
                return
            if at < len(self.clean):
                raise ValueError("Overlapping final audio")
            data = _pcm(audio[:(len(self.raw) - at) // 2])
            self.clean.extend(bytes(at - len(self.clean)))
            self.clean.extend(data)
            self.kept += len(data) // 2
        except Exception as error:
            self.failed = True
            self.raw.clear()
            self.clean.clear()
            logging.warning("Recording skipped: %s", type(error).__name__)


def audition(pcm, mode, store, cancelled):
    """Re-run the recorded selection mode in memory, only after a user click."""
    from types import SimpleNamespace
    from stream import Detector, Session
    if cancelled.is_set():
        return None
    if mode not in _MODES or not 0 < len(pcm) <= 2*MAX_SAMPLES or len(pcm)%2:
        raise ValueError("Invalid audition request")
    # Never silently replace 'mine' with dry or near audio if the profile
    # has been removed. Detector owns independent recurrent state on CPU.
    filtered = mode in ("near","mine")
    plan = SimpleNamespace(accent=False, cfg={"voice": mode if filtered else "off",
                                             "audio": "off" if filtered else mode})
    errors = []
    session = Session(Detector(), None, "", lambda _:None, None, lambda _:None,
                      errors.append, plan=plan, voice_store=store)
    session.cancelled = cancelled
    session.take = take = Take()
    take.raw = bytearray(pcm)
    data = np.frombuffer(pcm, "<i2")
    frames = (data[i:i+320].astype("f") / 32767 for i in range(0,len(data),320))
    session._collect(replay=frames)
    if cancelled.is_set():
        return None
    if errors or session.failed or take.failed:
        raise RuntimeError("Audition failed")
    take.clean.extend(bytes(len(pcm)-len(take.clean)))
    return bytes(take.clean), take.kept


@dataclass(frozen=True)
class Entry:
    uid: str
    sequence: int
    created: float
    samples: int
    kept: int
    mode: str

    def __post_init__(self):
        if (not re.fullmatch("[a-f0-9]{32}", self.uid) or self.mode not in _MODES
                or type(self.sequence) is not int or self.sequence < 1
                or type(self.samples) is not int or not 0 < self.samples <= MAX_SAMPLES
                or type(self.kept) is not int or not 0 <= self.kept <= self.samples
                or not 0 < self.created < 253402300799):
            raise ValueError("Invalid recording")


def _protect(data, context=None):
    body = win32crypt.CryptProtectData(data, _DESCRIPTION, context, None, None, _FLAGS)
    return _LENGTH.pack(len(body)) + body


def _read(source, limit, context=None):
    prefix = source.read(_LENGTH.size)
    if len(prefix) != _LENGTH.size:
        raise ValueError("Incomplete recording")
    size, = _LENGTH.unpack(prefix)
    if not 0 < size <= limit + 4096:
        raise ValueError("Invalid protected block")
    body = source.read(size)
    if len(body) != size:
        raise ValueError("Incomplete recording")
    desc, data = win32crypt.CryptUnprotectData(body, context, None, None, _FLAGS)
    if desc != _DESCRIPTION or len(data) > limit:
        raise ValueError("Unexpected recording format")
    return data


def _blocks(entry, take):
    yield _protect(json.dumps(asdict(entry)).encode())
    for i in range(0, len(take.raw), _BLOCK):
        raw = take.raw[i:i + _BLOCK]
        clean = take.clean[i:i + _BLOCK]
        clean.extend(bytes(len(raw) - len(clean)))
        # Bind each pair to this take and this position, including trailing silence.
        yield _protect(bytes(raw + clean), f"{entry.uid}/{i}".encode())


class Archive:
    """Single worker, append in sequence order. Existing 10-slot files stay readable."""
    def __init__(self, directory: Path, budget=MAX_BYTES):
        self.directory = Path(directory)
        self.budget = max(0,min(MAX_BYTES,int(budget)))
        self._files = None
        self._used = 0
        self._headers = {}
        self._next = 1

    def cleanup(self):
        for path in self.directory.glob(".ty-????????"):
            if path.is_file() and not path.is_symlink():
                path.unlink(missing_ok=True)
        self._files = None
        self._headers.clear()

    @staticmethod
    def _cost(n):
        return (n+4095)//4096*4096

    def _header(self,path):
        stat = path.stat(follow_symlinks=False)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unexpected file type")
        stamp = (stat.st_size,stat.st_mtime_ns)
        if path not in self._headers or self._headers[path][0]!=stamp:
            with path.open("rb") as source:
                entry = Entry(**json.loads(_read(source,2048)))
            if len(self._headers)>PAGE_SIZE*4:
                self._headers.pop(next(iter(self._headers)))
            self._headers[path] = stamp,entry
        return self._headers[path][1]

    def _index(self):
        if self._files is not None:
            return
        files = []
        if self.directory.is_dir():
            with os.scandir(self.directory) as directory:
                for item in directory:
                    if not _FILENAME.fullmatch(item.name) or not item.is_file(follow_symlinks=False):
                        continue
                    path = Path(item.path)
                    size = self._cost(item.stat(follow_symlinks=False).st_size)
                    digits = path.stem[5:]
                    # Previous files used rotating slots. Read their encrypted
                    # sequence once. New names contain only a monotonic ordinal.
                    number = int(digits)
                    if len(digits)==2:
                        try:
                            number = self._header(path).sequence
                        except (OSError,ValueError,TypeError,pywintypes.error):
                            number = 0
                    files.append((number,path,size))
        files.sort(key=lambda x:x[0])
        self._files = {p:(seq,size) for seq,p,size in files}
        self._used = sum(x[2] for x in files)
        self._next = max(self._next,files[-1][0]+1 if files else 1)

    @property
    def slots(self):
        self._index()
        return tuple(self._files)

    @property
    def used(self):
        self._index()
        return self._used

    def page(self, number=0, size=PAGE_SIZE):
        from itertools import islice
        self._index()
        count = len(self._files)
        last = max(0,(count-1)//size)
        number = min(last,max(0,number))
        entries, broken = [], 0
        for path in islice(reversed(self._files),number*size,(number+1)*size):
            try:
                entries.append(self._header(path))
            except (OSError,ValueError,TypeError,pywintypes.error):
                broken += 1
        return entries,broken,count,self._used,number

    def list(self):
        self._index()
        return self.page(0,max(1,len(self._files)))[:2]

    def _drop(self,path):
        path.unlink(missing_ok=True)
        self._used -= self._files.pop(path)[1]
        self._headers.pop(path,None)

    def save(self, take, mode):
        if take.failed or not take.raw:
            raise ValueError("Missing captured audio")
        self.directory.mkdir(parents=True, exist_ok=True)
        self._index()
        sequence = self._next
        entry = Entry(take.uid, sequence, take.created, len(take.raw)//2, take.kept, mode)
        path = self.directory / f"take-{sequence:016d}.bin"
        if os.path.lexists(path) or sequence>=10**16:
            raise FileExistsError("Unexpected archive collision")
        # Encrypt before eviction. Include every DPAPI envelope and round up
        # to whole filesystem blocks. The atomic temporary file fits as well.
        blocks = tuple(_blocks(entry, take))
        size = self._cost(sum(map(len,blocks)))
        if size>self.budget or shutil.disk_usage(self.directory).free<size:
            raise OSError("Recording exceeds local space")
        while self._files and self._used+size>self.budget:
            self._drop(next(iter(self._files)))
        _atomic_write(path,blocks)
        self._files[path] = sequence,size
        self._used += size
        self._next += 1
        return entry

    def _find(self, uid):
        self._index()
        for path,(_,entry) in list(self._headers.items()):
            if entry.uid == uid and path in self._files and self._header(path)==entry:
                return entry,path
        for path in reversed(self._files):
            try:
                entry = self._header(path)
            except (OSError,ValueError,TypeError,pywintypes.error):
                continue
            if entry.uid == uid:
                return entry,path
        raise FileNotFoundError("Recording no longer available")

    def read(self, uid):
        entry, path = self._find(uid)
        tracks = bytearray(), bytearray()
        with path.open("rb") as source:
            if Entry(**json.loads(_read(source, 2048))) != entry:
                raise ValueError("Recording changed")
            size = entry.samples * 2
            for i in range(0, size, _BLOCK):
                n = min(_BLOCK, size - i)
                block = _read(source, n * 2, f"{uid}/{i}".encode())
                if len(block) != n * 2:
                    raise ValueError("Mismatched track lengths")
                tracks[0].extend(block[:n])
                tracks[1].extend(block[n:])
            if source.read(1):
                raise ValueError("Unexpected data after last block")
        return tuple(bytes(track) for track in tracks)

    def delete(self, uid):
        self._drop(self._find(uid)[1])

    def clear(self):
        self.cleanup()
        for path in self.slots:
            self._drop(path)
