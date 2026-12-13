"""Explicit enrollment. Only a current-user DPAPI reference is persisted."""
from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import win32crypt

from isolation import RATE, condition, embedding
from memory import _FLAGS, _atomic_write

_DESCRIPTION = "TingYu private speaker reference v1"
_DESCRIPTION2 = "TingYu private speaker reference v2"
_SHAPES = {"speaker": (192,), "enroll_n": (257, 376), "k": (32, 2, 64, 298), "v": (32, 2, 298, 64)}
_SIZE = 4 * sum(math.prod(s) for s in _SHAPES.values())
MAX_SECONDS = 45
TEST_SECONDS = 8
MAX_TAKES = 6
MAX_PARTS = 10
_HEADER = struct.Struct("<4sBB")
_ROW = struct.Struct("<Bff")


def _unit(vector):
    size = np.linalg.norm(vector)
    if not np.isfinite(size) or size < 1e-6:
        raise ValueError("声音不够清楚，请重新录入")
    return np.asarray(vector / size, dtype="f")


@dataclass(frozen=True, repr=False, eq=False)
class Sample:
    vectors: np.ndarray  # robust center followed by short speech windows
    seconds: float
    quality: float

    def __post_init__(self):
        if (self.vectors.ndim != 2 or self.vectors.shape[1] != 192
                or not 1 <= len(self.vectors) <= MAX_PARTS+1
                or not np.isfinite(self.vectors).all()
                or np.max(np.abs(np.linalg.norm(self.vectors, axis=1)-1)) > .01
                or not 0 <= self.seconds <= MAX_SECONDS or not 0 <= self.quality <= 1.001):
            raise ValueError("声音样本无效")

    @property
    def center(self):
        return self.vectors[0]


@dataclass(frozen=True, repr=False, eq=False)
class Reference:
    speaker: np.ndarray
    features: dict
    samples: tuple[Sample, ...] = ()
    anchor: int = 0

    @property
    def takes(self):
        # Legacy users keep the original CAM++ match and VoxLock conditioning.
        return self.samples or (Sample(self.speaker[None], 0., .72),)

    @property
    def seconds(self):
        return sum(item.seconds for item in self.takes)

    def encode(self):
        parts = {"speaker": self.speaker, **self.features}
        if parts.keys() != _SHAPES.keys() or any(
                parts[k].shape != shape or not np.isfinite(parts[k]).all() for k, shape in _SHAPES.items()):
            raise ValueError("声音特征无效，请重新录入")
        if not 0 <= self.anchor < len(self.takes) <= MAX_TAKES:
            raise ValueError("声音样本数量无效")
        data = [_HEADER.pack(b"TYV2", len(self.takes), self.anchor)]
        for item in self.takes:
            data.append(_ROW.pack(len(item.vectors), item.seconds, item.quality))
            data.append(item.vectors.astype("<f4", copy=False).tobytes())
        data.extend(parts[k].astype("<f4", copy=False).tobytes() for k in _SHAPES)
        return b"".join(data)

    @classmethod
    def decode(cls, data):
        arrays, samples = {}, []
        offset = anchor = 0
        if len(data) > _SIZE:
            if len(data) < _SIZE + _HEADER.size:
                raise ValueError("声音档案不完整")
            magic, count, anchor = _HEADER.unpack_from(data)
            if magic != b"TYV2" or not 0 <= anchor < count <= MAX_TAKES:
                raise ValueError("声音档案版本无效")
            offset = _HEADER.size
            for _ in range(count):
                if offset + _ROW.size > len(data)-_SIZE:
                    raise ValueError("声音档案不完整")
                n, seconds, quality = _ROW.unpack_from(data, offset)
                offset += _ROW.size
                if not 1 <= n <= MAX_PARTS+1 or offset+n*192*4 > len(data)-_SIZE:
                    raise ValueError("声音档案不完整")
                vectors = np.frombuffer(data, "<f4", n*192, offset).reshape(n, 192).copy()
                samples.append(Sample(vectors, seconds, quality))
                offset += vectors.nbytes
        if len(data) != _SIZE + offset:
            raise ValueError("声音档案不完整")
        for name, shape in _SHAPES.items():
            count = math.prod(shape)
            field = np.frombuffer(data, "<f4", count, offset).reshape(shape)
            if not np.isfinite(field).all():
                raise ValueError("声音档案无效")
            arrays[name] = field
            offset += field.nbytes
        speaker = arrays.pop("speaker")
        if abs(np.linalg.norm(speaker) - 1.) > .01:
            raise ValueError("声纹无效")
        return cls(speaker, arrays, tuple(samples), anchor)


def combine(references):
    """Keep one compatible separation input, plus small match vectors from every take."""
    if not references:
        raise ValueError("请先录入声音")
    items, anchors = [], []
    for reference in references:
        anchors.append((len(items)+reference.anchor, reference.features))
        for item in reference.takes:
            if len(items) >= MAX_TAKES:
                raise ValueError(f"最多保存 {MAX_TAKES} 份样本，可重新建档")
            if items:
                scores = np.stack([s.center for s in items]) @ item.center
                if scores[0] < .40 or np.median(scores) < .43:
                    raise ValueError("这次声音与已有样本差别较大，请独自重录，或选择重新建档")
            items.append(item)
    if len(references) == 1:
        return references[0]
    # Each independent session has a vote. A long take cannot overwhelm a short one.
    center = _unit(sum(s.center * (.7 + .3 * s.quality) for s in items))
    def rank(pair):
        item = items[pair[0]]
        return .55 * float(item.center @ center) + .45 * item.quality
    index, features = max(anchors, key=rank)
    return Reference(center, features, tuple(items), index)


class VoiceStore:
    """One atomic encrypted file. No backup, export, raw waveform or history."""
    def __init__(self, path):
        self.path = Path(path)
        self._reference = None

    @property
    def exists(self):
        return self.path.is_file()

    def load(self):
        if self._reference is None:
            if not self.exists or self.path.stat().st_size > _SIZE + 65536:
                raise ValueError("请先在设置中录入你的声音")
            desc, data = win32crypt.CryptUnprotectData(self.path.read_bytes(), None, None, None, _FLAGS)
            if desc not in (_DESCRIPTION, _DESCRIPTION2):
                raise ValueError("请重新录入你的声音")
            self._reference = Reference.decode(data)
        return self._reference

    def save(self, reference):
        protected = win32crypt.CryptProtectData(reference.encode(), _DESCRIPTION2, None, None, None, _FLAGS)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.path, protected)
        self._reference = reference

    def delete(self):
        self.path.unlink(missing_ok=True)
        self._reference = None


def enroll(samples):
    """Require substantial, consistent speech before creating a reference."""
    from stream import Detector, FRAME

    x = np.asarray(samples, "f").reshape(-1)[:RATE * MAX_SECONDS]
    if len(x) < RATE * 5:
        raise ValueError("时间有点短，至少录 5 秒，建议自然说 20 到 30 秒")
    if not np.isfinite(x).all() or np.count_nonzero(np.abs(x) >= .995) > .005 * len(x):
        raise ValueError("声音过载，请调低麦克风音量后重录")
    x = x - x.mean()
    frames = x[:len(x) // FRAME * FRAME].reshape(-1, FRAME)
    levels = np.sqrt(np.mean(frames ** 2, axis=1))
    top = np.percentile(levels, 90)
    if top < .00008:
        raise ValueError("声音太小，请检查麦克风或靠近一点")
    gain = np.minimum(.09 / top, .97 / np.max(np.abs(x)))
    x *= gain
    vad = Detector()
    p = np.array([vad.probability(frame) for frame in frames])
    voiced = (p > .48) & (levels > top * .035)
    where = np.flatnonzero(voiced)
    if len(where) * FRAME < 3.6 * RATE:
        raise ValueError("清晰的人声不够，请在安静处按平常音量多读几句")
    # Split by voiced duration, so pauses and a fast ending cannot dominate the profile.
    seconds = len(where) * FRAME / RATE
    count = max(2, min(MAX_PARTS, int(seconds / 3.0)))
    first, last = where[0], where[-1] + 1
    trimmed = x[first * FRAME:last * FRAME]
    groups = np.array_split(where, count)
    parts = np.stack([embedding(x[row[0]*FRAME:(row[-1]+1)*FRAME]) for row in groups])
    consistency = parts @ parts.T
    if count == 2 and consistency[0,1] < .36:
        raise ValueError("前后的声音差别较大，请独自在安静处重录")
    typical = np.median(consistency, axis=1)
    if count > 2 and (typical.min() < .34 or np.median(typical) < .43):
        raise ValueError("有几句和其他部分不太像，请避开旁人说话再录")
    mean = _unit(np.sum(parts * np.maximum(.25, typical[:,None]), axis=0))
    center = _unit(embedding(trimmed) + mean) if len(trimmed) <= RATE * 12 else mean
    # Prefer a three-second region containing continuous speech, without clipping.
    span = math.ceil(RATE * 3 / FRAME)
    quality = voiced * (.7 + .3 * np.minimum(levels / top, 1.))
    scores = np.convolve(quality, np.ones(span), mode="valid") / span
    if count > 2:
        # Favor a clear three-second interval typical of this entire reading.
        at = np.interp(np.arange(len(scores))+span/2, [np.median(g) for g in groups], typical)
        scores *= .68 + .32*at
    start = int(np.argmax(scores)) * FRAME
    stability = float(np.clip(.6*(mean @ center) + .4*scores.max(), 0, 1))
    sample = Sample(np.vstack((center, parts)), seconds, stability)
    return Reference(center, condition(x[start:start + 3 * RATE]), (sample,))


def verify(reference, samples):
    """Private rehearsal of the actual two-stage gate. No transcription or profile updates."""
    from isolation import Selector
    from stream import Detector, Segmenter
    x = np.asarray(samples, "f").reshape(-1)[:TEST_SECONDS*RATE]
    if len(x) < 4480:
        return "试说太短，请按住说一句平时容易漏听的话"
    if not np.isfinite(x).all() or np.count_nonzero(np.abs(x) >= .995) > .005 * len(x):
        return "声音过载，试试把麦克风移远一点"
    if float(x.std()) < .00002:
        return "几乎没有收到声音，请检查麦克风和音量"
    if reference is None:
        return "请先录入一份声音样本"
    selector = Selector("mine", SimpleNamespace(load=lambda:reference))
    detector = Detector()
    tested = []
    def screen(audio, start):
        tested.append(bool(selector.screen(audio, start=start).size))
    vad = Segmenter(detector, lambda _:None, screen, positioned=True)
    for i in range(0,len(x),320):
        y = selector.feed(x[i:i+320])
        if y.size:
            vad.accept(y)
    vad.accept(selector.feed((), finish=True))
    vad.finish()
    if any(tested):
        if not all(tested):
            return "部分语音通过，建议按刚才的音量和语速再补录一份"
        return "试说通过，刚才的声音可以进入识别"
    if selector.recover(detector):
        return "复核通过，建议按刚才的说话方式补录，减少等待"
    if not tested:
        return "没有分离出清晰人声，请检查麦克风位置或补录一份"
    return "未通过声音匹配，建议用刚才的音量和说话方式补录"
