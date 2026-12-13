"""Silero VAD v6.3 specialized for 16 kHz, batch 1, Intel NPU."""
from pathlib import Path

import numpy as np
import openvino as ov


class Detector:
    """Use one inference request per serial audio stream. No implicit CPU fallback."""

    def __init__(self, cache_dir: Path):
        core = ov.Core()
        path = Path(__file__).with_name("models") / "silero_vad_16k_op15.onnx"
        model = core.read_model(str(path))
        sr = model.input("sr").get_node()
        sr.output(0).replace(ov.opset13.constant(np.array(16000, dtype=np.int64)).output(0))
        model.remove_parameter(sr)
        model.reshape({"input": [1, 576], "state": [2, 1, 128]})
        # Squared FFT components of quiet speech underflow in FP16. Normalize the
        # window before inference and undo the gain immediately after |STFT|.
        magnitude = next(op for op in model.get_ordered_ops()
                         if op.get_friendly_name() == "/model/stft/Sqrt")
        scale = ov.opset13.parameter([1], dtype=np.float32, name="scale")
        scale.output(0).get_tensor().set_names({"scale"})
        consumers = list(magnitude.output(0).get_target_inputs())
        corrected = ov.opset13.multiply(magnitude, scale)
        for consumer in consumers:
            consumer.replace_source_output(corrected.output(0))
        model.add_parameters([scale])
        model.validate_nodes_and_infer_types()
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.net = core.compile_model(
            model, "NPU", {"PERFORMANCE_HINT": "LATENCY", "CACHE_DIR": str(cache_dir)}
        )
        self.device = self.net.get_property("EXECUTION_DEVICES")[0]
        self._request = self.net.create_infer_request()
        self._input = self._request.get_tensor("input").data[0]
        self._scale = self._request.get_tensor("scale").data
        self.state = self._request.get_tensor("state").data
        self._probability = self._request.get_tensor("output").data
        self._next_state = self._request.get_tensor("stateN").data
        self.reset()

    def reset(self):
        self._input.fill(0)
        self.state.fill(0)

    def probability(self, frame):
        self._input[64:] = frame
        self._scale[0] = max(np.abs(self._input).max(), 1.0 / 8192)
        self._input /= self._scale[0]
        self._request.infer(share_outputs=True)
        self.state[:] = self._next_state
        self._input[:64] = frame[-64:]
        return float(self._probability[0, 0])
