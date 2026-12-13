"""Local 16 kHz foreground extraction. Each key hold owns all recurrent state."""
from __future__ import annotations

import functools
import hashlib
import logging
from collections import deque
from itertools import islice
from pathlib import Path
import numpy as np

ROOT = Path(__file__).with_name("models") / "voice"
RATE = 16000
MIN_PROOF = 3200
HOP = 128
WINDOW = np.hanning(513)[:-1].astype("f")
EMPTY = np.empty(0, "f")
MODES = {"auto": "跟随麦克风", "near": "近讲优先", "mine": "只听我", "off": "不筛选"}


def _speed_hint(value=None):
    """Read/write this process's Windows scheduling hint. No power plan changes."""
    import ctypes as ct
    try:
        kernel = ct.WinDLL("kernel32")
        action = kernel.GetProcessInformation if value is None else kernel.SetProcessInformation
        action.argtypes = (ct.c_void_p, ct.c_int, ct.c_void_p, ct.c_uint32)
        state = (ct.c_uint32 * 3)(*(value or (1, 0, 0)))
        # Current process, ProcessPowerThrottling, PROCESS_POWER_THROTTLING_STATE.
        if action(ct.c_void_p(-1), 4, ct.byref(state), ct.sizeof(state)):
            return tuple(state)
    except (AttributeError, OSError):
        pass
    return None


def interactive_capture():
    """Claim HighQoS for all local ONNX threads only while catching up on a hold."""
    previous = _speed_hint()
    high = (1, 1, 0)  # PROCESS_POWER_THROTTLING_EXECUTION_SPEED controlled and off.
    # Respect explicit efficiency mode and any other caller-supplied preferences.
    if previous != (1, 0, 0) or _speed_hint(high) != high:
        return lambda: None

    def restore():
        current = _speed_hint()
        if current in (None, high) and _speed_hint(previous) != previous:
            logging.warning("Could not restore automatic audio scheduling.")
    return restore


def resolve(mode, device):
    if mode == "auto":
        label = "".join(device.casefold().split()) if isinstance(device, str) else ""
        return "near" if "djimic" in label else "off"
    if mode not in MODES:
        raise ValueError("未知的人声筛选模式")
    return mode


@functools.lru_cache(maxsize=4)
def network(name):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 3 if name.startswith("vox") else 2
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.log_severity_level = 3
    return ort.InferenceSession(str(ROOT / name), opts, providers=["CPUExecutionProvider"])


def embedding(audio):
    """Chinese-English CAM++ 192-dim speaker vector, normalised for cosine scoring."""
    import kaldi_native_fbank as knf
    opts = knf.FbankOptions()
    opts.frame_opts.dither = 0.
    opts.mel_opts.num_bins = 80
    opts.mel_opts.high_freq = 0.
    fb = knf.OnlineFbank(opts)
    fb.accept_waveform(RATE, np.asarray(audio, "f").tolist())
    fb.input_finished()
    if fb.num_frames_ready < 16:
        raise ValueError("语音太短")
    mel = np.stack([fb.get_frame(i) for i in range(fb.num_frames_ready)])
    mel -= mel.mean(axis=0)
    x = network("camp.onnx").run(None, {"x": mel[None]})[0][0]
    norm = float(np.linalg.norm(x))
    if not np.isfinite(norm) or norm < 1e-6:
        raise ArithmeticError("无效的声音特征")
    return x / norm


def condition(audio):
    x = np.asarray(audio, dtype="f").reshape(1, 3 * RATE)
    values = network("vox-e.onnx").run(None, {"enroll": x})
    return dict(zip(("enroll_n", "k", "v"), values, strict=True))


class _Filter:
    """Centered analysis and overlap-add. Keep only the unfinished window."""
    batch = 8
    lookahead = 0

    def __init__(self):
        self.input = np.zeros(256, "f")
        self.tail = np.zeros(384, "f")
        self.skip = 256 + self.lookahead * HOP
        self.owed = 0
        self.closed = False

    def _step(self):
        advance = self.batch * HOP
        frames = self._predict(self.input[:advance + 384])
        self.input = self.input[advance:]
        if frames.shape != (self.batch, 512) or not np.isfinite(frames).all():
            raise ArithmeticError("人声筛选输出异常")
        summed = np.zeros(advance + 384, "f")
        summed[:384] = self.tail
        for offset in range(0, 512, HOP):
            summed[offset:offset + advance] += frames[:, offset:offset + HOP].reshape(-1)
        self.tail = summed[advance:].copy()
        drop = min(self.skip, advance)
        self.skip -= drop
        return summed[drop:advance]

    def feed(self, samples, finish=False):
        if self.closed:
            return EMPTY
        x = np.asarray(samples, "f").reshape(-1)
        if not np.isfinite(x).all():
            raise ValueError("无效的麦克风数据")
        self.owed += len(x)
        self.input = np.concatenate((self.input, x))
        window = self.batch * HOP + 384
        out = []
        while len(self.input) >= window or (finish and self.owed):
            if len(self.input) < window:
                self.input = np.pad(self.input, (0, window - len(self.input)))
            y = self._step()[:self.owed]
            self.owed -= len(y)
            out.append(y)
        self.closed = finish
        return np.clip(np.concatenate(out), -1., 1.) if out else EMPTY

    def flush(self):
        return self.feed((), finish=True)


@functools.lru_cache(maxsize=1)
def _quiet_state(model):
    """Prime only with 128 ms of synthetic silence. Never cache a user's voice."""
    blank = np.zeros((16, 257, 2), "f")
    _, state = model.run(None, {"x": blank, "xd": blank, "state": np.zeros((4, 64, 128), "f")})
    state.setflags(write=False)
    return state


class Near(_Filter):
    """Nearfield's complex spectral mask is applied to the delayed branch only."""
    batch = 4

    def __init__(self, name="n22b.onnx", lookahead=6, *, primed=False):
        self.lookahead = lookahead
        super().__init__()
        self.model = network(name)
        self.state = np.zeros((4, 64, 128), "f")
        if primed:
            # The last 32 ms of artificial context overlap the first real
            # analysis windows. Drop them again on the synthesis side.
            self.state = _quiet_state(self.model).copy()
            prefix = 4 * HOP
            self.input = np.zeros(len(self.input) + prefix, "f")
            self.skip += prefix
        self.delay = np.zeros((lookahead, 257, 2), "f")

    def _predict(self, block):
        frames = np.lib.stride_tricks.sliding_window_view(block, 512)[::HOP]
        spec = np.fft.rfft(frames * WINDOW).astype("c8", copy=False)
        x = spec.view("f").reshape(-1, 257, 2)
        pending = np.concatenate((self.delay, x))
        delayed = pending[:len(x)]
        self.delay = pending[len(x):].copy()
        y, self.state = self.model.run(None, {"x": x, "xd": delayed, "state": self.state})
        separated = y.view("c8").reshape(-1, 257)
        return np.fft.irfft(separated).astype("f") * (WINDOW / 1.5)


class Personal(_Filter):
    """VoxLock v2 streaming extraction from an explicitly enrolled reference."""
    def __init__(self, reference):
        super().__init__()
        self.model = network("vox-c.onnx")
        self.reference = reference
        self.h = np.zeros((6, 32, 256), "f")
        self.c = np.zeros_like(self.h)

    def _predict(self, block):
        args = dict(self.reference, wav=block[None], h=self.h, c=self.c)
        frames, self.h, self.c = self.model.run(None, args)
        # The decoder includes the synthesis window and an inverted 2x gain.
        return frames[0] * (-.5 / 1.5)


def _active(audio):
    """Trim leading VAD context / terminal silence only for the speaker match."""
    if len(audio) < 320:
        return EMPTY
    level = np.mean(audio[:len(audio) // 320 * 320].reshape(-1, 320) ** 2, axis=1)
    hot = np.flatnonzero(level > max(2.5e-8, np.percentile(level, 94) * .004))
    if len(hot) < 9:
        return EMPTY
    return audio[max(0, hot[0] - 2) * 320:(hot[-1] + 3) * 320]


class SpeakerCheck:
    """Veto isolated but unmatched talkers, including turns within a long segment."""
    def __init__(self, vector, samples=()):
        self.vector = vector
        self.centers = np.stack([s.center for s in samples]) if samples else None
        parts = [s.vectors[1:] for s in samples if len(s.vectors)>1]
        self.parts = np.concatenate(parts) if parts else None
        self.scores = {}

    def _match(self, audio):
        probe = embedding(audio)
        score = float(probe @ self.vector)
        if self.centers is None:
            return score
        # A closer match to a specific speaking style can help a marginal
        # global score. A lone outlier cannot replace the collective evidence.
        votes = self.centers @ probe
        best = float(np.max(votes))
        gain = .50 * max(0., best-score)
        if self.parts is not None:
            # Require two supporting windows. Longer readings get no extra votes.
            views = self.parts @ probe
            support = float(np.partition(views, -2)[-2]) if len(views) >= 2 else score
            gain += .25 * max(0., support-score)
        score += min(.065, gain)
        if len(votes) > 1:
            # A matching microphone bandwidth alone can bring one example close.
            # Require another reading to support an extended match as well.
            corroboration = float(np.partition(votes, -2)[-2])
            score = min(score, corroboration + (.015 if len(audio) >= RATE else .045))
        return score

    def _score(self, x):
        # Drafts repeatedly include the same windows. Cache scalar scores only,
        # with a small, per-hold limit and no stored waveform or identity history.
        key = hashlib.blake2b(np.ascontiguousarray(x), digest_size=16).digest()
        if key in self.scores:
            return self.scores[key]
        trimmed = _active(x)
        score = -1. if len(trimmed) < 4480 else self._match(trimmed)
        if len(self.scores) >= 72:
            del self.scores[next(iter(self.scores))]
        self.scores[key] = score
        return score

    def _brief(self, audio):
        # Short utterances can begin and end in a vowel. Give the CAM++ feature
        # extractor symmetric edges only. No padding goes into the returned speech.
        part = _active(audio)
        if not MIN_PROOF <= len(part) < 19200:
            return False
        probe = embedding(np.pad(part,(3200,3200)))
        vote = float(probe @ self.vector)
        if (len(part)<11200 and self.centers is not None and len(self.centers)>=3
                and vote>=.375 and np.count_nonzero(self.centers @ probe >= .32)>=2):
            # Very short words have less phonetic variety. Require the same
            # evidence across two feature contexts, two recordings and both
            # sides of the separator. Only used in paired final verification.
            extra = embedding(np.pad(part,(1120,1120)))
            if (float(extra@self.vector)>=.35 and
                    np.count_nonzero(self.centers @ extra>=.30)>=2):
                return True
        if len(part)<4480:
            # Never accept an isolated, very short syllable by lowering the
            # normal match threshold. Require two views and two enrollments.
            if self.centers is None or len(self.centers)<2:
                return False
            if vote<.46 or np.count_nonzero(self.centers @ probe >= .40)<2:
                return False
            other = embedding(np.pad(part,(1120,1120)))
            return float(other @ self.vector)>=.41 and np.count_nonzero(self.centers @ other>=.37)>=2
        if self.centers is None or len(self.centers)<2:
            return vote >= .50
        return vote >= .45 and np.count_nonzero(self.centers @ probe >= .39) >= 2

    def _rate(self, before, after, original, score):
        """Find a corroborated rate change, for matching only. No waveform substitution."""
        if (self.centers is None or len(self.centers)<2 or len(after)>6*RATE
                or len(after)<6400 or min(original,score)<.23 or max(original,score)<.31):
            return 1.
        short = len(after)<RATE
        for step in (.91, 1.09, .96, 1.04):
            changed = _active(self._probe(after, step))
            if len(changed)<4800:
                continue
            probe = embedding(changed)
            if (float(self.vector @ probe) >= (.54 if short else .56)
                    and np.count_nonzero(self.centers @ probe >= (.46 if short else .49)) >= 2
                    and self._score(self._probe(before,step)) >= (.51 if short else .54)):
                return step
        return 1.

    def verify_again(self, before, separated):
        """Only recover a foreground turn with evidence on both sides of the filter."""
        if len(separated) <= 2*RATE and self._brief(before) and self._brief(separated):
            return separated
        original = self._score(before)
        if original < .23:
            return EMPTY
        cutoff = .56 if len(separated)<RATE else .53
        score = self._score(separated)
        step = 1.
        if min(original, score) < cutoff:
            # An independent reading can corroborate a change of pitch/rate.
            # Perturb features only, never resample the audio given to ASR.
            step = self._rate(before,separated,original,score)
            if step == 1.:
                return EMPTY
        if len(separated) <= RATE:
            return separated
        # A confident whole-clip score is not permission for intervening talkers.
        stride = 9600
        centers = np.arange(stride//2,len(separated)+stride//2,stride)
        scores = []
        for center in centers:
            block = separated[max(0,center-stride):center+stride]
            scores.append(self._score(block if step==1. else self._probe(block, step)))
        keep = np.array(scores) >= .42
        keep &= (np.r_[False,keep[:-1]] | np.r_[keep[1:],False])
        if not keep.any():
            return EMPTY
        return self._mask(separated, centers, keep, stride)

    @staticmethod
    def _probe(signal, step):
        return np.interp(np.arange(0,len(signal),step),np.arange(len(signal)),signal).astype("f")

    def screen(self, audio, draft=False, reference_audio=None):
        trimmed = _active(audio)
        if len(trimmed) < (8000 if draft else 4480):
            if (not draft and reference_audio is not None and len(trimmed)>=MIN_PROOF
                    and self._brief(audio) and self._brief(reference_audio)):
                return audio
            return EMPTY
        score = self._match(trimmed)
        threshold = .54 if len(trimmed) < 5760 else .49 if len(trimmed) < RATE else .46
        if draft:
            threshold = max(threshold,.53)
        check = -1.
        step = 1.
        # Extraction can change vocal timbre. Only corroborate a borderline
        # match with the *same* pre-separation time span. The waveform returned
        # below always comes from the separator. Never unlock a rejected interval
        # on the basis of the unfiltered microphone alone.
        if reference_audio is not None and not draft and .23 <= score < .60:
            check = self._score(reference_audio)
            if score>=.29 and check >= max(.52, threshold):
                score = max(score, .64 * check + .36 * score)
            if score < threshold:
                step = self._rate(reference_audio, audio, check, score)
                if step != 1.:
                    score = max(score, self._score(self._probe(audio, step)))
        if len(audio) <= 2 * RATE:
            if (not draft and score < threshold and reference_audio is not None
                    and self._brief(reference_audio) and self._brief(audio)):
                return audio
            if (not draft and .39<=score<threshold and check>=threshold
                    and len(trimmed)>=RATE and self.centers is not None and len(self.centers)>=2):
                # A little extra preroll can move a weak utterance below the
                # whole-clip threshold. Require two adjacent independent local
                # matches and a stronger one on the pre-separation track.
                previous = None
                for p in range(4800,len(audio),9600):
                    lo,hi = max(0,p-9600),p+9600
                    wet = self._score(audio[lo:hi])
                    dry = self._score(reference_audio[lo:hi]) if wet>=.44 else -1.
                    if wet>=.44 and dry>=.46:
                        if previous is not None and max(previous,dry)>=.54:
                            return audio
                        previous = dry
                    else:
                        previous = None
            return audio if score >= threshold else EMPTY

        # A single whole-utterance score can conceal a turn by another person.
        # Mask rejected intervals before preview, ASR, alignment or learning.
        length = len(audio)
        stride = 9600
        centers = np.arange(stride // 2, length + stride // 2, stride)
        scores = np.array([self._score(audio[max(0, p - stride):p + stride] if step==1.
                          else self._probe(audio[max(0,p-stride):p+stride],step)) for p in centers])
        # In a confidently matched utterance a short coda or switch of language
        # carries less identity information. Preserve weak adjacent evidence,
        # while a sustained turn by another talker still has a gap in the mask.
        keep = scores >= (.33 if score >= .60 else .43 if score >= threshold else .51)
        left = np.r_[False, keep[:-1]]
        right = np.r_[keep[1:], False]
        if score < threshold:
            # A single similar syllable in an otherwise unmatched turn is not
            # enough to unlock transcription. Require neighboring matches.
            keep &= left | right
        elif score >= .60 and len(keep) >= 2:
            keep |= (left & right & (scores > .20)) | ((left | right) & (scores > .27))
            if length - centers[-1] < 1600 and keep[-2] and scores[-2] > .35:
                keep[-1] = True
        if not draft and reference_audio is not None and score>=threshold and keep.any():
            # Only consider an immediate neighbor of an established match.
            # A gap cannot propagate through a second unidentified window.
            neighbors = np.r_[False,keep[:-1]] | np.r_[keep[1:],False]
            for index in np.flatnonzero(neighbors & ~keep & (scores>=.20)):
                p = centers[index]
                raw = reference_audio[max(0,p-stride):p+stride]
                vote = self._score(raw if step==1. else self._probe(raw,step))
                if vote>=.49 and scores[index]*.55+vote*.45>=.37:
                    keep[index] = True
                elif (min(check,score)>=threshold and scores[index]>=.32 and vote>=.32
                      and self.centers is not None and len(self.centers)>=2):
                    # Window edges often split a syllable. A larger probe may
                    # straddle the same speaker but must still match on BOTH
                    # tracks. Do not walk further into an unverified turn.
                    lo, hi = max(0,p-14400), p+14400
                    wide = self._score(audio[lo:hi])
                    whole = self._score(reference_audio[lo:hi])
                    if min(wide,whole)>=.405 and (wide+whole+vote+scores[index])>=1.59:
                        keep[index] = True
        if not keep.any():
            return EMPTY
        return self._mask(audio, centers, keep, stride)

    @staticmethod
    def _mask(audio, centers, keep, stride):
        if keep.all():
            return audio
        # Short fades suppress clicks. Do not join unrelated syllables across a gap.
        mask = np.zeros(len(audio) + 320, "f")
        for p in centers[keep]:
            lo = max(0, p - stride // 2 - 1760)
            mask[lo:p + stride // 2 + 2080] = 1.
        mask = np.cumsum(mask)
        return audio * ((mask[320:] - mask[:-320]) / 320.)


class _FirstSound:
    """Restore a clipped attack only *after* the ordinary foreground decision."""
    window = 4096  # 256 ms of context around the attack
    max_wait = 3072  # allow up to 192 ms between readiness and the first word

    def __init__(self):
        self.raw = np.empty(self.window + self.max_wait, "f")
        self.filtered = np.empty_like(self.raw)
        self.count = 0
        self.offset = None
        self.repair = None

    def _attenuated(self, pos):
        early = self.raw[pos:pos+1280]
        first = self.filtered[pos:pos+1280]
        later = self.raw[pos+2048:pos+self.window]
        body = self.filtered[pos+2048:pos+self.window]
        signal, kept = early @ early, first @ first
        if signal < len(early) * .0004**2 or body @ body < max(len(body)*.003**2, .30*(later @ later)):
            return False
        if pos:
            # A delayed attack must retain foreground evidence above the
            # selector's suppression floor and have lost at least half its RMS.
            return .003*signal <= kept <= .25*signal
        return kept <= .45*signal

    def observe(self, raw, clean):
        if self.raw is None:
            return
        size = min(len(clean), len(self.raw) - self.count)
        if not size:
            return
        end = self.count + size
        self.raw[self.count:end] = raw[:size]
        self.filtered[self.count:end] = clean[:size]
        self.count = end
        if end < self.window:
            return
        if self.offset is None:
            # Preserve the original fast path. Only search farther if it did
            # not find a suppressed attack and a short quiet interval preceded speech.
            self.offset = 0
            if not self._attenuated(0):
                energy = np.mean(self.raw[:self.window].reshape(-1, 256)**2, axis=1)
                active = np.flatnonzero(energy >= .0025**2)
                onset = int(active[0])*256 if len(active) else 0
                if not 1024 <= onset <= self.max_wait+256:
                    self.raw = None
                    return
                self.offset = onset-256
        pos = self.offset
        length = pos + self.window
        if end < length:
            return
        if pos and not self._attenuated(pos):
            self.raw = None
            return
        source, self.raw = self.raw[:length], None
        self.filtered = self.filtered[:length]
        first = self.filtered[pos:pos+1280]
        try:
            improved = Near(primed=True).feed(source, finish=True)[pos:pos+2560].copy()
        except Exception:
            # The original, separated audio is still available.
            return
        if improved[:1280] @ improved[:1280] <= 1.3 * (first @ first):
            return
        # Blend the last 32 ms back into the original filtered signal. The
        # unfiltered channel must never be passed to VAD, ASR or personalization.
        fade = np.linspace(0., 1., 512, dtype="f")
        if pos:
            improved[:128] += (1.-fade[::4]) * (self.filtered[pos:pos+128]-improved[:128])
        improved[2048:] += fade * (self.filtered[pos+2048:pos+2560] - improved[2048:])
        self.repair = improved

    def restore(self, audio):
        # A later VAD start or a discarded first turn must never pick up this audio.
        if self.repair is None or not np.array_equal(audio[:len(self.filtered)], self.filtered):
            return audio
        result = audio.copy()
        result[self.offset:self.offset+len(self.repair)] = self.repair
        return result


class NearCheck:
    """Reject isolated leaks. Keep a foreground cue only for this key hold."""
    def __init__(self):
        self.anchor = None
        self.level = 0.
        # Only scalar energies, covering at most one 12-second VAD segment.
        self.energy = deque(maxlen=750)

    def screen(self, audio, draft=False):
        if len(audio) < 3200:
            return EMPTY
        frames = audio[:len(audio) // 512 * 512].reshape(-1, 512)
        powers = np.mean(frames ** 2, axis=1)
        body, high = np.sqrt(np.percentile(powers, [55, 85]))
        if self.energy:
            count = (len(audio) + 255) // 256
            values = list(islice(reversed(self.energy), count))
            input_power, kept_power = np.mean(values, axis=0) / 256
            # Require sustained energy if a quiet result also lost most of the
            # input to the mask. An intrinsically weak microphone is exempt here.
            if (input_power > .002 ** 2 and kept_power < .015 ** 2
                    and kept_power < .50 * input_power and (draft or body < .0018)):
                return EMPTY
        # Sparse leftovers can still trigger Silero. Retain sustained soft speech.
        if high < .0014 or (high < .0055 and body < .0011):
            return EMPTY
        if draft and body < .002 and high < .010:
            return EMPTY
        voiced = _active(audio)
        if len(voiced) < 3200:
            return EMPTY
        # After a clear turn, take extra care with a much fainter second speaker.
        # A closer new speaker must remain eligible in this mode.
        if self.anchor is not None and high < self.level * .36:
            if len(voiced) < 5600 or float(self.anchor @ embedding(voiced)) < .34:
                return EMPTY
        if not draft and len(voiced) >= 17600 and high > self.level * 1.08:
            self.anchor = embedding(voiced)
            self.level = float(high)
        return audio


class Selector:
    """No path from the dry microphone to the recognizer bypasses separation."""
    def __init__(self, mode, store=None):
        self.mode = mode
        self.check = None
        self.onset = None
        self.received = 0
        if mode == "mine":
            reference = store.load()
            self.check = SpeakerCheck(reference.speaker, getattr(reference, "samples", ()))
            self.net = Personal(reference.features)
            # One segment plus preroll. Used only to corroborate identity on
            # difficult finals, even when recording history is turned off.
            self.match_audio = np.zeros(13 * RATE, "f")
        elif mode == "near":
            self.net = Near()
            self.check = NearCheck()
            self.onset = _FirstSound()
        else:
            raise ValueError("请先选择人声筛选模式")
        self.pending = EMPTY
        self.partial = EMPTY
        self.in_power = self.out_power = 0.
        self.gain = self.input_gain = self.output_gain = 1.
        self.peak = 0.

    def backlog(self, packets):
        """Each packet spans 20 ms. Signal slow processing at 160 ms behind."""
        if self.mode == "mine":
            if packets >= 8:
                self.net.batch = 16
                return True
            elif packets <= 2:
                self.net.batch = 8
        return False

    def _condition(self, samples, finish):
        # Some Bluetooth drivers deliver exceptionally small samples. Restore
        # headroom before separation, while retaining differences in talker level.
        # Once speech is audible, slow peak decay keeps the gain down in pauses.
        x = np.concatenate((self.partial, np.asarray(samples, "f").reshape(-1)))
        end = len(x) if finish else len(x) // 320 * 320
        self.partial = x[end:].copy()
        for pos in range(0, end, 320):
            chunk = x[pos:pos + 320]
            self.peak = max(self.peak * .998, float(chunk @ chunk / len(chunk)) ** .5)
            gain = 1.
            if .000009 < self.peak < .015:
                gain = min(128., .034 / self.peak, (.015 / self.peak) ** 2)
            if gain > self.input_gain:
                gain = .60 * self.input_gain + .40 * gain
                chunk *= np.linspace(self.input_gain, gain, len(chunk), dtype="f")
            elif gain != 1.:
                chunk *= gain
            self.input_gain = gain
        return x[:end]

    def feed(self, samples, finish=False):
        # For Nearfield the unmodified level is itself a distance cue. Let it
        # separate first. Only the speaker-conditioned model gets input gain.
        if self.mode == "mine":
            samples = self._condition(samples, finish)
        else:
            samples = np.asarray(samples, "f").reshape(-1)
        self.pending = np.concatenate((self.pending, samples))
        clean = self.net.feed(samples, finish)
        raw = self.pending[:len(clean)]
        self.pending = self.pending[len(clean):].copy()
        if self.mode == "mine" and len(raw):
            self.received += len(raw)
            buf = self.match_audio
            tail = raw[-len(buf):]
            index = (self.received - len(tail)) % len(buf)
            split = min(len(tail), len(buf) - index)
            buf[index:index+split] = tail[:split]
            buf[:len(tail)-split] = tail[split:]
        # Suppressed fragments can otherwise get boosted by a subsequent recognizer.
        # Estimate over ~100 ms, with fast recovery for a new word.
        for pos in range(0, len(clean), 256):
            a, b = raw[pos:pos + 256], clean[pos:pos + 256]
            pa, pb = float(a @ a), float(b @ b)
            self.in_power = .84 * self.in_power + .16 * pa
            self.out_power = .84 * self.out_power + .16 * pb
            ratio = self.out_power / (1e-9 + self.in_power)
            target = min(1., max(0., (ratio - .003) / .018))
            if target < self.gain:
                target = .68 * self.gain + .32 * target
            boost = 1.
            if self.mode == "near":
                self.check.energy.append((pa, pb))
                self.peak = max(self.peak * .998, (self.in_power / 256) ** .5)
                if .000009 < self.peak < .0035 and ratio > .08:
                    boost = min(128., .020 / self.peak, (.0035 / self.peak) ** 2)
                    if boost > self.output_gain:
                        boost = .72 * self.output_gain + .28 * boost
            if target < 1. or self.gain < 1. or boost != 1. or self.output_gain != 1.:
                b *= np.linspace(self.gain * min(boost, self.output_gain), target * boost, len(b), dtype="f")
            self.gain = target
            self.output_gain = boost
        np.clip(clean, -1., 1., out=clean)
        if self.onset is not None:
            self.onset.observe(raw, clean)
        return clean

    def _aligned(self, start, end):
        buf = self.match_audio
        if start < max(0, self.received-len(buf)) or start >= end or end > self.received:
            return None
        index, size = start % len(buf), end - start
        result = buf[index:index+size]
        if len(result) < size:
            result = np.concatenate((result, buf[:size-len(result)]))
        return result

    def screen(self, audio, draft=False, start=None):
        if self.mode == "mine" and start is not None and not draft:
            end = start+len(audio)
            aligned = self._aligned(start,min(end,self.received)) if end <= self.received+511 else None
            kept = self.check.screen(audio, reference_audio=aligned)
        else:
            kept = self.check.screen(audio, draft)
        if self.onset is not None:
            if kept.size:
                kept = self.onset.restore(kept)
            if not draft:
                self.onset = None
        return kept

    def recover(self, vad, start=0, end=None):
        """Recheck a missed interval. No drafts, no raw audio output."""
        from stream import Detector, Segmenter
        if self.mode != "mine":
            return []
        signal = self._aligned(start, self.received if end is None else end)
        if signal is None or len(signal) < MIN_PROOF:
            return []
        if self.check._score(signal) < .23 and not self.check._brief(signal):
            return []
        near = Selector("near")
        recovered = []
        def accept(audio, offset):
            separated = near.screen(audio)
            if separated.size:
                kept = self.check.verify_again(signal[offset:offset+len(separated)], separated)
                if kept.size:
                    recovered.append((start+offset, kept))
        # During a live hold the primary VAD still owns its recurrent state.
        segmenter = Segmenter(vad if vad is not None else Detector(), lambda _:None, accept,
                              positioned=True,protected=True)
        for pos in range(0,len(signal),3200):
            segmenter.accept(near.feed(signal[pos:pos+3200]))
        segmenter.accept(near.feed((),finish=True))
        segmenter.finish()
        return recovered
