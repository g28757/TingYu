"""Regression cases for dropped speech. All recordings are synthetic or public."""
from pathlib import Path
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import accent
import acoustics
import desktop
from endpoints import Inputs
from benchmark import sample
from firered import candidates
import fusion
from isolation import SpeakerCheck
from learning import Learning
from memory import Memory
from personal import Plan
import language
import punctuation
from recordings import Take,Archive,audition,_pcm
from stream import Session


class Fusion(unittest.TestCase):
    def test_keep_words_heard_by_only_one_recognizer(self):
        self.assertEqual(fusion.combine("把文件保存到桌面","请把配置文件保存到桌面上。"),"请把配置文件保存到桌面上。")
        self.assertEqual(fusion.combine("不要把文件发出去","把文件发出去。",witness="不要把文件发出去"),"不要把文件发出去。")
        self.assertEqual(fusion.combine("把这个窗口关掉","不要把这个窗口关掉。"),"不要把这个窗口关掉。")
        self.assertEqual(fusion.combine("请把配置文件复制到桌面","请把文件复制到桌面。",witness="配置文件复制到桌面"),
                         "请把配置文件复制到桌面。")

    def test_protected_spans_do_not_disable_a_different_repair(self):
        a = "请打开 PYTHON 环境然后再更新全部依赖"
        b = "请打开 Python 环境然后更新全部依赖 3.12。"
        self.assertEqual(fusion.combine(a,b,"Python",witness=a),b.replace("然后","然后再"))
        self.assertEqual(fusion.combine("帮我在九点出发","帮我在 9:00 出发。"),"帮我在 9:00 出发。")
        self.assertEqual(fusion.combine("请打开听雨这个程序","请打开听屿这个程序。","听屿"),"请打开听屿这个程序。")

    def test_disagreement_word_evidence_and_failure_paths(self):
        low = [[(w,.99)] for w in "我今天去工园"]
        low[-2] = [("工",.42),("公",.39)]
        self.assertEqual(fusion.combine("我今天去工园","我今天去公园。",fire=low,witness="今天去公园"),"我今天去公园。")
        self.assertEqual(fusion.combine("打开打开打开打开打开","打开文件。",truncated=True),"打开文件。")
        self.assertEqual(fusion.combine("运行测试",""),"运行测试")
        self.assertFalse(fusion.alternatives("我不用删文件","我需要删文件","我不用删文件"))
        probs = candidates(np.array([1101,1100,1097,1020]),{0:"工",1:"公"},0)
        self.assertEqual(probs[0][0],"工")
        self.assertGreater(probs[1][1],.25)
        self.assertLessEqual(sum(p for _,p in probs),1.00001)

    def test_sentence_level_choices_and_literal_safety(self):
        text = "我今天的新情特别好。"
        plan = Plan({}, Learning())
        options = fusion.alternatives(text,text,"我今天的心情特别好")
        self.assertTrue(options)
        self.assertEqual(language.rerank(text,options,plan,None,()),"我今天的心情特别好。")
        self.assertFalse(fusion.alternatives(text,text,"我今天的心情特别好","新情"))
        self.assertEqual(language.rerank(text,[],plan,None,()),text)

    def test_punctuation_only_and_no_technical_rewrite(self):
        self.assertEqual(punctuation.refine("今天下午开会你能参加吗"),"今天下午开会，你能参加吗？")
        self.assertEqual(punctuation.refine("打开文件"),"打开文件")
        for text in ("打开 https://example.org/v1.0?q=3 然后继续","运行 Python 3.12 和 Node.js",
                     "把代码保存到 C:\\temp\\a_b.py", "请你检查一下API接口能不能用"):
            result=punctuation.refine(text)
            self.assertEqual(fusion.TOKEN.findall(result),fusion.TOKEN.findall(text))
            for token in ("Python 3.12","Node.js","https://example.org/v1.0?q=3",r"C:\temp\a_b.py"):
                if token in text:
                    self.assertIn(token,result)


class Audio(unittest.TestCase):
    def test_audition_uses_live_gate_without_recognizing_or_overwriting(self):
        import voiceprint
        x = sample("zh")
        enrolled = voiceprint.enroll(x)
        store = SimpleNamespace(load=lambda:enrolled)
        cancel = threading.Event()
        with patch("ipc.request",side_effect=AssertionError("Unexpected ASR")) as request:
            for name in ("mine","near","auto","off"):
                buf = _pcm(x)
                wet, kept = audition(buf,name,store,cancel)
                self.assertEqual(len(wet), len(buf))
                self.assertEqual(buf,_pcm(x))
                self.assertTrue(kept and any(wet),name)
            rejected, kept = audition(_pcm(sample("en")),"mine",store,cancel)
            self.assertEqual(kept,0)
            self.assertFalse(any(rejected))
            with self.assertRaises(RuntimeError):
                audition(_pcm(x),"mine",None,cancel)
            cancel.set()
            self.assertIsNone(audition(_pcm(x),"mine",store,cancel))
            request.assert_not_called()

    def test_echo_inverse_and_absolute_silence(self):
        clean = sample("zh")
        noisy = clean+.4*np.pad(clean[:-1440],(1440,0))
        out = acoustics.enhance(noisy)
        self.assertEqual(out.shape,noisy.shape)
        self.assertLess(np.std(out-clean),np.std(noisy-clean)*.40)
        noisy[9000:22000] = 0.
        out = acoustics.second_view(noisy)
        self.assertFalse(out[9000:22000].any())
        self.assertTrue(np.isfinite(out).all())
        silence = np.zeros(22000,'f')
        np.testing.assert_equal(acoustics.second_view(silence),silence)

    def test_rubbing_no_unbounded_gain(self):
        rng = np.random.default_rng(83541)
        x = .02*rng.normal(size=48220).astype('f')
        x[2000:2200] += rng.normal(size=200).astype("f")*.45
        y = acoustics.enhance(x)
        self.assertLess(np.std(y[2000:2200]),np.std(x[2000:2200]))
        self.assertTrue(np.max(abs(y))<=1. and np.isfinite(y).all())

    def test_recover_a_rejected_segment_before_publishing_the_next(self):
        first = np.full(8600,.1,'f')
        second = first*.5
        s = Session(None,None,"",lambda _:None,None,None,None)
        s.voice_mode = 'mine'
        s.take=Take()
        s.take.capture(np.r_[first,second])
        attempts=[]
        def recover(vad,start,end):
            attempts.append((start,end))
            return [(0,first*.9)]
        s.selector=SimpleNamespace(screen=lambda x,start:second if start else np.empty(0,'f'),
                                   recover=recover,received=17200)
        s._queue_final(first,0)
        s._queue_final(second,len(first))
        s._recheck(17200)
        self.assertEqual(attempts,[(0,len(first))])
        self.assertEqual(s.finals.qsize(),2)
        np.testing.assert_array_equal(s.finals.get()[1],first*.9)
        np.testing.assert_array_equal(s.finals.get()[1],second)
        self.assertFalse(s.take.failed)

    def test_supported_edge_never_spreads_into_an_unmatched_turn(self):
        ref = SimpleNamespace(center=np.array([.75],"f"),vectors=np.array([[.75]],"f"))
        speaker = SpeakerCheck(np.array([.75],"f"),[ref,ref])
        x = np.full(5*9600,.03,"f")
        scores = [.39,.47,.39,.14,.38]
        def check(z):
            if len(z)>32000:
                return .50
            if len(z)>19200:
                return .51
            return .39
        with patch.object(speaker,"_match",return_value=.50),patch.object(
                speaker,"_score",side_effect=[.50,*scores,.39,.50,.50,.39,.49,.50]):
            y=speaker.screen(x,reference_audio=x)
        self.assertTrue(y[12000:22500].all())
        self.assertFalse(y[-12000:].any())

    def test_released_driver_does_not_serialize_the_next_press(self):
        dev = "wasapi:{0.0.1.00000000}.{11111111-2222-3333-4444-555555555555}"
        mic = desktop.Microphone()
        mic.inputs = Inputs({dev:"test"},dev)
        first,second,closing,done = [threading.Event() for i in range(4)]
        actions,heard = [],[]
        def simulate(owner,key,metadata,publish,cancelled):
            actions.append(key)
            owner.active_key,owner.active_name=dev,"test"
            index=len(actions)
            publish(np.ones(160,'f')*index)
            if index==1:
                first.set()
                closing.wait(4)
                publish(np.full(160,99.,'f'))
            else:
                second.set()
            done.wait(4)
        with patch("wasapi.capture",side_effect=simulate),patch.object(mic._device,"start") as legacy:
            try:
                self.assertFalse(actions)
                mic.start(-1,lambda y:heard.append(int(y[0])),self.fail)
                self.assertTrue(first.wait(1))
                mic.stop()
                mic.start(-1,lambda y:heard.append(int(y[0])),self.fail)
                self.assertTrue(second.wait(1))
                closing.set()
                mic.stop()
            finally:
                done.set()
                closing.set()
                mic.shutdown()
                mic._direct.shutdown(wait=True)
            legacy.assert_not_called()
        self.assertEqual(heard,[1,2])


class Training(unittest.TestCase):
    def test_explicit_approval_undo_and_encrypted_rebuild(self):
        uid = "f"*32
        audio=sample("zh")
        with tempfile.TemporaryDirectory() as home:
            path=Path(home)
            raw=Take()
            raw.capture(audio)
            archive=Archive(path/"archive")
            archive.save(raw,"mine")
            profile=Memory(path/"profile.bin")
            self.assertIsNone(profile.learning.head)
            data=accent.verified(uid,0,1,audio,"开放时间早上九点至下午五点","开饭时间早上九点至下午五点")
            profile.update_learning("confirm_recording",data)
            profile.update_learning("confirm_recording",data)
            learned=profile.learning
            self.assertEqual(learned.trained(uid),1)
            model=learned.head
            self.assertGreater(model.count,8)
            self.assertGreater(model.evidence("开",data.examples[0][1]),.5)
            self.assertEqual(model.evidence("外",data.examples[0][1]),0)
            self.assertNotIn(data.examples[0][1].encode(),profile.path.read_bytes())
            self.assertNotIn("开放时间",json.dumps(learned.dump(),ensure_ascii=False))
            reloaded=Memory(profile.path).learning
            np.testing.assert_allclose(model.weights,reloaded.head.weights)
            self.assertIsNone(learned.configure({"accent":False}).head)
            self.assertIsNone(learned.clear("samples").head)
            self.assertIsNone(learned.clear("reviews").head)
            profile.update_learning("untrain",uid)
            self.assertIsNone(Memory(profile.path).learning.head)
            self.assertEqual(len(archive.list()[0]),1)

    def test_blank_unconfirmed_and_damaged_examples_cannot_train(self):
        with self.assertRaises(ValueError):
            accent.verified('1'*32,0,0,np.zeros(32000,'f'),"无效")
        with self.assertRaises(ValueError):
            accent.verified('1'*32,0,0,sample("zh"),"")
        self.assertFalse(Learning.read({"verified":[dict(uid="bad")]}).reviews)
