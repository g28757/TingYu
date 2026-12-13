"""Multi-take speaker enrollment and recheck. All audio is bundled public test data."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import win32crypt

import benchmark
import isolation
import stream
import voiceprint as vp


class Enrollment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audio = benchmark.sample("zh")
        cls.other = benchmark.sample("en")
        cls.voice = vp.enroll(cls.audio)
        cls.quiet = vp.enroll(cls.audio*.012)
        cls.combined = vp.combine([cls.voice, cls.quiet])

    def test_legacy_profile_lazy_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"speaker.bin"
            legacy = self.voice.encode()[-vp._SIZE:]
            protected = win32crypt.CryptProtectData(legacy, vp._DESCRIPTION, None,None,None,vp._FLAGS)
            path.write_bytes(protected)
            store = vp.VoiceStore(path)
            loaded = store.load()
            self.assertEqual(len(loaded.takes),1)
            self.assertEqual(loaded.seconds, 0.)
            np.testing.assert_array_equal(loaded.speaker,self.voice.speaker)
            self.assertEqual(path.read_bytes(),protected)
            updated = vp.combine([loaded,self.quiet])
            store.save(updated)
            after = vp.VoiceStore(path).load()
            self.assertEqual(len(after.takes),2)
            self.assertAlmostEqual(after.seconds,self.quiet.seconds,places=4)
            for part in updated.takes:
                self.assertNotIn(part.center.tobytes(),path.read_bytes())
            self.assertEqual(list(Path(tmp).iterdir()),[path])
            self.assertLess(path.stat().st_size, vp._SIZE+65536)

    def test_append_and_limit(self):
        mixed = vp.combine([self.combined,self.voice,self.quiet,self.voice,self.quiet])
        self.assertEqual(len(mixed.takes), vp.MAX_TAKES)
        self.assertAlmostEqual(float(mixed.speaker @ mixed.speaker), 1., places=5)
        data = mixed.encode()
        self.assertEqual(vp.Reference.decode(data).encode(), data)
        with self.assertRaises(ValueError):
            vp.combine([mixed,self.voice])
        with self.assertRaises(ValueError):
            vp.combine([])
        with self.assertRaises(ValueError):
            vp.Reference.decode(data[:-1])
        with self.assertRaises(ValueError):
            vp.Reference.decode(data[:4]+bytes([30])+data[5:])

    def test_other_person_cannot_be_appended(self):
        other = vp.enroll(self.other)
        with self.assertRaisesRegex(ValueError,"差别"):
            vp.combine([self.combined,other])
        self.assertEqual(len(self.combined.takes),2)

    def test_mixed_reading_rejected(self):
        with self.assertRaises(ValueError):
            vp.enroll(np.r_[np.tile(self.audio,2),np.tile(self.other,2)])

    def test_long_material_and_bounded_duration(self):
        long = vp.enroll(np.tile(self.audio,10))
        self.assertGreater(long.seconds, 20)
        self.assertLessEqual(long.seconds,vp.MAX_SECONDS)
        self.assertGreater(len(long.takes[0].vectors),4)
        self.assertLessEqual(len(long.takes[0].vectors),vp.MAX_PARTS+1)
        self.assertGreater(float(self.voice.speaker @ long.speaker),.63)

    def test_local_rehearsal(self):
        self.assertIn("试说太短",vp.verify(self.combined,self.audio[:1000]))
        self.assertIn("没有收到",vp.verify(self.combined,np.zeros(15000,"f")))
        self.assertIn("声音过载",vp.verify(self.combined,np.ones(35000,"f")))
        self.assertIn("试说通过",vp.verify(self.combined,self.audio))
        self.assertFalse(vp.verify(self.combined,self.other).startswith(("试说通过","复核通过")))

    def test_bank_score_has_bounded_influence(self):
        x = np.array([1,0,0,0],dtype="f")
        y = np.array([0,1,0,0],dtype="f")
        item = SimpleNamespace(center=y,vectors=np.vstack([y,y,y]))
        gate = isolation.SpeakerCheck(x,[item])
        with patch("isolation.embedding",return_value=y):
            self.assertLessEqual(gate._match(self.other),.065)
            self.assertFalse(gate.screen(self.other).size)

    def test_one_narrowband_match_cannot_unlock_a_long_phrase(self):
        # A channel-specific match on one captured example previously admitted
        # an unmatched word through the two overlapping final windows.
        samples = [SimpleNamespace(center=np.array([v],"f"), vectors=np.array([[v]],"f"))
                   for v in (.38,.431,.595)]
        gate = isolation.SpeakerCheck(np.array([.519],"f"), samples)
        x = np.full(44544,.03,"f")
        with patch("isolation.embedding",return_value=np.array([1.],"f")):
            self.assertLess(gate._match(x),.46)
            self.assertLess(gate._match(x[:14400]),.51)
            self.assertFalse(gate.screen(x, draft=True).size)
            self.assertFalse(gate.screen(x, reference_audio=x).size)
            self.assertFalse(gate.verify_again(x,x*.65).size)

    def test_short_voice_padding_is_internal_and_needs_support(self):
        x = np.full(9600,.02,"f")
        def example(v):
            return SimpleNamespace(center=np.array([v],"f"), vectors=np.array([[v]],"f"))
        good = isolation.SpeakerCheck(np.array([.48],"f"), [example(.44),example(.49)])
        poor = isolation.SpeakerCheck(np.array([.48],"f"), [example(.34),example(.53)])
        def score(block):
            if len(block) == len(x)+6400:
                self.assertFalse(block[:3200].any() or block[-3200:].any())
                return np.array([1.],"f")
            return np.array([.7],"f")
        with patch("isolation.embedding",side_effect=score):
            clean=x*.6
            self.assertIs(good.screen(clean,reference_audio=x),clean)
            self.assertFalse(poor.screen(clean,reference_audio=x).size)
            self.assertFalse(good.screen(clean, draft=True).size)

    def test_explicit_signal_only_and_routing(self):
        selector = isolation.Selector("mine",SimpleNamespace(load=lambda:self.voice))
        x = np.linspace(.01,.08,len(selector.match_audio)+1799,dtype="f")
        selector.net = SimpleNamespace(feed=lambda samples,finish:np.asarray(samples).copy())
        selector.feed(x,True)
        with patch.object(selector.check,"screen",return_value=isolation.EMPTY) as gate:
            selector.screen(x[-2900:],start=len(x)-2900)
            actual = gate.call_args.kwargs["reference_audio"]
            np.testing.assert_allclose(actual,x[-2900:])
            selector.screen(x[:6000],start=0)
            self.assertIsNone(gate.call_args.kwargs["reference_audio"])
        self.assertFalse(selector.recover(None))

    def test_recheck_never_returns_original(self):
        signal = self.audio[:12000]
        separated = signal * .65
        gate = isolation.SpeakerCheck(self.voice.speaker)
        with patch.object(gate,"_score",side_effect=[.87,.24]):
            self.assertFalse(gate.verify_again(signal,separated).size)
        with patch.object(gate,"_score",return_value=.83):
            self.assertIs(gate.verify_again(signal,separated), separated)

    def test_fallback_only_after_a_miss(self):
        class Detector:
            def reset(self): pass
            def probability(self,frame): return 1.
        plan = SimpleNamespace(cfg={"voice":"mine","audio":"off"},accent=False)
        signal = self.audio[:8192]
        for accepted in (True,False):
            job = stream.Session(Detector(),None,"",lambda *_:None,None,lambda *_:None,
                                 lambda *_:None,plan=plan)
            job.feed(signal)
            job.stop()
            with patch("isolation.Selector") as factory:
                obj = factory.return_value
                obj.received = len(signal)
                obj.feed.side_effect=lambda chunk,finish=False:np.asarray(chunk,dtype="f")
                obj.backlog.return_value=False
                obj.screen.return_value=signal if accepted else isolation.EMPTY
                obj.recover.return_value=[(0,signal*.8)]
                job._collect()
                self.assertEqual(obj.recover.call_count,int(not accepted))
                self.assertFalse(job.failed)
                _, final = job.finals.get_nowait()
                np.testing.assert_array_equal(final,signal if accepted else signal*.8)
                self.assertIsNone(job.finals.get_nowait())
                self.assertIn("已通过",job.match_hint)

    def test_long_hold_and_successful_prefix_are_not_published_twice(self):
        from recordings import Take, _pcm
        class Silent:
            def reset(self): pass
            def probability(self,frame): return 0.
        plan = SimpleNamespace(cfg={"voice":"mine","audio":"off"},accent=False)
        job = stream.Session(Silent(),None,"",lambda *_:None,None,lambda *_:None,
                             lambda *_:None,plan=plan)
        job.take = Take()
        x = np.full(23*16000+117,.03,"f")
        for i in range(0,len(x),320):
            job.feed(x[i:i+320])
        job.stop()
        ranges = []
        def recover(detector, start, end):
            ranges.append((start,end))
            return [(start,x[start:end]*.5)]
        with patch("isolation.Selector") as factory:
            instance = factory.return_value
            instance.received = len(x)
            instance.feed.side_effect=lambda chunk,finish=False:np.asarray(chunk,dtype="f")
            instance.backlog.return_value=False
            instance.recover.side_effect=recover
            job._collect()
        self.assertFalse(job.failed or job.take.failed)
        self.assertEqual(len(ranges),3)
        self.assertEqual([r[0] for r in ranges],[0,ranges[0][1],ranges[1][1]])
        self.assertEqual(ranges[-1][1],len(x))
        self.assertEqual(job.take.clean,_pcm(x*.5))
        self.assertEqual(job.take.raw,_pcm(x))
        self.assertEqual(job.current,3)
        self.assertEqual(job.reviewed,len(x))
        job._recheck(len(x))
        self.assertEqual(job.current,3)

    def test_new_tail_recheck_only_covers_uncommitted_audio(self):
        job=stream.Session(None,None,"",None,None,None,None)
        x = np.full(32000,.05,"f")
        job._publish(x,0)
        def recover(detector, start, end):
            self.assertEqual((start,end),(32000,64000))
            return [(start,x*.4)]
        job.selector=SimpleNamespace(recover=recover)
        job._recheck(64000)
        job._recheck(64000)
        self.assertEqual(job.current,2)
        self.assertEqual(job.reviewed,64000)
        self.assertEqual(job.finals.qsize(),2)


if __name__=="__main__":
    unittest.main()
