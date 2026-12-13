import unittest
from unittest.mock import patch
import numpy as np
from learning import Learning
import prosody


def voiced(semitones):
    t = np.arange(32000) / 16000
    rise = np.clip((t - 1.1) / .86, 0, 1)
    freq = 147 * 2**((semitones * rise + .38 * np.cos(6 * np.pi * t)) / 12)
    phase = np.cumsum(freq * 2 * np.pi / 16000)
    return ((np.sin(phase) + .24 * np.sin(phase * 2)) * .06).astype("f")


class TestProsody(unittest.TestCase):
    def test_opt_in(self):
        self.assertFalse(Learning().cfg["prosody"])
        self.assertTrue(Learning.read(Learning().configure({"prosody":True}).dump()).cfg["prosody"])

    def test_paired_terminal_change(self):
        text = "你打算关机。"
        with patch("language.question_margin", return_value=-2.0):
            self.assertEqual(prosody.refine(text, voiced(0)), text)
            self.assertEqual(prosody.refine(text, voiced(-5)), text)
            self.assertEqual(prosody.refine(text, voiced(6)), "你打算关机？")
            self.assertEqual(prosody.refine("我回来了。你打算关机。", voiced(6)), "我回来了。你打算关机？")
        with patch("language.question_margin", return_value=-15.0):
            self.assertEqual(prosody.refine(text, voiced(6)), text)
        with patch("language.question_margin", return_value=None):
            self.assertEqual(prosody.refine(text, voiced(6)), text)

    def test_silence_noise_dropouts(self):
        text = "请问你还有空吗。"
        for x in (None, np.empty(0), np.zeros(64000), np.full(24000,np.nan),
                  np.random.default_rng(91).normal(0, .01, 54000), voiced(6)[:5000]):
            self.assertEqual(prosody.refine(text,x), text)

    def test_guard_text_and_punctuation(self):
        with patch("language.question_margin", side_effect=AssertionError("not a question candidate")):
            for text in ("", "你打算关机？", "你打算关机！", "你打算关机", "你打算关机……", "你打算关机。",
                         "https://example.net/path。", "Version 3.2.1.", "运行 npm start。",
                         "请你现在关机。", "你说“现在关机”。", "我们要马上关机。", "你说 12:30 关机。"):
                # The one valid example opts out of the separate language model.
                if text == "你打算关机。":
                    self.assertEqual(prosody.refine(text, voiced(6), context=False), "你打算关机？")
                else:
                    self.assertEqual(prosody.refine(text, voiced(6)), text)
        self.assertEqual(prosody.refine("你可以听见我吗。", voiced(-5), context=False), "你可以听见我吗？")

    def test_end_silence_and_pitch_stability(self):
        a = voiced(6)
        b = np.pad(a * .05, (3200,11000))
        self.assertGreater(prosody.cues(a)[0], 4.)
        self.assertGreater(prosody.cues(b)[0], 4.)
        self.assertEqual(prosody.refine("你明天开机。", b, context=False), "你明天开机？")


if __name__ == "__main__":
    unittest.main()
