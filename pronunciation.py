"""Short-lived acoustic traces and small, user-confirmed pronunciation prototypes.

No audio is serialized. Time anchors originate from a CTC pass on the same 16 kHz
segment. Missing/ambiguous anchors interpolate over voiced frames, not wall time.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

import numpy as np

from phonetics import HAN, primary, split, syllables

_WORD = re.compile(r"[\u3400-\u9fff]|[A-Za-z]+(?:['-][a-zA-Z]+)*|[0-9]")
_HOP = 320
_N = 512
_DIM = 14
_FRAMES = 24
_WINDOW = np.hanning(_N).astype("f")
_GRID = np.arange(_N // 2 + 1, dtype="f") * (16000 / _N)
_MEL = 700 * (np.geomspace(1.11, 1 + 7600 / 700, 28) - 1)
_BANDS = np.maximum(0, np.minimum((_GRID[:, None] - _MEL[:-2]) / (_MEL[1:-1] - _MEL[:-2]),
                                   (_MEL[2:] - _GRID[:, None]) / (_MEL[2:] - _MEL[1:-1]))).astype("f")
_DCT = (np.cos((np.arange(26)[:, None] + .5) * np.arange(1, 13) * np.pi / 26)
        * np.sqrt(2 / 26)).astype("f")


def _features(samples):
    samples = np.asarray(samples, "f").reshape(-1)
    if samples.size < 1600 or not np.isfinite(samples).all():
        return None
    frames = np.lib.stride_tricks.sliding_window_view(samples, _N)[::_HOP]
    x = (frames - frames.mean(axis=1, keepdims=True)) * _WINDOW
    energy = np.mean(x * x, axis=1)
    ref = float(np.percentile(energy, 90))
    if ref < 1e-9:
        return None
    good = np.flatnonzero(energy > ref * .006)
    if len(good) < 4:
        return None
    power = np.abs(np.fft.rfft(x[good], n=_N)) ** 2
    mel = np.log(np.maximum(power @ _BANDS, ref * .015)) @ _DCT
    # Remove channel coloration, retain part of the absolute spectral envelope.
    mel -= .68 * mel.mean(axis=0)
    mel[:, :2] *= .55
    # Smoothed pitch contour relative to the speaker's median, plus voicing.
    corr = np.fft.irfft(power, n=_N)[:, :200]
    corr /= np.maximum(1e-10, corr[:, :1])
    lag = corr[:, 40:].argmax(axis=1) + 40
    confidence = corr[np.arange(len(lag)), lag]
    voiced = confidence > .25
    pitch = np.zeros(len(lag), "f")
    if np.any(voiced):
        pitch[voiced] = np.clip(np.log2(np.median(lag[voiced]) / lag[voiced]), -1, 1)
    vectors = np.column_stack([mel, pitch * 4, (confidence - .33) * 6])
    vectors /= np.maximum(1., np.linalg.norm(vectors, axis=1, keepdims=True))
    return good * 20 + 16, np.rint(vectors * 100).astype("i1")


def _units(text):
    sounds = syllables()
    for match in _WORD.finditer(text):
        word = match[0].casefold()
        key = primary(text, match.start()) if word in sounds else word
        yield key, match.start(), match.end(), min(4., 1 + (len(word) - 1) * .26)


def _centers(words, frame_times, ticks):
    # Greedy outputs may contain an end-of-window punctuation spike after speech.
    anchors = []
    for idx, (token, ms) in enumerate(ticks or ()):
        if not 0 <= ms <= frame_times[-1] + 250:
            continue
        for key, start, *_ in _units(token):
            if (token[start:] == "蚌" and idx + 1 < len(ticks)
                    and ticks[idx+1][0].startswith("埠")):
                key = "beng"
            anchors.append((key, np.searchsorted(frame_times, ms)))
    edges = np.cumsum([0.] + [w[3] for w in words])
    mid = (edges[1:] + edges[:-1]) / 2
    px, py = [0.], [0.]
    alignment = SequenceMatcher(a=[w[0] for w in words], b=[a[0] for a in anchors], autojunk=False)
    for a, b, count in alignment.get_matching_blocks():
        for offset in range(count):
            i = anchors[b + offset][1]
            if py[-1] < i < len(frame_times):
                px.append(mid[a + offset])
                py.append(i)
    px.append(edges[-1])
    py.append(len(frame_times))
    # An incomplete draft must never get attached to the wrong sound. Keep a
    # parallel reading only when the two token sequences have the same shape.
    heard = ()
    if len(anchors) == len(words):
        alternate = [""] * words[-1][2]
        for (key, start, end, _), (heard_key, _) in zip(words, anchors):
            if end == start + 1:
                alternate[start] = heard_key
        heard = tuple(alternate)
    return np.interp(mid, px, py), heard


def signature(keys):
    return hashlib.blake2s("/".join(keys).encode("utf8"), digest_size=8).hexdigest()


def spoken_key(word):
    sounds = syllables()
    if not (2 <= len(word) <= 8 and HAN.fullmatch(word) and all(c in sounds for c in word)):
        return ""
    return signature(primary(word, i) for i in range(len(word)))


@dataclass(frozen=True)
class Acoustics:
    text: str
    vectors: np.ndarray
    spans: tuple
    heard: tuple = ()

    @classmethod
    def extract(cls, text, samples, ticks=()):
        words = list(_units(text))
        if not words:
            return None
        result = _features(samples)
        if result is None:
            return None
        times, features = result
        centers, heard = _centers(words, times, ticks)
        edges = [0, *np.rint((centers[1:] + centers[:-1]) * .5).astype(int), len(times)]
        spans = tuple((w[1], w[2], int(edges[i]), int(edges[i + 1])) for i, w in enumerate(words))
        return cls(text, features, spans, heard)

    def reading(self, start, stop):
        """Bounded CTC reading, at most one syllable away. Persist only the digest."""
        if not self.heard or start < 0 or stop > len(self.heard) or not 2 <= stop - start <= 8:
            return ""
        word = self.text[start:stop]
        heard = self.heard[start:stop]
        sounds = syllables()
        if (not HAN.fullmatch(word) or not all(c in sounds for c in word)
                or any(not re.fullmatch("[a-zvü]{1,7}", key) for key in heard)):
            return ""
        mismatches = [(primary(word, i), k) for i, k in enumerate(heard) if primary(word, i) != k]
        if len(mismatches) > 1:
            return ""
        if mismatches:
            a, b = map(split, mismatches[0])
            if a[0] != b[0] and a[1] != b[1]:
                return ""
        return signature(heard)

    def clip(self, start, stop):
        if start < 0 or stop <= start or stop > len(self.text) or stop - start > 28:
            return ""
        units = [s for s in self.spans if start < s[1] and stop > s[0]]
        if not units or len(units) > 10:
            return ""
        lo, hi = units[0][2], units[-1][3]
        if hi - lo < 4 or hi - lo > 180:
            return ""
        rows = self.vectors[lo:hi].astype("f")
        # Pool to a fixed budget then compare using locally elastic time warping.
        edges = np.linspace(0, len(rows), _FRAMES + 1)
        pooled = [rows[int(l):max(int(l) + 1, int(r))].mean(axis=0)
                  for l, r in zip(edges[:-1], edges[1:])]
        compact = np.rint(np.asarray(pooled)).astype("i1")
        return base64.b64encode(compact.tobytes()).decode("ascii")


def _decode(sample):
    if not isinstance(sample, str) or len(sample) != _DIM * _FRAMES * 4 // 3:
        return None
    try:
        a = np.frombuffer(base64.b64decode(sample, validate=True), dtype="i1")
        a = a.reshape((_FRAMES, _DIM)).astype("f")
        return a / np.maximum(1, np.linalg.norm(a, axis=1, keepdims=True))
    except (TypeError, ValueError):
        return None


def similarity(left: str, right: str) -> float:
    """Cosine-distance DTW, restrained to a five-frame band and penalizing stretched paths."""
    a, b = _decode(left), _decode(right)
    if a is None or b is None:
        return 0.
    cost = np.clip(1. - (a @ b.T), 0, 2).tolist()
    prior = [0.] + [float("inf")] * _FRAMES
    for i, row in enumerate(cost, 1):
        current = [float("inf")] * (_FRAMES + 1)
        for j in range(max(1, i - 5), min(_FRAMES, i + 5) + 1):
            current[j] = row[j - 1] + min(prior[j - 1], current[j - 1] + .04, prior[j] + .04)
        prior = current
    return max(0., 1. - prior[-1] / _FRAMES)
