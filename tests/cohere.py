"""Evaluation-only CPU transcriber for melser/cohere-transcribe-2.0-onnx.

Uses the unpacked, batch-one, three-graph format documented in FORMAT.md.
All front-end tables, token text and prompts come from the local bundle.
"""
import json
from pathlib import Path

import numpy as np
import onnxruntime as ort
from opencc import OpenCC


def _dither(size: int) -> np.ndarray:
    """Length-seeded MT19937 and 16-sample Box-Muller, like the CPU frontend."""
    rng = np.random.RandomState(size)
    rem = size % 16
    count = size + (16 if rem else 0)
    raw = rng.randint(0, 2**32, count, dtype=np.uint32)
    if rem:
        # The final group is regenerated, overlapping the preceding 16 samples.
        raw = np.concatenate((raw[:size - rem], raw[-16:]))
    u = (raw & 0xFFFFFF).astype(np.float32).reshape(-1, 16) / np.float32(2**24)
    radius = np.sqrt(-2 * np.log(1 - u[:, :8]))
    angle = np.float32(2 * np.pi) * u[:, 8:]
    noise = np.concatenate((radius * np.cos(angle), radius * np.sin(angle)), axis=1).ravel()
    if rem:
        noise = np.concatenate((noise[:size - 16], noise[-16:]))
    return noise


def _vocab(path: Path) -> dict[int, bytes]:
    """Invert the bundle's BPE decoder including SentencePiece byte fallback."""
    tokenizer = json.loads(path.read_text(encoding="utf-8"))
    special = {tok["id"] for tok in tokenizer["added_tokens"] if tok["special"]}
    pieces = {}
    for piece, index in tokenizer["model"]["vocab"].items():
        if index in special:
            pieces[index] = b""
        elif len(piece) == 6 and piece.startswith("<0x") and piece.endswith(">"):
            pieces[index] = bytes([int(piece[3:5], 16)])
        else:
            pieces[index] = piece.replace("▁", " ").encode("utf-8")
    return pieces


class Cohere:
    """Reusable, local inference sessions. Accepts mono 16 kHz float32 PCM."""

    def __init__(self, model_dir: Path, threads=6):
        base = Path(model_dir)
        self.config = cfg = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
        if cfg["architecture"] != "encoder-cached-decoder" or cfg["sample_rate"] != 16_000:
            raise ValueError("不兼容的 Cohere 音频模型")
        self._tokens = _vocab(base / "tokenizer.json")
        self._simplify = OpenCC("t2s")
        table = np.fromfile(base / "frontend.f32", dtype="<f4")
        win, fft = cfg["window_size"], cfg["fft_size"]
        self._window = np.pad(table[:win], (fft - win) // 2)
        self._mel = table[win:].reshape(cfg["feature_bins"], fft // 2 + 1)

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")

        def load(folder):
            return ort.InferenceSession(
                str(base / folder / "model.onnx"), sess_options=options,
                providers=["CPUExecutionProvider"],
            )

        self._encoder = load("encoder")
        self._init = load("cache_init")
        self._decoder = load("decoder")
        self.device = "CPU"
        self._cross_names = ["input." + out.name for out in self._init.get_outputs()]
        self._self_names = [
            "input." + out.name.removeprefix("output.")
            for out in self._decoder.get_outputs() if out.name != "logits"
        ]
        self._empty = {
            item.name: np.empty((1, int(item.shape[1]), 0, int(item.shape[3])), np.float32)
            for item in self._decoder.get_inputs() if item.name in self._self_names
        }

    def _features(self, samples: np.ndarray):
        cfg = self.config
        hop, fft = cfg["hop_size"], cfg["fft_size"]
        wave = samples + cfg["dither"] * _dither(len(samples))
        wave[1:] -= cfg["preemphasis"] * wave[:-1]
        frames = np.lib.stride_tricks.sliding_window_view(np.pad(wave, fft // 2), fft)
        # Only the first floor(N/hop) frames enter sample-variance normalization.
        valid = len(samples) // hop
        spec = np.fft.rfft(frames[::hop][:valid] * self._window, axis=-1)
        power = spec.real**2 + spec.imag**2
        mel = np.log(power @ self._mel.T + 2**-24)
        features = np.zeros((1, valid + 1, cfg["feature_bins"]), dtype=np.float32)
        features[0, :valid] = (mel - mel.mean(axis=0)) / (mel.std(axis=0, ddof=1) + 1e-5)
        mask = np.ones((1, valid + 1), dtype=np.bool_)
        mask[0, -1] = False
        return {"input_features": features, "input.attention_mask": mask}

    def _recognize(self, samples, prompt):
        if samples.size < 2 * self.config["hop_size"] or not np.any(samples):
            return ""
        hidden, mask = self._encoder.run(None, self._features(samples))
        cross = self._init.run(None, {
            "encoder_outputs.last_hidden_state": hidden,
            "encoder_outputs.attention_mask": mask,
        })
        del hidden
        token = np.empty((1, 1), dtype=np.int64)
        feed = {
            "decoder_input_ids": token,
            "encoder_outputs.attention_mask": mask,
            **self._empty,
        }
        feed.update(zip(self._cross_names, cross, strict=True))
        generated = []
        # The decoder accepts exactly one token even when priming the prompt.
        for step in range(self.config["max_length"] - 1):
            token[0, 0] = prompt[step] if step < len(prompt) else generated[-1]
            logits, *updated = self._decoder.run(None, feed)
            feed.update(zip(self._self_names, updated, strict=True))
            if step + 1 < len(prompt):
                continue
            index = int(np.argmax(logits[0, 0]))
            if not np.isfinite(logits[0, 0, index]):
                raise RuntimeError("Cohere 解码异常")
            if index == self.config["eos_token_id"]:
                break
            generated.append(index)
        data = b"".join(self._tokens[i] for i in generated)
        return data.decode("utf-8", errors="replace").strip()

    def _chunks(self, audio):
        limit = self.config["max_chunk_samples"]
        search = self.config["boundary_search_samples"]
        width = self.config["energy_window_samples"]
        while len(audio) > limit:
            start = limit - search
            windows = audio[start:limit].reshape(-1, width)
            quietest = int(np.argmin(np.sum(windows[:-1] ** 2, axis=1)))
            split = start + quietest * width
            yield audio[:split]
            audio = audio[split:]
        yield audio

    def transcribe(self, samples: np.ndarray, language="auto", mode="verbatim") -> str:
        """Use auto/zh/en language and either verbatim or clean transcription."""
        prompt = self.config["prompts"][language][mode]
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not np.isfinite(audio).all():
            raise ValueError("音频中存在无效采样值")
        result = ""
        for chunk in self._chunks(audio):
            text = self._recognize(chunk, prompt)
            if result and text and result[-1].isascii() and text[0].isascii():
                result += " "
            result += text
        return self._simplify.convert(result)
