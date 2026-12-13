"""Disposable captures only. Real current-user DPAPI, no physical audio devices."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pywintypes

from engine import packet
from memory import Memory
from recordings import Archive, MAX_BYTES, RATE, Take
from stream import FRAME, Segmenter, Session


class Capture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.location = self.root/"recordings"
        self.store = Archive(self.location)

    def short(self, seed=0):
        take = Take()
        values = np.random.default_rng(seed).normal(0, .1, RATE).astype("f")
        take.capture(values)
        take.capture(values[300:4100]*.1, 300)
        take.capture(values[4500:]*-.5, 4500)
        return take

    def test_capacity_survives_restart_and_clock_change(self):
        records = []
        for i in range(13):
            take = self.short(i)
            take.created -= i * 5
            records.insert(0, self.store.save(take, "near"))
            self.assertLessEqual(self.store.used, MAX_BYTES)
        again = Archive(self.location)
        self.assertEqual(again.list(), (records, 0))
        self.assertEqual(again.page(1,6)[0],records[6:12])
        self.assertTrue(again.read(records[10].uid))
        again.delete(records[5].uid)
        self.assertEqual(len(again.list()[0]), 12)
        with self.assertRaises(FileNotFoundError):
            again.delete(records[5].uid)
        extra = self.location/"other.txt"
        extra.write_text("untouched")
        again.clear()
        self.assertEqual(list(self.location.iterdir()), [extra])

    def test_real_encrypted_quota_and_legacy_migration(self):
        one = self.store.save(self.short(1),"mine")
        size = self.store.used
        self.store.slots[0].rename(self.location/"take-07.bin")
        store = Archive(self.location,budget=2*size)
        self.assertTrue(store.read(one.uid))
        two = store.save(self.short(2),"mine")
        three = store.save(self.short(3),"mine")
        self.assertEqual(store.list(),([three,two],0))
        self.assertEqual(store.used,size*2)
        self.assertLessEqual(sum(x.stat().st_size for x in self.location.iterdir()),2*size)
        big = self.short()
        big.capture(np.zeros(RATE*4,'f'))
        with self.assertRaises(OSError):
            store.save(big,'off')
        self.assertEqual(Archive(self.location).list(),([three,two],0))

    def test_encrypted_roundtrip_gaps_and_tails(self):
        take = self.short()
        take.capture(np.full(RATE*17, .066, "f"))
        entry = self.store.save(take, "mine")
        raw, clean = self.store.read(entry.uid)
        self.assertEqual(len(raw), len(clean))
        self.assertEqual(raw, take.raw)
        self.assertEqual(clean[:len(take.clean)], take.clean)
        self.assertFalse(any(clean[len(take.clean):]))
        self.assertFalse(any(clean[4100*2:4500*2]))
        self.assertEqual(entry.kept, RATE-700)
        blob = self.store.slots[0].read_bytes()
        for sample in (raw[:300],clean[1024:1490],take.uid.encode()):
            self.assertNotIn(sample, blob)

    def test_rejected_has_no_original_on_clean_track(self):
        take = Take()
        take.capture(np.full(2410, .125, "f"))
        entry = self.store.save(take, "mine")
        raw, clean = self.store.read(entry.uid)
        self.assertEqual(entry.kept, 0)
        self.assertTrue(any(raw))
        self.assertEqual(clean, bytes(4820))

    def test_bad_header_and_damaged_track(self):
        entry = self.store.save(self.short(), "strong")
        path = self.store.slots[0]
        path.write_bytes(path.read_bytes()[:-19])
        with self.assertRaises((ValueError, pywintypes.error)):
            self.store.read(entry.uid)
        path.write_bytes(b"\xff"*10)
        self.assertEqual(self.store.list(), ([],1))
        self.store.clear()
        self.assertFalse(path.exists())

    def test_failed_commit_preserves_previous_ten(self):
        for i in range(10):
            self.store.save(self.short(i), "near")
        before = self.store.list()
        with patch("memory.os.replace", side_effect=OSError("out of space")), self.assertRaises(OSError):
            self.store.save(self.short(), "mine")
        self.assertEqual(before, self.store.list())
        self.assertEqual(len(list(self.location.iterdir())), 10)

    def test_trim_padded_last_frame_and_match_asr_wire_format(self):
        take = Take()
        x = np.linspace(-1.25,1.25,14517, dtype="f")
        take.capture(x)
        take.capture(np.pad(x, (0, 400)), 0)
        self.assertEqual(take.clean, packet(x)[2:])
        self.assertEqual(take.clean, take.raw)

    def test_long_segment_boundary_preserves_every_sample(self):
        class Continuous:
            def reset(self): pass
            def probability(self, _): return 1.
        take = Take()
        vad = Segmenter(Continuous(), lambda _:None, take.capture, positioned=True)
        x = np.sin(np.arange(FRAME*820+229)/20).astype("f")
        for start in range(0,len(x),320):
            chunk = x[start:start+320]
            take.capture(chunk)
            vad.accept(chunk)
        vad.finish()
        self.assertFalse(take.failed)
        self.assertEqual(take.kept, len(x))
        self.assertEqual(take.clean, take.raw)

    def test_short_pause_preroll_and_discarded_segment(self):
        class Voice:
            def reset(self): pass
            def probability(self, x): return float(x[0] > .1)
        session = Session(Voice(),None,"",lambda *_:None,None,lambda _:None,None)
        session.take = Take()
        class Screen:
            def screen(self, audio, draft=False):
                return np.empty(0,"f") if max(audio) < .5 else .5 * audio
        session.selector = Screen()
        segmenter = Segmenter(session.vad,lambda _:None,session._queue_final,positioned=True)
        x = np.repeat(np.array([.26]*11+[.01]*50+[.6]*12, dtype="f"),FRAME)
        session.take.capture(x)
        segmenter.accept(x)
        segmenter.finish()
        self.assertEqual(session.rejected, 1)
        self.assertFalse(session.take.failed)
        origin = (11+50-9) * FRAME
        self.assertEqual(session.take.clean[:2*origin], bytes(2*origin))
        self.assertEqual(session.take.clean[2*origin:], packet(.5*x[origin:])[2:])
        session.cancel()
        self.assertIsNone(session.take)

    def test_independent_history_and_recording_settings(self):
        path = self.root/"profile.bin"
        memory = Memory(path)
        memory.add_history("prior")
        take = self.short()
        self.store.save(take,"off")
        memory.add_history("local phrase", take.uid)
        self.assertEqual(Memory(path).history_ids, [take.uid, ""])
        memory.clear_history()
        self.assertEqual(Memory(path).history_ids, [])
        self.assertEqual(self.store.read(take.uid)[0], take.raw)
        memory.update_settings({"recordings":False})
        memory.add_history("kept")
        self.store.clear()
        self.assertEqual(Memory(path).history,["kept"])
        self.assertFalse(Memory(path).settings["recordings"])
