"""Offline 16 kHz SenseVoiceSmall preview using the sherpa-onnx model."""

from pathlib import Path

import kaldi_native_fbank as knf
import numpy as np
import openvino as ov


RATE = 16_000
WINDOW = 12 * RATE
# 204 stacked frames plus four control tokens make an aligned 208-step tensor.
NPU_SAMPLES = 204 * 960


class Preview:
    """Re-decode one growing audio window at a time, up to twelve seconds.

    Construct once per worker. The caller can explicitly retry with device="CPU"
    after a driver/compilation error and report the active backend to the user.
    """

    def __init__(self, model_dir: Path, cache_dir: Path, device: str = "NPU"):
        model_dir, cache_dir = Path(model_dir), Path(cache_dir)
        self._core = ov.Core()
        model = self._core.read_model(str(model_dir / "model.onnx"))

        def metadata(name):
            return model.get_rt_info(["framework", name]).value

        # This export stores its own CMVN coefficients and control token IDs.
        self._offset = np.fromstring(metadata("neg_mean"), sep=",", dtype=np.float32)
        self._scale = np.fromstring(metadata("inv_stddev"), sep=",", dtype=np.float32)
        width = int(metadata("lfr_window_size"))
        self._stride = int(metadata("lfr_window_shift"))
        self._context = np.arange(width) - (width - 1) // 2
        self._frames = (NPU_SAMPLES // 160 + self._stride - 1) // self._stride
        self._dim = width * 80
        self._tokens = {}
        with (model_dir / "tokens.txt").open(encoding="utf-8") as f:
            for line in f:
                symbol, index = line.rstrip("\r\n").rsplit(" ", 1)
                if not symbol.startswith("<|") and int(index) > 2:
                    self._tokens[int(index)] = symbol.replace("▁", " ")

        options = knf.FbankOptions()
        options.frame_opts.dither = 0
        options.frame_opts.window_type = "hamming"
        options.frame_opts.snip_edges = True
        options.mel_opts.num_bins = 80
        options.mel_opts.high_freq = 0
        self._options = options

        for name, key in (("language", "lang_auto"), ("text_norm", "with_itn")):
            arg = model.input(name).get_node()
            value = ov.opset13.constant(np.array([int(metadata(key))], dtype=np.int32))
            arg.output(0).replace(value.output(0))
            model.remove_parameter(arg)

        config = {"PERFORMANCE_HINT": "LATENCY"}
        self._static = device == "NPU"
        if self._static:
            # Folding the mask into the graph avoids dynamic Range and Select
            # operations that produced non-finite logits on Meteor Lake. Pad
            # the *waveform* with silence before feature extraction instead.
            arg = model.input("x_length").get_node()
            value = ov.opset13.constant(np.array([self._frames], dtype=np.int32))
            arg.output(0).replace(value.output(0))
            model.remove_parameter(arg)
            model.reshape({"x": [1, self._frames, self._dim]})
            model.validate_nodes_and_infer_types()
            cache_dir.mkdir(parents=True, exist_ok=True)
            config["CACHE_DIR"] = str(cache_dir)
        else:
            model.reshape({"x": [1, -1, self._dim], "x_length": [1]})
            if device == "CPU":
                config["INFERENCE_NUM_THREADS"] = 6
        self._model = self._core.compile_model(model, device, config)
        self.device = self._model.get_property("EXECUTION_DEVICES")[0].split(".")[0]
        self._request = self._model.create_infer_request()

    def _features(self, samples):
        fbank = knf.OnlineFbank(self._options)
        fbank.accept_waveform(RATE, (samples * 32768).tolist())
        fbank.input_finished()
        count = fbank.num_frames_ready
        mel = np.asarray([fbank.get_frame(i) for i in range(count)])
        # Stack seven adjacent frames every 60 ms, repeating the two edges.
        indices = np.arange(0, count, self._stride)[:, None] + self._context
        stacked = mel[indices.clip(0, count - 1)].reshape(-1, self._dim)
        return (stacked + self._offset) * self._scale

    def _run(self, samples):
        features = self._features(samples)
        inputs = {"x": features[None]}
        if not self._static:
            inputs["x_length"] = np.array([len(features)], dtype=np.int32)
        result = self._request.infer(inputs, share_inputs=True, share_outputs=True)
        return result[0][0]

    def transcribe(self, audio: np.ndarray) -> str:
        self.ticks = []
        self.evidence = []
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)[:WINDOW]
        if samples.size < 400 or not np.any(samples):
            return ""
        # Reserve 240 ms of left context for windows starting with speech.
        # The NPU then sees a constant number of complete filterbank frames.
        tail = WINDOW - samples.size if self._static else 0
        lead = NPU_SAMPLES - WINDOW
        samples = np.pad(samples, (lead, tail))
        logits = self._run(samples)
        if self._static and not np.isfinite(logits[:, 0]).all():
            # Rare FP16 overflow can be input dependent. Retry with one LSB
            # of deterministic PCM16 dither; never emit a corrupt transcript.
            noise = np.random.default_rng(0).standard_normal(samples.size, dtype=np.float32)
            logits = self._run(samples + noise / 32768)
        if self._static and not np.isfinite(logits[:, 0]).all():
            # Change the 60 ms feature alignment, moving 30 ms of leading
            # padding to the tail. Every speech sample stays in the window.
            logits = self._run(np.pad(samples[480:], (0,480)))
            lead -= 480
            if not np.isfinite(logits[:, 0]).all():
                # An isolated numerical failure is local to this partial. Let
                # the next growing window replace it without reloading models.
                return ""
        if not np.isfinite(logits[:, 0]).all():
            raise RuntimeError("SenseVoice returned non-finite logits")
        # Skip language, emotion, event and ITN. Collapse CTC repeats BEFORE
        # removing the blank symbol, or doubled characters disappear.
        ids = np.argmax(logits[4:], axis=-1)
        indices = np.flatnonzero(np.r_[True, ids[1:] != ids[:-1]])
        # A collapsed CTC token supplies a position anchor, not a forced word boundary.
        from firered import candidates
        for i in indices:
            symbol = self._tokens.get(ids[i], "")
            if symbol:
                ms = max(0, int(i) * self._stride * 10 + 12 - lead // 16)
                self.ticks.append((symbol, ms))
                self.evidence.append(candidates(logits[4 + i], self._tokens, ids[i]))
        text = "".join(token for token, _ in self.ticks).strip()
        return text if any(c.isalnum() for c in text) else ""
