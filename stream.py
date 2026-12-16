"""16 kHz chunks → voice activity → replaceable drafts & ordered final segments."""
from __future__ import annotations

import queue
import threading
from collections import deque
import time
import logging
from pathlib import Path
import numpy as np

from engine import packet

SAMPLE_RATE = 16000
FRAME = 512
MAX_FRAMES = 370  # 11.84 s inside a 12 s static NPU input


def join_parts(parts):
    merged = ''
    for part in parts:
        word = part.strip()
        if not word:
            continue
        if merged and merged[-1].isascii() and word[0].isascii() and word[0].isalnum():
            merged += ' '
        merged += word
    return merged


class Detector:
    """Silero VAD v6.3. Keeps only the recurrent state and 64 samples of context."""
    def __init__(self):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        path = Path(__file__).with_name('models') / 'silero_vad_16k_op15.onnx'
        self.net = ort.InferenceSession(str(path), sess_options=opts, providers=['CPUExecutionProvider'])
        self.reset()

    def reset(self):
        self.ctx = np.zeros(64, np.float32)
        self.state = np.zeros((2, 1, 128), np.float32)

    def probability(self, frame):
        inputs = np.concatenate([self.ctx, frame])[None, :]
        out, self.state = self.net.run(None, dict(input=inputs, state=self.state,
                                                     sr=np.array(16000, dtype=np.int64)))
        self.ctx = frame[-64:]
        return float(out[0, 0])


class Segmenter:
    def __init__(self, vad, preview, final, frontend=None, *, positioned=False, protected=False):
        self.vad = vad
        self.vad.reset()
        self.frontend = frontend
        self.protected = protected
        self.preroll = deque(maxlen=13 if protected or (frontend and frontend.mode == "strong") else 9)
        self.current = []
        self.voiced = self.quiet = self.since_draft = 0
        self.preview = preview
        self.final = final
        self.positioned = positioned
        self.samples_seen = 0
        self.carry = np.zeros((0, 2) if frontend else 0, np.float32)

    def accept(self, samples):
        if self.frontend:
            samples = self.frontend.feed(samples)
        self._accept(samples)

    def _accept(self, samples):
        samples = np.concatenate([self.carry, samples])
        count = len(samples) // FRAME * FRAME
        for pos in range(0, count, FRAME):
            self._frame(samples[pos:pos+FRAME])
        self.carry = samples[count:].copy()

    def _frame(self, frame):
        self.samples_seen += FRAME
        probe = self.frontend.detection(frame) if self.frontend else frame
        p = self.vad.probability(probe)
        if not self.current:
            if p < (.32 if self.protected else .42):
                self.preroll.append(frame)
                return
            self.current.extend(self.preroll)
            self.preroll.clear()
        self.current.append(frame)
        if p >= (.23 if self.protected else .30):
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        self.since_draft += 1
        length = len(self.current)
        if self.quiet >= 22 or (length >= 260 and self.quiet >= 6):
            self._flush()
        elif length >= MAX_FRAMES:
            # Cut near the quietest syllable boundary in the final second.
            at = min(range(length-32, length-1),
                     key=lambda i: np.mean(self.current[i]**2) + np.mean(self.current[i-1]**2))
            tail = self.current[at:]
            self.current = self.current[:at]
            self._flush(len(tail))
            self.current = tail
            self.voiced = len(tail)
        elif self.since_draft >= 13 and self.voiced >= 3 and self.quiet < 12:
            self.preview(self._render())
            self.since_draft = 0

    def _render(self):
        samples = np.concatenate(self.current)
        return self.frontend.render(samples) if self.frontend else samples

    def _flush(self, tail=0):
        if self.voiced >= (2 if self.protected else 3):
            if self.positioned:
                # Include preroll and compensate for frames carried to the next segment.
                start = self.samples_seen - (len(self.current) + tail) * FRAME
                self.final(self._render(), start)
            else:
                self.final(self._render())
        self.current = []
        self.voiced = self.quiet = self.since_draft = 0

    def finish(self):
        if self.frontend:
            self._accept(self.frontend.feed((), finish=True))
        if self.carry.size:
            pad = (0, FRAME-len(self.carry))
            self._frame(np.pad(self.carry, (pad, (0, 0)) if self.frontend else pad))
        self._flush()
        self.vad.reset()


class SessionWorkers:
    """Three FIFO workers shared by consecutive presses.

    A new microphone can feed its own queue immediately. Collectors use the
    stateful VAD one at a time, and only one caller owns each inference pipe.
    """
    def __init__(self):
        self.queues = [queue.SimpleQueue() for _ in range(3)]
        self.threads = []
        for name, tasks in zip(('capture', 'preview', 'final'), self.queues):
            thread = threading.Thread(target=self._run, args=(tasks,),
                                      name='TingYu-' + name, daemon=True)
            thread.start()
            self.threads.append(thread)

    @staticmethod
    def _run(tasks):
        while (work := tasks.get()) is not None:
            try:
                work()
            except Exception as exc:
                logging.error("Utterance worker failed: %s", type(exc).__name__)
            finally:
                # Do not retain the last recording while the worker is idle.
                del work

    def submit(self, functions):
        for tasks, work in zip(self.queues, functions, strict=True):
            tasks.put(work)

    def close(self):
        for tasks in self.queues:
            tasks.put(None)


class Session:
    """Per-utterance worker queues. Slow final decoding never blocks the sound callback."""
    def __init__(self, vad, call, context, update, finished, meter, error, model='qwen', segment=None,
                 plan=None, voice_store=None):
        self.raw = queue.SimpleQueue()
        self.drafts = queue.Queue(2)  # latest partial or alignment plus the non-blocking stop marker
        self.finals = queue.SimpleQueue()
        self.call, self.context = call, context
        self.final_alignment = (model == "dual" and
                                getattr(getattr(call, "__self__", None), "fusion_alignment", False) is True)
        self.model = model
        self.segment = segment
        self.plan = plan
        self.anchors = {}
        self.frontend = None
        self.voice_store = voice_store
        self.device_name = ""
        self.take = None
        self._replay = False
        self.received = False
        self._first = None
        self.voice_mode = "off"
        self.match_hint = ""
        self.selector = None
        self.rejected = 0
        self.reviewed = 0
        self.adaptive = False
        self.update, self.finished, self.meter, self.error = update, finished, meter, error
        self.live = None
        self.settled = set()
        self.lock = threading.Lock()
        self.text = {}
        self.current = 0
        self.done = False
        self.failed = False
        self.vad = vad
        self.cancelled = threading.Event()
        self.threads = []

    def start(self, workers=None):
        pool = workers or SessionWorkers()
        self.threads = pool.threads
        pool.submit((self._collect, self._preview, self._final))
        if workers is None:
            pool.close()

    def open_input(self, mic, device, ready, *, builtin_lead=False):
        def first():
            self.device_name = getattr(mic, "active_name", "")
            ready()
        self._first = first
        options = {"on_switch": ready} if builtin_lead else {}
        mic.start(device, self.feed, self.error, **options)

    def feed(self, samples):
        if self.cancelled.is_set() or not len(samples):
            return
        if not self.received:
            self.received = True
            if self._first is not None:
                notify, self._first = self._first, None
                notify()
        # Include the entire first packet, even if the UI is still updating.
        self.raw.put(samples)

    def stop(self):
        self._first = None
        self.raw.put(None)

    def cancel(self):
        self.cancelled.set()
        self.take = None
        self.stop()

    def _queue_preview(self, audio, align=False):
        if self.selector and audio is not None and not align:
            # An old partial can cost more time than it would remain visible.
            # Keep processing every sample and every final under load.
            if self.raw.qsize() > 15:
                return
            audio = self.selector.screen(audio, draft=True)
            if not len(audio):
                return
        try:
            self.drafts.get_nowait()
        except queue.Empty:
            pass
        self.drafts.put((self.current, audio, align) if audio is not None else None)

    def _queue_final(self, audio, start=0):
        mine = self.selector and self.voice_mode == "mine"
        if mine and start > self.reviewed:
            self._recheck(start)
        end = start + len(audio)
        index = self.current
        if self.selector:
            audio = (self.selector.screen(audio, start=start) if self.voice_mode == "mine"
                     else self.selector.screen(audio))
            if not len(audio):
                self.rejected += 1
                with self.lock:
                    self.current += 1
                    self.anchors.pop(index, None)
                    self.settled.add(index)
                    # Resolve the slot explicitly. A rejected voice must retract
                    # its own tentative text and never displace the next segment.
                    self.text[index] = ""
                    self._report()
                if mine:
                    # A later accepted phrase must never advance the review
                    # boundary past a rejected one. Check this interval now.
                    self._recheck(min(end,self.selector.received))
                return
        self._publish(audio, start)

    def _publish(self, audio, start):
        index = self.current
        self.reviewed = max(self.reviewed, start+len(audio))
        take = self.take
        if take is not None:
            take.capture(audio, start)
        if ((self.plan and self.plan.accent and not self.final_alignment) or
                (self.live and not self._replay and len(audio)>=3200)):
            # Short presses may end before the first periodic draft. Reuse the
            # alignment lane for a fast pass over the *accepted* segment only.
            # Final recognition stays independent and can always win the race.
            self._queue_preview(audio, align=True)
        self.current += 1
        if not self._replay:
            self.finals.put((index, audio))

    def _recheck(self, end, vad=None):
        # Never replay anything already submitted. Keep positions absolute across
        # multiple phrases and across wraparound of the bounded match buffer.
        start = self.reviewed
        if end <= start or self.cancelled.is_set():
            return
        if end-start >= 3200:
            try:
                for offset, audio in self.selector.recover(vad, start, end):
                    if offset<self.reviewed or offset>=end or self.cancelled.is_set():
                        continue
                    if len(audio):
                        self._publish(audio[:end-offset], offset)
            except Exception as exc:
                logging.warning("Optional voice review skipped: %s",type(exc).__name__)
        self.reviewed = max(self.reviewed, end)

    def _collect(self, replay=None):
        release_qos = None
        # Offline audition uses this same collector, without a live input,
        # recognition workers, draft text, or a queue of retained ASR requests.
        self._replay = replay is not None
        take_next = self.raw.get if replay is None else lambda: next(replay, None)
        try:
            # An asynchronous open resolves the real endpoint on the input
            # thread. Wait for that identity before picking a voice filter.
            first = take_next()
            if first is None or self.cancelled.is_set():
                return
            if self.plan:
                from isolation import Selector, resolve
                self.voice_mode = resolve(self.plan.cfg.get("voice", "auto"), self.device_name)
                if self.voice_mode != "off":
                    self.selector = Selector(self.voice_mode, self.voice_store)
            if self.plan and self.plan.cfg["audio"] != "off":
                from frontend import FrontEnd
                # Preserve the separated voice as the first view. Filtering
                # a second copy must never affect the voiceprint or VAD.
                if not self.selector:
                    self.frontend = FrontEnd(self.plan.cfg["audio"])
                self.adaptive = (self.model=="dual" if self.selector else self.plan.cfg["audio"]=="auto")
            preview = self._queue_preview if not self._replay else (lambda _: None)
            vad = Segmenter(self.vad, preview, self._queue_final, self.frontend,
                            positioned=True, protected=self.voice_mode=="mine")
            last = 0
            while not self.cancelled.is_set():
                chunk = first if first is not None else take_next()
                first = None
                if chunk is None:
                    break
                # Neither conversion nor file I/O runs in the microphone callback.
                take = self.take
                if take is not None and not self._replay:
                    take.capture(chunk)
                if self.selector:
                    if self.selector.backlog(self.raw.qsize()) and release_qos is None:
                        from isolation import interactive_capture
                        release_qos = interactive_capture()
                    chunk = self.selector.feed(chunk)
                    if not chunk.size:
                        continue
                if time.monotonic() - last > .045:
                    last = time.monotonic()
                    self.meter(min(1., float(np.sqrt(np.mean(chunk ** 2))) * 12))
                vad.accept(chunk)
                if self.voice_mode == "mine":
                    # Leave the live preroll for the next primary segment.
                    boundary = vad.samples_seen - (len(vad.current)+len(vad.preroll))*FRAME
                    if boundary-self.reviewed >= (3200 if vad.current else 10*SAMPLE_RATE):
                        self._recheck(boundary)
            if not self.cancelled.is_set():
                if self.selector:
                    vad.accept(self.selector.feed((), finish=True))
                vad.finish()
                if self.voice_mode == "mine" and not self.cancelled.is_set():
                    self._recheck(self.selector.received, self.vad)
                    if self.current > self.rejected:
                        self.match_hint = "声音匹配已通过，但没有识别出文字"
                    elif self.selector.received < 3200:
                        self.match_hint = "这次声音太短，请等「可以说话」出现后再开口"
                    elif self.rejected:
                        self.match_hint = "声音未匹配，可在「管理我的声音」里补录或试说"
                    else:
                        self.match_hint = "没有分离出清晰人声，请检查麦克风位置或补录轻声"
        except Exception as exc:
            logging.warning("Voice processing failed: %s", type(exc).__name__)
            self.failed = True
            if self.voice_mode == "mine":
                self.error("无法筛选本人的声音，听写已停止。请检查模型或重新录入声音")
            elif self.voice_mode == "near":
                self.error("近讲筛选不可用，听写已停止。请检查模型")
            else:
                self.error('语音检测异常，请重新开始听写')
        finally:
            if release_qos is not None:
                try:
                    release_qos()
                except Exception:
                    logging.warning("Audio scheduling hint unavailable.")
            self.selector = None
            self.finals.put(None)
            if (self.live or (self.plan and self.plan.accent)) and not self.cancelled.is_set():
                self.drafts.put(None)
            else:
                self._queue_preview(None)

    def _report(self):
        """Publish UI text and a gap-free edit in the same order under self.lock."""
        ordered = sorted(self.text)
        self.update(join_parts(self.text[i] for i in ordered))
        if self.live and not self.cancelled.is_set():
            end = next((i for i,key in enumerate(ordered) if i!=key),len(ordered))
            self.live(join_parts(self.text[i] for i in range(end)))

    def _show(self, index, text, draft=False, accepted=False):
        with self.lock:
            if (self.cancelled.is_set() or self.done or index in self.settled or
                    (draft and not accepted and index < self.current)):
                return
            if not draft:
                self.settled.add(index)
            if text or not draft:
                self.text[index] = text
                self._report()

    def _preview(self):
        while (job := self.drafts.get()) is not None:
            index, audio, align = job
            if (self.done or index in self.settled or (not align and index < self.current)
                    or self.cancelled.is_set()):
                continue
            try:
                result = self.call('preview', packet(audio, adaptive=self.adaptive))
                if result.get("ticks") and self.plan and self.plan.accent:
                    with self.lock:
                        if index not in self.settled and not self.done:
                            self.anchors[index] = result["ticks"]
                if not align or self.live:
                    self._show(index, result['text'], draft=True, accepted=align)
            except Exception as e:
                logging.warning("Preview unavailable: %s", type(e).__name__)

    def _final(self):
        while (job := self.finals.get()) is not None:
            if self.cancelled.is_set():
                return
            index, audio = job
            try:
                context = self.context
                if self.plan:
                    with self.lock:
                        draft = self.text.get(index, "")
                    context = self.plan.context(draft)
                result = self.call('final', packet(audio, context, model=self.model,
                                   adaptive=self.adaptive))
                raw = result["text"].strip()
                if self.cancelled.is_set():
                    return
                with self.lock:
                    anchors = self.anchors.pop(index, ())
                ticks = result.get("ticks") or anchors
                if self.plan and raw and not getattr(self.plan,"practice",False):
                    if (self.plan.cfg.get("sentence") and self.plan.cfg.get("context") and result.get("choices")):
                        try:
                            from language import rerank
                            raw = rerank(raw,result["choices"],self.plan,audio,ticks)
                        except Exception as exc:
                            logging.warning("Sentence review skipped: %s",type(exc).__name__)
                    if self.plan.cfg.get("punctuation"):
                        try:
                            from punctuation import refine
                            raw = refine(raw,audio,ticks,context)
                        except Exception as exc:
                            logging.warning("Punctuation skipped: %s",type(exc).__name__)
                if self.plan and self.plan.cfg.get("prosody") and raw:
                    try:
                        from prosody import refine
                        raw = refine(raw, audio, context=self.plan.cfg["context"])
                    except Exception as exc:
                        logging.warning("Intonation check skipped: %s", type(exc).__name__)
                value = raw
                text = raw
                if self.plan and raw:
                    try:
                        value = self.plan.process(raw, audio, ticks)
                        text = value.text
                    except Exception as exc:
                        # Personalization must never cause an otherwise valid recognition to vanish.
                        logging.warning("Personalization skipped: %s", type(exc).__name__)
                self._show(index, text)
                if self.segment and text and not self.cancelled.is_set():
                    self.segment(value)
            except Exception as e:
                logging.warning("Final decoding unavailable: %s", type(e).__name__)
                self.failed = True
        with self.lock:
            self.done = True
            if not self.cancelled.is_set():
                self.finished(join_parts(self.text[i] for i in sorted(self.text)), self.failed)
