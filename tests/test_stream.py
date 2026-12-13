import threading
import time
import unittest
import numpy as np
from stream import Detector, Segmenter, Session, SessionWorkers, FRAME, MAX_FRAMES, join_parts
from benchmark import sample


class ConstantSpeech:
    def reset(self):
        pass

    def probability(self, frame):
        return 1. if np.max(frame) else 0.


class TestStreaming(unittest.TestCase):
    def test_full_silence_and_samples(self):
        segments, drafts = [], []
        detector = Segmenter(Detector(), drafts.append, segments.append)
        detector.accept(np.zeros(32000, 'f'))
        self.assertEqual(drafts, [])
        for lang in ('zh','en'):
            x = np.r_[sample(lang), np.zeros(15000,'f')]
            for pos in range(0, len(x), 320):
                detector.accept(x[pos:pos+320])
        detector.finish()
        self.assertEqual(len(segments), 2)
        self.assertGreater(len(drafts), 10)
        self.assertTrue(all(len(s) <= 192000 for s in drafts+segments))

    def test_long_recording_no_dropped_frames(self):
        segments = []
        detector = Segmenter(ConstantSpeech(), lambda _:None, segments.append)
        samples = np.full(FRAME*1000+80, .3, dtype='f')
        detector.accept(samples)
        detector.finish()
        self.assertTrue(all(len(s)<=MAX_FRAMES*FRAME for s in segments))
        self.assertTrue(np.array_equal(np.concatenate(segments)[:len(samples)], samples))

    def test_bilingual_join(self):
        self.assertEqual(join_parts(['hello', 'World.', 'Name']), 'hello World. Name')
        self.assertEqual(join_parts(['中文', '输入', 'OpenAI', '应用']), '中文输入OpenAI应用')

    def test_shared_workers_keep_collecting_while_final_is_busy(self):
        pool = SessionWorkers()
        detector = ConstantSpeech()
        busy, resume, preview = (threading.Event() for _ in range(3))
        final_calls, finished, errors = [], [], []

        def make_session(i):
            def call(kind, payload):
                if kind == 'preview':
                    if i == 1:
                        preview.set()
                    return {'text': 'preview'}
                final_calls.append(i)
                if i == 0:
                    busy.set()
                    if not resume.wait(5):
                        raise TimeoutError
                if i == 3:
                    raise RuntimeError('Simulated failure')
                return {'text': str(i)}

            def complete(text, failed):
                finished.append((i, text, failed))

            session = Session(detector,call,'',lambda _:None,complete,lambda _:None,errors.append)
            session.start(pool)
            session.feed(np.ones(16000, 'f'))
            return session

        try:
            make_session(0).stop()
            self.assertTrue(busy.wait(2))
            second = make_session(1)
            self.assertTrue(preview.wait(2))
            second.stop()
            for i in range(2, 12):
                make_session(i).stop()
            self.assertEqual(final_calls, [0])
            self.assertEqual(finished, [])
        finally:
            resume.set()
            pool.close()
            for thread in pool.threads:
                thread.join(3)
        self.assertFalse(any(t.is_alive() for t in pool.threads))
        self.assertEqual(final_calls, list(range(12)))
        self.assertEqual([i for i, _, _ in finished], list(range(12)))
        for i, text, failed in finished:
            self.assertEqual(failed, i == 3)
            if failed:
                # A preview can be retained for manual review, never auto-inserted.
                self.assertIn(text, ('', 'preview'))
            else:
                self.assertEqual(text, str(i))
        self.assertFalse(errors)

    def test_stale_draft_cannot_overwrite_final(self):
        updates, finals, errors = [], [], []
        done = threading.Event()
        def request(kind, payload):
            if kind == 'preview':
                time.sleep(.05)
                return {'text':'旧草稿'}
            return {'text':'定稿'}
        def finish(result, failed):
            finals.append((result, failed))
            done.set()
        session = Session(ConstantSpeech(),request,'',updates.append,finish,lambda x:None,errors.append)
        session.start()
        session.feed(np.ones(16000,'f'))
        time.sleep(.01)
        session.stop()
        self.assertTrue(done.wait(3))
        for t in session.threads:
            t.join(1)
        self.assertEqual(finals,[('定稿',False)])
        self.assertEqual(updates[-1],'定稿')
        self.assertEqual(errors,[])
