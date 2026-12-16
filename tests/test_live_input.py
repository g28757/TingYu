"""Deterministic text revision checks with no windows, microphones or system input."""
import base64
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from live_input import Turn, agreed, clean, compose, delta, prefix, units
from stream import FRAME, Session


class Deltas(unittest.TestCase):
    def test_replay_utf16_suffixes(self):
        result = ""
        for new in ("我", "我在", "我在写代码。", "我再写代码🙂", "我再写代码。", "", "Hello, world"):
            command, n, guard, suffix = delta(result,new,True).split()
            self.assertEqual(command,"WRITE")
            decode=lambda text: base64.b64decode(text).decode() if text!="-" else ""
            self.assertTrue(result.endswith(decode(guard)))
            keep=units(result)-int(n)
            result=result.encode("utf-16-le")[:keep*2].decode("utf-16-le")+decode(suffix)
            self.assertEqual(result,new)
        self.assertEqual(prefix("🙂你","🙂好"),"🙂")
        self.assertEqual(units("A🙂"),3)
        self.assertIsNone(delta("甲","乙",False))
        self.assertIsNone(delta("", "a"*4097,True))
        self.assertEqual(clean("a\r\n越\t过\u2028新\x00行\x7f"),"a 越 过 新 行 ")

    def test_unverified_controls_only_append_agreed_words(self):
        self.assertEqual(agreed("今天的天器","今天的天气"),"今天的天")
        self.assertEqual(agreed("open the Git","open the GitHub"),"open the")
        self.assertEqual(agreed("hello world","hello work"),"hello")
        self.assertEqual(agreed("Hello","Hello."),"Hello")
        first=Turn(1,True,True)
        second=Turn(2,True,True)
        second.change("下一段",False)
        self.assertEqual(compose([first,second],True,False),"")
        first.change("第一句还",False)
        first.change("第一句正在说",False)
        self.assertEqual(compose([first,second],False,False),"第一句")
        self.assertEqual(compose([first,second],True,False),"第一句正在说下一段")
        first.closed=True
        first.confirmed="第一句。"
        self.assertEqual(compose([first,second],True,False),"第一句。下一段")
        self.assertEqual(compose([first,second],True,True),"第一句。")

    def test_voice_protection_and_disabled_draft(self):
        turn=Turn(1,True,True)
        turn.change("没有定稿",True)
        turn.change("没有定稿的片段",True)
        self.assertEqual(turn.value(False,False),"")
        self.assertEqual(turn.value(True,False),"没有定稿的片段")
        turn.live=False
        self.assertEqual(turn.value(True,False),"")
        turn.confirmed="最后定稿。"
        self.assertEqual(turn.value(True,False),"最后定稿。")


class LiveWords(unittest.TestCase):
    @staticmethod
    def stream(process=lambda *_:None):
        vad=SimpleNamespace(reset=lambda:None, probability=lambda frame:1.)
        s=Session(vad,process,"",lambda text:None,lambda *_:None,lambda _:None,lambda _:None)
        s.updates=[]
        s.live=s.updates.append
        return s

    def test_no_insertion_beyond_gap_and_retract_empty_final(self):
        s=self.stream()
        s.current=1
        s._show(1,"后半段",draft=True)
        self.assertEqual(s.updates,[""])
        s._show(0,"前半段。")
        self.assertEqual(s.updates[-1],"前半段。后半段")
        s._show(1,"")
        s._show(1,"迟到的识别",draft=True,accepted=True)
        self.assertEqual(s.updates[-1],"前半段。")

    def test_rejected_segment_cannot_reappear(self):
        s=self.stream()
        s._show(0,"不应保留",draft=True)
        s.selector=SimpleNamespace(screen=lambda *_:np.empty(0,"f"))
        s._queue_final(np.ones(4096,"f"))
        s._show(0,"延迟草稿",draft=True,accepted=True)
        self.assertEqual(s.updates,["不应保留",""])
        self.assertTrue(s.finals.empty())

    def test_short_release_gets_fast_text_while_final_is_busy(self):
        draft,release,done=threading.Event(),threading.Event(),threading.Event()
        def process(kind,packet):
            if kind=="preview":
                return {"text":"短句"}
            release.wait(3)
            return {"text":"短句。"}
        s=self.stream(process)
        s.live=lambda t:(s.updates.append(t),draft.set())
        s.finished=lambda *_:done.set()
        try:
            s.start()
            s.feed(np.full(8*FRAME,.025,"f"))
            s.stop()
            self.assertTrue(draft.wait(2))
            self.assertEqual(s.updates,["短句"])
            self.assertFalse(done.is_set())
        finally:
            release.set()
            for worker in s.threads:
                worker.join(3)
        self.assertTrue(done.is_set())
        self.assertEqual(s.updates,["短句","短句。"])


if __name__=="__main__":
    unittest.main()
