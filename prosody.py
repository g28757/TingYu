"""Conservative Mandarin sentence-final intonation cues for local dictation."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import numpy as np

RATE = 16000
FRAME = 768
STEP = 160


def contour(audio):
    """Estimate voiced F0 in semitones. Ignore weak or aperiodic speech."""
    x = np.asarray(audio, "f").reshape(-1)[-RATE * 5:]
    if len(x) < RATE * .5 or not np.isfinite(x).all():
        return None
    frames = np.lib.stride_tricks.sliding_window_view(x, FRAME)[::STEP]
    frames = frames.astype("d") - frames.mean(axis=1, keepdims=True)
    energy = np.mean(frames ** 2, axis=1)
    active = np.flatnonzero(energy > max(6e-9, np.percentile(energy, 92) * .0025))
    if len(active) < 32:
        return None
    frames = frames[active]
    spectrum = np.fft.rfft(frames, n=1536, axis=1)
    ac = np.fft.irfft(spectrum.real ** 2 + spectrum.imag ** 2, n=1536, axis=1)
    # Normalise for both lengths of overlapping frame at each lag.
    lag = np.arange(34, 246)
    power = np.pad(np.cumsum(frames ** 2, axis=1), ((0, 0), (1, 0)))
    norm = np.sqrt(np.maximum(1e-18, power[:, FRAME - lag] * (power[:, -1:] - power[:, lag])))
    strength = ac[:, lag] / norm
    maxima = ((strength[:, 1:-1] >= strength[:, :-2])
              & (strength[:, 1:-1] > strength[:, 2:]))
    peaks = np.where(maxima, strength[:, 1:-1], -1.)
    # Prefer the shortest plausible period to avoid tracking a subharmonic.
    best = np.argmax(peaks - .075 * np.log2(lag[1:-1] / 40), axis=1) + 1
    p = np.arange(len(active))
    mid = strength[p, best]
    left, right = strength[p, best - 1], strength[p, best + 1]
    delta = .5 * (left - right) / np.minimum(-1e-8, left - 2 * mid + right)
    period = lag[best] + np.clip(delta, -.5, .5)
    pitch = 12 * np.log2(RATE / period)
    mask = mid > .56
    if mask.sum() < 30:
        return None
    # Reject octave jumps, creaky tails and microphone glitches.
    center = np.median(pitch[mask])
    mask &= np.abs(pitch - center) < 9.5
    usable = np.convolve(mask.astype(int), np.ones(5), "same") >= 3
    mask &= usable
    if mask.sum() < 28:
        return None
    pos, f0 = active[mask], pitch[mask]
    if active[-1] - pos[-1] > 30:
        return None
    # Restrict comparison to the final phrase if there is a long pause.
    pauses = np.flatnonzero(np.diff(pos) > 38)
    start = int(pauses[-1] + 1) if len(pauses) else 0
    start = max(start, int(np.searchsorted(pos, pos[-1] - 240)))
    if len(pos) - start < 30 or pos[-1] - pos[start] < 45:
        return None
    return pos[start:], f0[start:], np.sqrt(energy[pos[start:]])


def cues(audio):
    track = contour(audio)
    if track is None:
        return None
    pos, pitch, amplitude = track
    age = pos[-1] - pos
    tail = age <= 12
    older = (age > 12) & (age <= 42)
    early = age > 42
    if tail.sum() < 5 or older.sum() < 6 or early.sum() < 12:
        return None
    base = np.median(pitch[early])
    tip = np.median(pitch[tail])
    prev = np.median(pitch[older])
    ending = pitch[tail]
    strength = np.median(amplitude[tail]) / np.median(amplitude)
    return np.asarray([
        tip - base, prev - base, tip - prev,
        np.median(ending[-4:]) - np.median(ending[:4]),
        np.percentile(pitch[age < 32], 75) - base,
        np.percentile(pitch[early], 75) - base, strength,
        np.median(pitch[-5:]) - base,
    ], dtype="f")


@lru_cache(maxsize=1)
def _tones():
    return (Path(__file__).with_name("models") / "voice" / "tones.bin").read_bytes()


def _elevated(text, values):
    # Mandarin lexical tones can rise on a statement or fall on a question.
    # Seek a raised register across the final syllables, not just an upward slope.
    tip, before, change, slope, high, spread, strength, end = values
    if strength < .14 or abs(slope) > 8. or spread > 6.5:
        return False
    tone = _tones()[ord(text[-1]) - 0x3400]
    if tone == 1:
        return tip > 3.5 and end > 2.5 and high > max(3.2, spread + .5)
    if tone == 2:
        return ((before > 2.6 and tip > -.7 and end > .7 and high > .5)
                or (tip > 3.2 and high > 3.6 and before > .3))
    if tone == 4:
        # A falling syllable may still start high in a question.
        return ((before > 2.8 and high > 3.3 and tip > -.2)
                or (before > .5 and tip > 3.1 and end > 2.))
    return ((tip > 1.2 and end > 1.4 and high > 1.5 and change > .8)
            or (tone == 5 and tip > .4 and change > 3.8 and high > 1.)
            or (high > 3.8 and before > 2.8 and tip > 2.9))


_COMMAND = re.compile(
    r"^(?:请|麻烦|帮|替我|给我|让我|把|我们要|我们将|我想|我知道|我说|我问|告诉|记住|"
    r"关闭|打开|执行|删除|输入|写成|改成|复制|粘贴|下载|设置|发送|保存|重启|关机|运行|搜索|截图)")
_DIRECT = re.compile(r"(?:吗$|^(?:请问|难道|能否|是否|有没有|可不可以|能不能)|(?:是不是|对不对|行不行|好不好)$)")
_PARTICLE = re.compile(r"[呢嘛啊呀吧]$")
_INDIRECT = re.compile(r"(?:假如|如果|因为|所以|例如|也许|可能会|或许|表示|据说|我认为|我觉得)")
_ADDRESSEE = re.compile(r"(?<![把将让给替对为向跟叫请使帮])你")


def refine(text, audio, *, context=True):
    """Only promote the last Mandarin full stop. Do not alter words or existing questions."""
    if not text.endswith("。") or audio is None:
        return text
    last = re.split(r"[。！？!?;\n；]", text[:-1])[-1].strip()
    if not re.fullmatch(r"[\u3400-\u9fff，、 ]{3,54}[\u3400-\u9fff]", last):
        return text
    direct = _DIRECT.search(last)
    if not direct and (_COMMAND.match(last) or _INDIRECT.search(last)):
        return text
    f = cues(audio)
    if f is None:
        return text
    lifted = _elevated(last, f)
    particle = _PARTICLE.search(last) and (f[2] > 1.2 or f[3] > 1.5)
    if not (direct or lifted or particle):
        return text
    if context:
        from language import question_margin
        margin = question_margin(last)
        if margin is None or not np.isfinite(margin):
            return text
        direct = bool((direct and margin > -5.) or (particle and margin > -3.))
        lifted = bool(lifted and (margin > -6. or (margin > -9. and _ADDRESSEE.search(last))))
    else:
        # Honor the separate preference to disable the context model.
        direct = bool(direct and last.endswith("吗"))
        lifted = bool(lifted and _ADDRESSEE.search(last) and not _COMMAND.match(last))
    return text[:-1] + "？" if direct or lifted else text
