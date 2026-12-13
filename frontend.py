"""Causal single-microphone enhancement, 16 kHz mono. Runs outside the audio callback.

A 16 ms hop is retained to reconstruct the 50% overlapped STFT. The dry channel is
time-aligned with the neural estimate, so each decision can safely mix or bypass it.
"""
from __future__ import annotations

import functools
import logging
import math
from pathlib import Path
import numpy as np

HOP = 256
WIN = np.sqrt(np.hanning(513)[:-1]).astype("f")
EMPTY = np.empty((0, 2), "f")
_LOG = logging.getLogger(__name__)
MODES = {"auto": "智能增强", "strong": "强降噪", "off": "原声"}


@functools.lru_cache(1)
def network():
    try:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.log_severity_level = 3
        return ort.InferenceSession(str(Path(__file__).with_name("models") / "learning" / "gtcrn.onnx"),
                                    sess_options=opts, providers=["CPUExecutionProvider"])
    except Exception as exc:
        _LOG.warning("Denoiser unavailable: %s", type(exc).__name__)
        return None


def rms(samples):
    return math.sqrt(float(np.mean(np.square(samples)))) if samples.size else 0.


def _limit(x):
    if not x.size:
        return x
    peak = float(np.max(np.abs(x)))
    if peak > .95:
        # Smooth near clipping. Leave quiet syllables and consonants untouched.
        hot = np.abs(x) > .90
        x = x.copy()
        x[hot] = np.sign(x[hot]) * (.90 + .095 * np.tanh((np.abs(x[hot]) - .90) / .095))
    return x


def spectral(dry):
    """Conservative stationary-noise reduction with a soft gain floor."""
    if len(dry) < 4096:
        return dry
    padded = np.pad(dry, (HOP, HOP + (-len(dry)) % HOP))
    frames = np.lib.stride_tricks.sliding_window_view(padded, 512)[::HOP]
    stft = np.fft.rfft(frames * WIN)
    power = np.abs(stft) ** 2
    floor = np.percentile(power, 19, axis=0)
    mask = np.sqrt(np.clip(1. - 2.8 * floor / (power + 1e-12), .12, 1.))
    mask[:, :2] *= np.array([.05, .3])
    mask[1:-1] = .22 * mask[:-2] + .56 * mask[1:-1] + .22 * mask[2:]
    blocks = np.fft.irfft(stft * mask, n=512).astype("f") * WIN
    return (blocks[:-1, HOP:] + blocks[1:, :HOP]).ravel()[:len(dry)]


def low_noise(dry):
    """Return True for sustained, low-frequency room or cooling noise, not broadband hiss."""
    if len(dry) < 8192:
        return False
    frames = np.lib.stride_tricks.sliding_window_view(dry, 512)[::256]
    level = np.sqrt(np.mean(frames * frames, axis=1))
    floor, voice = np.percentile(level, [12, 90])
    if voice < .0001 or floor < .30 * voice:
        return False
    power = np.abs(np.fft.rfft(frames * WIN)) ** 2
    base = np.percentile(power, 18, axis=0)
    return bool(np.sum(base[1:14]) > .48 * np.sum(base) and
                np.mean(base[1:9]) > 9. * np.mean(base[20:180]))


def conditional(dry):
    return spectral(dry) if low_noise(dry) else dry


class FrontEnd:
    def __init__(self, mode="auto"):
        self.mode = mode
        self.net = network() if mode == "strong" else None
        self.last = np.zeros(HOP, "f")
        self.overlap = self.last.copy()
        self.pending = np.empty(0, "f")
        self.history = {}
        if self.net:
            self.history = {v.name: np.zeros(v.shape, "f") for v in self.net.get_inputs()[1:]}
        self.first = True
        self.gain = 1.
        self.peak = 0.
        self.mix = 0.
        self.floor = 0.
        self.clipped = 0
        self.frames = 0
        self.degraded = mode == "strong" and self.net is None

    def _step(self, block):
        dry = self.last
        self.last = block.copy()
        if not self.net:
            return dry, dry
        try:
            frame = np.concatenate((dry, block))
            # Shared analysis/synthesis window, hop 256, recurrent state reset each hold.
            spec = np.fft.rfft(frame * WIN).astype("c8", copy=False)
            inp = spec.view("f").reshape(1, 257, 1, 2)
            result = self.net.run(None, {"mix": inp, **self.history})
            self.history = dict(zip(self.history, result[1:]))
            out = result[0].reshape(257, 2).view("c8")[:, 0]
            wet = np.fft.irfft(out, n=512).astype("f") * WIN
            enhanced = wet[:HOP] + self.overlap
            self.overlap = wet[HOP:].copy()
            if not np.isfinite(enhanced).all() or float(np.max(np.abs(enhanced))) > 4:
                raise ArithmeticError("invalid enhancement")
            return dry, enhanced
        except Exception as exc:
            self.degraded = True
            self.net = None
            _LOG.warning("Denoising disabled for this hold: %s", type(exc).__name__)
            return dry, dry

    def feed(self, samples, finish=False):
        """Emit [aligned dry, enhanced]. Drop analysis padding and flush the actual tail."""
        x = np.asarray(samples, dtype="f").reshape(-1)
        if not np.isfinite(x).all():
            x = np.nan_to_num(x, nan=0., posinf=0., neginf=0.)
        self.frames += len(x)
        self.clipped += int(np.count_nonzero(np.abs(x) >= .995))
        if self.mode != "strong":
            return np.column_stack((x, x))
        x = np.concatenate((self.pending, x))
        remainder = len(x) % HOP
        self.pending = x[len(x) - remainder:].copy() if not finish else np.empty(0, "f")
        if finish:
            x = np.pad(x, (0, (-len(x)) % HOP + HOP))
        chunks = []
        for pos in range(0, len(x) - HOP + 1, HOP):
            dry, wet = self._step(x[pos:pos + HOP])
            if not self.first:
                chunks.append(np.column_stack((dry, wet)))
            self.first = False
        if not chunks:
            return EMPTY
        data = np.concatenate(chunks)
        return data[:remainder - HOP] if finish and remainder else data

    def detection(self, pair):
        """The VAD sees a limited, continuously adjusted stream, never a hard noise gate."""
        dry, wet = pair.T
        if self.mode == "off":
            return dry
        speech = .32 * dry + .68 * wet if self.net else dry
        level = rms(speech)
        self.peak = max(level, self.peak * .96)
        if self.mode == "auto":
            if self.peak >= .00050 or self.peak < .000009:
                self.gain = 1.
                return speech
            wanted = min(48., max(1., .004 / self.peak))
        else:
            wanted = min(24., max(1., .032 / max(.0003, self.peak)))
            if self.peak < .00004:
                wanted = 1.
        self.gain += (wanted - self.gain) * (.98 if wanted < self.gain else .42)
        return _limit(speech * self.gain)

    def render(self, pair):
        """Choose on the entire current segment. Avoid resetting the recurrent model for drafts."""
        if not len(pair):
            return np.empty(0, "f")
        dry, wet = pair.T
        if self.mode == "off":
            return np.ascontiguousarray(dry)
        if self.mode == "auto":
            # Keep a reference view for FireRed. The other recognizer can apply
            # frequency-selective processing independently, after the split.
            x = np.ascontiguousarray(dry)
            center = float(np.mean(x))
            if abs(center) > max(.003, .28 * rms(x)):
                x = x - center
            level = rms(x)
            if .000004 < level < .001:
                gain = min(64., .015 / level, .93 / max(1e-6, float(np.max(np.abs(x)))))
                if gain > 1.01:
                    x = x * gain
            return x
        # Estimate stationary background on 32 ms blocks. Disregard digital silence.
        n = len(dry) // 512
        if n > 1:
            blocks = dry[:n * 512].reshape(-1, 512)
            energies = np.sqrt(np.mean(blocks * blocks, axis=1))
            levels = energies[energies > 1e-6]
        else:
            levels = np.empty(0)
        if not len(levels):
            return np.ascontiguousarray(dry)
        noise, voice = np.percentile(levels, (12, 90))
        self.floor = float(noise / max(voice, 1e-7))
        ratio = rms(wet) / max(rms(dry), 1e-8)
        # Never boost a silent/unstable estimate, nor suppress the original completely.
        if not self.net or ratio < .03 or ratio > 1.8:
            strength = 0.
        else:
            # Never let a near-silent estimate erase a weak syllable.
            strength = float(np.clip(.54 + self.floor*1.28,.54,.93))
            strength *= min(1.,max(.30,ratio/.31))
        self.mix = float(strength)
        if self.mix:
            n = (len(dry)+319)//320
            padding = n*320-len(dry)
            p,q = (np.mean(np.pad(x,(0,padding)).reshape(n,320)**2,axis=1) for x in (dry,wet))
            retain = np.sqrt(q/(p+1.e-12))
            local = np.clip(.22+retain*1.80,.28,1.)*self.mix
            mix = np.interp(np.arange(len(dry)),np.arange(n)*320+160,local).astype("f")
            output = dry*(1.-mix)+wet*mix
        else:
            output = dry
        # Subtract only material DC, leaving an already good microphone untouched.
        center = float(np.mean(output))
        if abs(center) > max(.001, .08 * rms(output)):
            output = output - center
        # A single gain per segment avoids syllable-by-syllable pumping.
        level = rms(output)
        if level > .00008 and level < .022:
            gain = min(22., .034 / level, .93 / max(1e-6, float(np.max(np.abs(output)))))
            if gain > 1.01:
                output = output * gain
        return np.ascontiguousarray(_limit(output), dtype="f")

    def process(self, samples):
        return self.render(self.feed(samples, finish=True))
