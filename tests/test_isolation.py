"""Local model and streaming tests. No Windows audio device or application profile."""
import threading
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

import benchmark
import isolation
import stream
from learning import Learning
from personal import Plan
from voiceprint import VoiceStore, Reference, enroll


class Identity(isolation._Filter):
    def _predict(self, block):
        return np.lib.stride_tricks.sliding_window_view(block, 512)[::128] * (isolation.WINDOW**2 / 1.5)


def simulate(filter_, x, step=320):
    chunks = [filter_.feed(x[i:i+step]) for i in range(0, len(x), step)]
    return np.concatenate([*chunks, filter_.flush()])


class TestIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.zh = benchmark.sample("zh")
        cls.en = benchmark.sample("en")
        cls.reference = enroll(cls.zh)

    def test_device_policy_and_user_choice(self):
        self.assertEqual(isolation.resolve("auto", "耳机 (DJI Mic Mini 2-EE4144 Hands-Free)"), "near")
        self.assertEqual(isolation.resolve("auto", "Internal Microphone"), "off")
        self.assertEqual(isolation.resolve("auto", None), "off")
        self.assertEqual(isolation.resolve("off", "DJI Mic"), "off")
        self.assertEqual(isolation.resolve("mine", "Internal"), "mine")
        settings = Learning.read({}).cfg
        self.assertEqual(settings["voice"], "auto")
        self.assertFalse(settings["prosody"])
        self.assertEqual(Learning().configure({"voice":"invalid"}).cfg["voice"], "auto")

    def test_time_alignment_and_tail(self):
        for n in (0, 1, 33, 127, 511, 880, 1583, 11827):
            x = np.random.default_rng(n).normal(0, .01, n).astype("f")
            f = Identity()
            y = simulate(f, x, 157)
            self.assertEqual(len(x), len(y))
            np.testing.assert_allclose(y[128:], x[128:], atol=1e-6)
            self.assertEqual(f.flush().size, 0)

    def test_near_and_personal_output_chunk_boundaries(self):
        x = self.zh[8000:22133]
        for init in (isolation.Near, lambda: isolation.Personal(self.reference.features)):
            f = init()
            full = f.feed(x, finish=True)
            streamed = simulate(init(), x, 137)
            self.assertEqual(len(full), len(x))
            self.assertTrue(np.isfinite(streamed).all())
            self.assertGreater(np.std(streamed), .001)
            np.testing.assert_allclose(streamed, full, rtol=.0001, atol=.00002)
            self.assertEqual(f.feed(x).size, 0)
            with self.assertRaises(ValueError):
                init().feed([np.nan])

    def test_foreground_first_consonant_and_silence_reset(self):
        # The public Mandarin fixture starts its first word after 680 ms.
        x = self.zh[10880:23040]
        first = isolation.Near(primed=True)
        initial = first.state.copy()
        y = simulate(first, x)
        self.assertEqual(len(y), len(x))
        self.assertGreater(np.std(y[:640]), np.std(x[:640]) * .3)
        following = isolation.Near(primed=True)
        np.testing.assert_array_equal(following.state, initial)
        quiet = simulate(following, np.zeros(11003, "f"), 131)
        self.assertEqual(len(quiet), 11003)
        self.assertFalse(quiet.any())
        self.assertFalse(isolation.Near().flush().size)

    def test_first_sound_repaired_only_in_matching_approved_turn(self):
        x = self.zh[10880:31520]
        s = isolation.Selector("near")
        parts = [s.feed(x[j:j+320]) for j in range(0,len(x),320)]
        filtered = np.concatenate([*parts, s.feed((), True)])
        original = filtered.copy()
        self.assertIsNotNone(s.onset.repair)
        self.assertIsNone(s.onset.raw)
        self.assertIs(s.onset.restore(filtered[512:]).base, filtered)
        a = s.screen(filtered, draft=True)
        self.assertGreater(np.std(a[:640]), np.std(x[:640]) * .3)
        b = s.screen(filtered)
        self.assertIsNone(s.onset)
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(b[2560:], filtered[2560:])
        np.testing.assert_array_equal(filtered, original)
        self.assertIs(s.screen(filtered), filtered)
        for draft in (True, False):
            other = isolation.Selector("near")
            y = other.feed(x, True)
            with patch.object(other.check, "screen", return_value=isolation.EMPTY):
                self.assertEqual(other.screen(y, draft).size, 0)

    def test_first_sound_does_not_recover_sustained_distant_speech(self):
        block = np.full(4096, .06, "f")
        check = isolation._FirstSound()
        with patch("isolation.Near", side_effect=AssertionError("unexpected second pass")) as net:
            check.observe(block, block * .1)
            net.assert_not_called()
        self.assertIsNone(check.repair)
        self.assertIsNone(check.raw)

    def test_short_wait_before_first_syllable_preserves_start_and_timeline(self):
        # The array starts earlier than Bluetooth. Simulate 130 ms of low room
        # noise before the first syllable, then the change to a louder signal.
        x = self.zh[8800:31520].copy()
        x[:8960] = .65*x[:8960] + np.random.default_rng(731).normal(0,.0005,8960).astype("f")
        for block in (160, 320, 8192):
            selector = isolation.Selector("near")
            chunks = [selector.feed(x[i:i+block]) for i in range(0, len(x), block)]
            y = np.concatenate([*chunks, selector.feed((), finish=True)])
            gate = selector.onset
            self.assertIsNone(gate.raw)
            self.assertGreater(gate.offset, 0)
            self.assertIsNotNone(gate.repair)
            self.assertIs(gate.restore(y[512:]).base, y)
            with patch.object(selector.check,"screen",return_value=isolation.EMPTY):
                self.assertFalse(selector.screen(y, draft=True).size)
            output = selector.screen(y)
            self.assertEqual(len(output),len(x))
            head = slice(gate.offset, gate.offset+1280)
            self.assertGreater(np.std(output[head]),np.std(y[head])*1.5)
            np.testing.assert_array_equal(output[:gate.offset],y[:gate.offset])
            np.testing.assert_array_equal(output[gate.offset+2560:],y[gate.offset+2560:])

    def test_delayed_background_needs_foreground_evidence(self):
        faint = np.r_[np.zeros(2048,"f"),np.full(6200,.04,"f")]
        muted_attack = faint.copy()
        muted_attack[:3600] = 0
        for label, clean in (("distant", faint*.06), ("muted", muted_attack), ("intact", faint)):
            with self.subTest(label):
                first = isolation._FirstSound()
                with patch("isolation.Near",side_effect=AssertionError("should not run a second pass")) as retry:
                    first.observe(faint,clean)
                    retry.assert_not_called()
                self.assertIsNone(first.repair)
                self.assertIsNone(first.raw)

    def test_batch_changes_preserve_timing_and_running_state(self):
        selector = isolation.Selector("mine", SimpleNamespace(load=lambda:self.reference))
        x = self.zh[8000:23809]
        parts = []
        for pos in range(0, len(x), 320):
            depth, batch = ((0, 8), (8, 16), (5, 16), (2, 8), (13, 16))[pos // 3200]
            selector.backlog(depth)
            self.assertEqual(selector.net.batch, batch)
            parts.append(selector.feed(x[pos:pos + 320]))
        y = np.concatenate([*parts, selector.feed((), finish=True)])
        self.assertEqual(len(y), len(x))
        self.assertFalse(selector.pending.size or selector.partial.size)
        self.assertTrue(np.isfinite(y).all())
        self.assertGreater(np.std(y), .001)
        stable = isolation.Selector("mine", SimpleNamespace(load=lambda:self.reference))
        reference = stable.feed(x, finish=True)
        # Dynamic quantization can vary with the batch. Check alignment by correlation.
        self.assertGreater(np.corrcoef(y, reference)[0, 1], .96)
        near = isolation.Selector("near")
        near.backlog(90)
        self.assertEqual(near.net.batch, 4)

    def test_backlog_skips_only_stale_partials(self):
        s = stream.Session(None, None, "", None, None, None, None)
        checks = []
        def screen(audio, draft=False):
            checks.append(draft)
            return audio
        s.selector = SimpleNamespace(screen=screen)
        for _ in range(16):
            s.feed(np.zeros(320, "f"))
        s._queue_preview(self.zh)
        self.assertFalse(checks)
        self.assertTrue(s.drafts.empty())
        s._queue_final(self.zh)
        self.assertIs(s.finals.get_nowait()[1], self.zh)
        s._queue_preview(self.zh, align=True)
        self.assertTrue(s.drafts.get_nowait()[2])
        s.raw.get_nowait()
        s._queue_preview(self.zh)
        self.assertFalse(s.drafts.get_nowait()[2])
        self.assertEqual(checks, [False, True])
        s._queue_preview(None)
        self.assertIsNone(s.drafts.get_nowait())

    def test_interactive_capture_preserves_existing_preferences(self):
        system, high, eco = (1, 0, 0), (1, 1, 0), (1, 1, 1)
        for before in (None, high, eco, (1, 4, 4)):
            with patch.object(isolation, "_speed_hint", return_value=before) as api:
                isolation.interactive_capture()()
                api.assert_called_once_with()
        for after in (high, eco):
            with patch.object(isolation, "_speed_hint", side_effect=[system, high, after, system]) as api:
                done = isolation.interactive_capture()
                self.assertEqual(api.call_args.args, (high,))
                done()
                changes = [c.args[0] for c in api.call_args_list if c.args]
                self.assertEqual(changes, [high, system] if after == high else [high])

    def test_interactive_capture_released_on_error(self):
        settings = Learning().configure({"voice":"mine", "accent":False})
        s = stream.Session(stream.Detector(), None, "", None, None, None, lambda _:None,
                           plan=Plan({}, settings))
        for _ in range(12):
            s.feed(self.zh[:320])
        s.stop()
        with patch.object(isolation, "Selector") as cls, patch.object(isolation, "interactive_capture") as qos:
            cls.return_value.feed.side_effect = ArithmeticError("model failed")
            s._collect()
            self.assertTrue(s.failed)
            qos.assert_called_once_with()
            qos.return_value.assert_called_once_with()
            self.assertIsNone(s.selector)
            self.assertIsNone(s.finals.get_nowait())

    def test_unlock_requires_clear_speech(self):
        for bad in (np.zeros(80000, "f"), np.ones(96000, "f"),
                    np.random.default_rng(1).normal(0,.03,96000).astype("f"),
                    self.zh[:30000], np.full(96000, np.nan, "f")):
            with self.assertRaises(ValueError):
                enroll(bad)

    def test_personal_gate(self):
        vector = self.reference.speaker
        matcher = isolation.SpeakerCheck(vector)
        self.assertTrue(matcher.screen(self.zh).size)
        self.assertFalse(matcher.screen(self.en).size)
        self.assertFalse(matcher.screen(self.en[:22000], draft=True).size)
        self.assertFalse(matcher.screen(self.zh[:4000]).size)
        self.assertFalse(matcher.screen(np.zeros(32000, "f")).size)
        self.assertGreater(float(vector @ isolation.embedding(self.zh)), .65)
        self.assertLess(float(vector @ isolation.embedding(self.en)), .46)

    def test_one_matching_window_cannot_approve_a_different_speaker(self):
        checker = isolation.SpeakerCheck(np.array([1.], "f"))
        x = np.full(82432, .02, "f")
        scores = [.25, .28, .36, .34, .30, .22, .21, .37, .52]
        with patch("isolation.embedding", return_value=np.array([.437], "f")):
            for draft in (False, True):
                with patch.object(checker, "_score", side_effect=scores):
                    self.assertFalse(checker.screen(x, draft).size)
            # Two adjacent matched intervals should leave the earlier mismatch silent.
            with patch.object(checker, "_score", side_effect=scores[:-2]+[.61, .58]):
                part = checker.screen(x)
                self.assertFalse(part[:40000].any())
                self.assertTrue(part[-5000:].any())

    def test_near_rejects_blips_and_keeps_soft_voice(self):
        screen = isolation.NearCheck()
        sparse = np.zeros(32000, "f")
        sparse[12000:13900] = .02
        self.assertFalse(screen.screen(sparse).size)
        x = self.zh * (.004 / self.zh.std())
        self.assertTrue(screen.screen(x).size)
        self.assertIsNotNone(screen.anchor)
        self.assertIsNone(isolation.NearCheck().anchor)

    def test_weak_input_recovered_before_screening(self):
        x = self.zh * (.000073 / self.zh.std())
        selector = isolation.Selector("near")
        data = [selector.feed(x[pos:pos+317]) for pos in range(0,len(x),317)]
        y = np.concatenate([*data, selector.feed((), finish=True)])
        self.assertEqual(len(y), len(x))
        self.assertGreater(len(selector.screen(y)), 0)
        self.assertLess(np.max(np.abs(y)), 1.)
        self.assertFalse(selector.pending.size or selector.partial.size)

    def test_near_gain_only_after_model_and_no_reinjection(self):
        class SuppressAll:
            def feed(self, audio, finish):
                np.testing.assert_array_equal(audio, raw)
                return np.zeros_like(audio)
        raw = np.full(16000, .0002, "f")
        selector = isolation.Selector("near")
        selector.net = SuppressAll()
        clean = selector.feed(raw, True)
        self.assertFalse(np.any(clean))
        self.assertFalse(selector.screen(clean, draft=True).size)
        self.assertFalse(selector.screen(clean).size)

    def test_sparse_background_residue_cannot_pass_on_level_alone(self):
        checker = isolation.NearCheck()
        bursts = np.zeros(32000, "f")
        bursts.reshape(-1, 4000)[:, :1200] = .012
        checker.energy.extend([(256 * .025**2, 256 * .007**2)] * 125)
        self.assertFalse(checker.screen(bursts).size)
        self.assertFalse(checker.screen(bursts, draft=True).size)

    def test_encrypted_storage_reload_replace_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "speaker.bin"
            store = VoiceStore(path)
            self.assertFalse(store.exists)
            with self.assertRaises(ValueError):
                store.load()
            store.save(self.reference)
            crypt = path.read_bytes()
            self.assertNotIn(self.reference.speaker.tobytes(), crypt)
            other = VoiceStore(path)
            np.testing.assert_array_equal(other.load().speaker, self.reference.speaker)
            self.assertEqual(other.load().encode(), self.reference.encode())
            other.save(self.reference)
            self.assertNotEqual(path.read_bytes(), crypt)
            path.write_bytes(crypt[:-1] + bytes([crypt[-1] ^ 2]))
            with self.assertRaises(Exception):
                VoiceStore(path).load()
            with self.assertRaises(ValueError):
                Reference.decode(b"bad")
            other.delete()
            self.assertFalse(other.exists)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def _session(self, cfg, store, audio, device=""):
        calls, errors, segments, done = [], [], [], threading.Event()
        plan = Plan({}, Learning().configure({"audio":"strong","context":False,"accent":False,**cfg}))
        def request(kind, data):
            calls.append((kind, data))
            return {"text":"实验语音。"}
        result = []
        def complete(text, failed):
            result.append((text,failed))
            done.set()
        session = stream.Session(stream.Detector(), request, "", lambda *_:None, complete, lambda _:None,
                                 errors.append, plan=plan, segment=segments.append, voice_store=store)
        session.device_name = device
        session.start()
        for pos in range(0,len(audio),320):
            session.feed(audio[pos:pos+320])
        session.stop()
        self.assertTrue(done.wait(30))
        for t in session.threads:
            t.join(5)
        self.assertIsNone(session.selector)
        return session, calls, errors, segments, result

    def test_missing_or_broken_selector_fails_closed(self):
        store = SimpleNamespace(load=lambda: None)
        for mode in ("near","mine"):
            with patch("isolation.network", side_effect=OSError("missing")):
                session, calls, errors, segments, result = self._session({"voice":mode}, store, self.zh)
            self.assertFalse(calls or segments)
            self.assertTrue(errors)
            self.assertEqual(result,[("",True)])
            self.assertIsNone(session.frontend)

    def test_preview_and_final_do_not_receive_bystander(self):
        store = SimpleNamespace(load=lambda:self.reference)
        with patch("frontend.FrontEnd", side_effect=AssertionError("double processing")):
            session, calls, errors, segments, result = self._session({"voice":"mine"}, store, self.en[:49000])
        self.assertEqual(errors, [])
        self.assertEqual(result, [("",False)])
        self.assertFalse(segments or calls)
        self.assertFalse(session.adaptive)

    def test_active_dji_routes_before_asr(self):
        session, calls, errors, segments, result = self._session(
            {"voice":"auto"}, None, self.zh[:51067], "DJI Mic Mini 2")
        self.assertEqual(session.voice_mode, "near")
        self.assertIsNone(session.frontend)
        self.assertFalse(session.adaptive)
        self.assertTrue(any(k == "final" for k,_ in calls))
        self.assertTrue(segments and result[0][0])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
