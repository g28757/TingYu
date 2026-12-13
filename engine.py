"""Local ASR backends. No microphone, network, history or file-based audio input."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from firered import FireRed
from fusion import combine, alternatives
import logging
import struct
import threading
import time

BASE = Path(__file__).resolve().parent
MODELS = BASE / "models"
FINAL_DEVICE = 'GPU'
PREVIEW_DEVICE = 'NPU'
NPU_RETRY_DELAYS = (10, 30, 120)
MODEL_CODES = {'qwen':0, 'dual':2}
MODEL_NAMES = {'dual':'FireRedASR2 + Qwen3-ASR', 'qwen':'Qwen3-ASR 1.7B'}


def packet(audio, context='', model='qwen', adaptive=False):
    import numpy as np
    prompt = context[:180].encode('utf-8')
    pcm = np.clip(np.rint(audio * 32767), -32767, 32767).astype('<i2')
    # The original wire format uses the low 12 bits for the length. Code 0
    # preserves the original request for Qwen and all preview messages.
    header = len(prompt) | (MODEL_CODES[model] << 12) | (0x4000 if adaptive else 0)
    return struct.pack('<H', header) + prompt + pcm.tobytes()


class Qwen:
    def __init__(self, model_dir, device):
        import openvino_genai as genai
        props = {'INFERENCE_NUM_THREADS': 8} if device == 'CPU' else {}
        self.pipeline = genai.ASRPipeline(str(model_dir), device, **props)
        self.device = device

    def transcribe(self, samples, context=''):
        args = dict(max_new_tokens=max(40, min(384, 24 + len(samples) // 1100)))
        if context:
            args['context'] = context
        result = self.pipeline.generate(samples.tolist(), **args)
        return result.texts[0].strip()


class Engine:
    def __init__(self, cache):
        self.cache = Path(cache)
        self.preview = self.final = None
        self.preview_lock = threading.Lock()
        self._recovery = None
        self.fire = None
        self.cpu_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fire")
        self.aligner = ThreadPoolExecutor(max_workers=1, thread_name_prefix="align")
        from opencc import OpenCC
        self.converter = OpenCC('t2s')
        self.converter.convert('中文')
        self.ready = False

    def load(self):
        self.cache.mkdir(exist_ok=True, parents=True)
        from sense import Preview
        for device in dict.fromkeys([PREVIEW_DEVICE, 'CPU']):
            try:
                started = time.perf_counter()
                self.preview = Preview(MODELS/'sense', self.cache, device=device)
                logging.info("Preview %s ready in %.2fs", self.preview.device, time.perf_counter()-started)
                break
            except Exception:
                logging.exception("Preview initialization failed on %s", device)
        for device in dict.fromkeys([FINAL_DEVICE, 'CPU']):
            try:
                started = time.perf_counter()
                candidate = Qwen(MODELS/'qwen', device)
                # Verify that the selected driver can also execute the decoder.
                from benchmark import sample
                if not candidate.transcribe(sample('zh')):
                    raise RuntimeError('empty calibration result')
                self.final = candidate
                logging.info("Qwen %s ready in %.2fs", device, time.perf_counter()-started)
                break
            except Exception:
                logging.exception("Qwen initialization failed on %s", device)
        if self.final and (MODELS/'fire'/'encoder.int8.onnx').is_file():
            try:
                started = time.perf_counter()
                first = FireRed(MODELS/'fire')
                if not first.transcribe(sample('zh')):
                    raise RuntimeError('empty calibration result')
                self.fire = first
                logging.info("FireRedASR2 CPU ready in %.2fs", time.perf_counter()-started)
            except Exception:
                logging.exception("FireRedASR2 unavailable, using Qwen alone")
        self.ready = True

    def _recover_preview(self, fallback):
        """One bounded recovery run per NPU failure, independent of final ASR."""
        from benchmark import sample
        from sense import Preview
        for delay in NPU_RETRY_DELAYS:
            time.sleep(delay)
            if self.preview is not fallback:
                return
            try:
                candidate = Preview(MODELS/'sense', self.cache, device='NPU')
                if not candidate.device.startswith('NPU') or not candidate.transcribe(sample('zh')).strip():
                    raise RuntimeError('NPU calibration failed')
            except Exception as exc:
                logging.warning('NPU preview recovery failed: %s', type(exc).__name__)
                candidate = None
                continue
            # Initialization and calibration run outside the preview lock.
            with self.preview_lock:
                if self.preview is fallback:
                    self.preview = candidate
                    logging.info('NPU preview restored')
            return

    def status(self):
        modes = ['qwen'] if self.final else []
        if self.fire and self.final:
            modes.insert(0,'dual')
        return dict(preview=self.preview.device if self.preview else '',
                    final=self.final.device if self.final else '', loaded=self.ready, models=modes,
                    adaptive=True, fusion_alignment=bool(self.fire and self.final and self.preview))

    def _decode_fire(self, samples):
        # Snapshot inside the serialized worker. A different hold can already
        # be queued by the time the GPU returns for the previous one.
        try:
            text = self.fire.transcribe(samples)
            return text, getattr(self.fire, 'evidence', ()), getattr(self.fire, 'truncated', False)
        finally:
            self.fire.evidence = []
            self.fire.truncated = False

    def process(self, name, payload=b''):
        if name == 'status':
            return self.status()
        import numpy as np
        header, = struct.unpack('<H', payload[:2])
        n, code = header & 0xFFF, (header >> 12) & ~4
        if n > 1024 or code not in MODEL_CODES.values() or name not in ('preview', 'final'):
            raise ValueError('请求参数不正确')
        context = payload[2:2+n].decode('utf-8')
        samples = np.frombuffer(payload[2+n:], dtype='<i2').astype(np.float32) / 32768
        if not 400 <= samples.size <= 24 * 16000:
            raise ValueError('语音长度不正确')
        started = time.perf_counter()
        alternate = samples
        if header & 0x4000:
            try:
                from acoustics import second_view
                alternate = second_view(samples)
            except Exception as exc:
                logging.warning('Adaptive filter unavailable: %s',type(exc).__name__)
        if name == 'final' and self.final:
            job = align = None
            if code == MODEL_CODES['dual'] and self.fire:
                job = self.cpu_worker.submit(self._decode_fire, samples)
                if self.preview and samples.size <= 12*16000:
                    # Same speech, never a partial from a different utterance.
                    align = self.aligner.submit(self._preview, alternate)
            text = draft = ''
            trace = evidence = ticks = ()
            limited = False
            witness = ''
            try:
                text = self.converter.convert(self.final.transcribe(alternate, context))
            except Exception as exc:
                # Avoid logging the transcript, audio, or any vocabulary.
                logging.warning('Qwen generation failed: %s', type(exc).__name__)
            if job:
                try:
                    draft, trace, limited = job.result()
                    draft = self.converter.convert(draft)
                except Exception as exc:
                    logging.warning('FireRedASR2 failed: %s', type(exc).__name__)
            if align:
                try:
                    witness, ticks, evidence = align.result(timeout=.25 if text or draft else 3)
                except Exception as exc:
                    align.cancel()
                    logging.warning('Alignment unavailable: %s', type(exc).__name__)
            if text or draft or witness:
                reply = {'text': text or draft or witness,
                         'source': 'qwen' if text else ('fire' if draft else 'sense')}
                if draft and text:
                    try:
                        from acoustics import noisy
                        reply['text'] = combine(draft, text, context, fire=trace, noisy=noisy(samples),
                                                witness=witness, ctc=evidence, truncated=limited)
                        reply['source'] = 'dual'
                        if trace:
                            choices = alternatives(reply['text'],draft,text,context,witness)
                            if choices:
                                reply['choices'] = choices
                    except Exception as exc:
                        logging.warning('Fusion unavailable: %s', type(exc).__name__)
                if ticks:
                    reply['ticks'] = ticks
                return reply
        if not self.preview:
            if name == 'preview':
                return {'text': '', 'source': ''}
            raise RuntimeError('识别模型暂不可用')
        text, ticks, _ = self._preview(alternate)
        reply = {'text': text, 'source': 'sense', 'ms': int((time.perf_counter() - started)*1000)}
        if name == "preview" and ticks:
            reply["ticks"] = ticks
        return reply

    def _preview(self, alternate):
        with self.preview_lock:
            try:
                text = self.preview.transcribe(alternate)
            except Exception:
                if not self.preview.device.startswith('NPU'):
                    raise
                logging.warning('NPU unavailable, retrying on CPU.')
                from sense import Preview
                self.preview = Preview(MODELS/'sense', self.cache, device='CPU')
                # Only the NPU -> CPU transition (serialized by preview_lock)
                # starts a worker. Subsequent CPU requests do not schedule more.
                self._recovery = threading.Thread(
                    target=self._recover_preview, args=(self.preview,),
                    name='preview-recovery', daemon=True,
                )
                self._recovery.start()
                text = self.preview.transcribe(alternate)
            ticks = getattr(self.preview, "ticks", [])
            evidence = getattr(self.preview, "evidence", ())
            if hasattr(self.preview, 'evidence'):
                self.preview.ticks = self.preview.evidence = ()
        return (self.converter.convert(text),
                [(self.converter.convert(word), ms) for word, ms in ticks], evidence)
