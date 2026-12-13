"""Public voice fixtures and deterministic synthetic noises. No physical device needed."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

import numpy as np

from benchmark import sample
from engine import Engine, packet
from frontend import FrontEnd, low_noise, conditional, spectral, rms
from stream import Segmenter, Detector
from bench_audio import degrade, segment


class TestFrontEnd(TestCase):
    def test_stream_length_alignment_and_gain(self):
        x = sample("zh")[:8491]
        strong = FrontEnd("strong")
        self.assertIsNotNone(strong.net)
        parts = [strong.feed(x[i:i+319]) for i in range(0,len(x),319)]
        parts.append(strong.feed((), finish=True))
        pair = np.concatenate(parts)
        self.assertEqual(pair.shape, (len(x),2))
        np.testing.assert_array_equal(pair[:,0], x)
        self.assertFalse(strong.degraded)
        self.assertTrue(np.isfinite(pair).all())
        np.testing.assert_allclose(strong.render(pair), FrontEnd("strong").process(x), atol=1e-6)

    def test_clean_signal_retained(self):
        x = sample("zh")
        self.assertFalse(low_noise(x))
        np.testing.assert_array_equal(FrontEnd("auto").process(x), x)
        np.testing.assert_array_equal(FrontEnd("off").process(x), x)
        self.assertIs(conditional(x),x)
        tiny = x / 3200
        fixed = FrontEnd("auto").process(tiny)
        self.assertGreater(rms(fixed), rms(tiny) * 15)
        self.assertLessEqual(float(np.max(np.abs(fixed))), .99)

    def test_noise_types(self):
        x = sample("zh")
        fan = degrade(x,"a.wav","fan")
        hiss = degrade(x,"a.wav","white")
        self.assertTrue(low_noise(fan))
        self.assertFalse(low_noise(hiss))
        self.assertFalse(low_noise(np.zeros(16000,"f")))
        self.assertIs(conditional(hiss),hiss)
        denoised = conditional(fan)
        self.assertEqual(denoised.shape,fan.shape)
        self.assertTrue(np.isfinite(denoised).all())
        self.assertLess(rms(denoised[:5000]),rms(fan[:5000])*.85)
        self.assertGreater(rms(denoised[32000:64000]), .012)

    def test_denoising_keeps_consonants(self):
        x = sample("zh")
        noisy = x + np.random.default_rng(781).normal(0,.065,len(x)).astype("f")
        y = FrontEnd("strong").process(noisy)
        self.assertLess(rms(x-y),.7*rms(x-noisy))
        self.assertEqual(y.shape,x.shape)

    def test_finite_on_bad_input_and_bypass_on_inference_error(self):
        data = np.zeros(5200,"f")
        data[:3] = [np.nan, np.inf, -np.inf]
        for mode in ("off","auto","strong"):
            self.assertTrue(np.isfinite(FrontEnd(mode).process(data)).all())
        f = FrontEnd("strong")
        f.net = Mock()
        f.net.run.side_effect = RuntimeError("failure")
        with self.assertLogs("frontend", level="WARNING"):
            buffered = f.feed(sample("zh")[:5120], finish=True)
        self.assertTrue(f.degraded)
        np.testing.assert_array_equal(buffered[:,0],buffered[:,1])

    def test_silence_and_nonspeech_do_not_trigger(self):
        t = np.arange(48000)/16000
        rng = np.random.default_rng(831)
        vad = Detector()
        for mode in ("auto", "strong"):
            for x in (t*0, rng.normal(0,.02,len(t)), .003*np.sin(2*np.pi*50*t),
                      rng.normal(0,.000045,len(t))):
                parts, _, _ = segment(x.astype("f"),vad,mode)
                self.assertEqual(len(parts),0, mode)
        parts, _, _ = segment(sample("zh") / 2500, vad, "auto")
        self.assertTrue(parts)
        self.assertGreater(rms(parts[0]), .0007)

    def test_no_lost_tail_on_any_buffer_size(self):
        rng = np.random.default_rng(6)
        for n in (0,1,120,255,256,257,512,523,1024):
            x = rng.normal(0,.035,n).astype("f")
            proc = FrontEnd("strong")
            y = np.concatenate([proc.feed(x[:100]),proc.feed(x[100:]),proc.feed((),finish=True)])
            np.testing.assert_array_equal(y[:,0], x)

    def test_wire_compatible_and_dual_input(self):
        with TemporaryDirectory() as folder:
            e = Engine(Path(folder))
            self.addCleanup(e.cpu_worker.shutdown)
            e.fire = SimpleNamespace(transcribe=Mock(return_value="识别"))
            e.final = SimpleNamespace(device="GPU",transcribe=Mock(return_value="识别。"))
            e.preview = SimpleNamespace(device="NPU",transcribe=Mock(return_value="识别。"),
                                       ticks=[("识", 255), ("别", 460)])
            x = degrade(sample("zh"),"a.wav","fan")
            blob = packet(x, "测试", model="dual", adaptive=True)
            self.assertTrue(e.status()["adaptive"])
            reply = e.process("final", blob)
            self.assertEqual(reply["source"], "dual")
            dry = e.fire.transcribe.call_args.args[0]
            wet, prompt = e.final.transcribe.call_args.args
            self.assertEqual(prompt, "测试")
            self.assertEqual(len(dry),len(wet))
            self.assertGreater(rms(dry-wet),.001)
            self.assertEqual(e.process("preview",packet(x, adaptive=True))["ticks"][0],("识",255))
            e.process("final",packet(x,model="dual"))
            self.assertIs(e.final.transcribe.call_args.args[0], e.fire.transcribe.call_args.args[0])
