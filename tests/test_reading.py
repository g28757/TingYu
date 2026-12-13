"""No user profile, speech or real audio devices."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
import win32crypt

from learning import Learning, Trace
from memory import Memory, _FLAGS
from personal import Plan
from pronunciation import Acoustics
from reading import Book, align, observe, target_hit, check_sentence
from reading_material import CARDS, GROUPS, folded, make_card


def card(word):
    return next(c for c in CARDS if c.word == word)


def trace(raw, direction=1):
    v = np.tile(np.array([7,-2,4,3,1,2,4,-6,-3,3,1,2,3,-4],dtype="i1")*direction, (30,1))
    return Trace(raw, sound=Acoustics(raw, v, ((0,len(raw),0,len(v)),)))


def teach(state, word, heard=None, *, isolated=False, direction=1):
    c = next(c for c in state.book.cards if c.word == word)
    text = (word if isolated else c.example).replace(word, heard or word)
    p = observe(c, isolated, text, (trace(text,direction),))
    assert p and p.sample, text
    return state.read_aloud(p)


def render(state, raw, direction=1, rules=None):
    return Plan(rules or {},state).render(raw, trace(raw,direction).sound)


def basic():
    return Learning().configure({"context":False})


class Material(unittest.TestCase):
    def test_all_cards_align_both_modes_no_leakage(self):
        self.assertGreaterEqual(len(CARDS), 140)
        self.assertGreaterEqual(len(GROUPS), 8)
        self.assertEqual(len({folded(c.word) for c in CARDS}), len(CARDS))
        self.assertFalse({folded(c.example) for c in CARDS} & {folded(c.check) for c in CARDS})
        for c in CARDS:
            with self.subTest(word=c.word):
                make_card(c.word, c.example, c.check)
                self.assertNotEqual(folded(c.example), folded(c.check))
                self.assertIsNone(align(c,False,c.example.replace(c.word,"")))
                self.assertIsNone(align(c,False,"完全无关的内容"))
                self.assertTrue(check_sentence(c,c.check))
                self.assertTrue(check_sentence(c,c.check.replace(c.word,"错词")))
                self.assertFalse(check_sentence(c,"毫不相干"))
                for isolated, text in ((False,c.example),(True,c.word+"！")):
                    p = observe(c, isolated, text, [trace(text)])
                    self.assertEqual(c.word,p.heard)
                    self.assertFalse(p.different)
                    self.assertEqual(len(p.sample),448)

    def test_anchored_mixed_script_and_correct_word_despite_other_typos(self):
        c = card("Python")
        for old in ("派森","py thon","PYTHON","Ｐｙｔｈｏｎ","Pyton"):
            line = c.example.replace(c.word,old)
            p = observe(c,False,line,[trace(line)])
            self.assertEqual(p.heard,old)
        phone = card("麦克风")
        self.assertIsNotNone(align(phone,False,phone.example.replace("夹","加")))
        for raw in ("我用数据。", "我用 Python。", "处理这些数据。", "Python", "我用。处理这些数据。",
                    "我用 Python Python 处理这些数据。","我用 Pythonista 处理这些数据。",
                    "我用派，森处理这些数据。", "我用很长很长一段不相干的内容处理这些数据。"):
            self.assertIsNone(align(c,False,raw),raw)
        self.assertIsNone(align(c,True,"派森。"))
        self.assertIsNone(align(card("显存"),True,"明天"))
        self.assertIsNotNone(align(card("显存"),True,"现存！"))
        self.assertFalse(target_hit("提交到 GitHub。","Git"))
        self.assertTrue(target_hit("使用 Git。","Git"))

    def test_segment_mapping_fail_closed(self):
        c = card("Python")
        a, b = trace("我用"),trace("派森处理这些数据。")
        raw = a.text+b.text
        self.assertTrue(observe(c, False, raw,(a,b)).sample)
        self.assertIsNone(observe(c,False,raw,(b,a)))
        self.assertIsNone(observe(c,False,raw,(a,)))
        self.assertIsNone(observe(c,False,raw,(trace("我用派"),trace("森处理这些数据。"))))

    def test_custom_limits(self):
        for args in [("C",), ("..",), ("<b>张三</b>",), ("字"*11,), ("Python","我用 python 编程"),
                     ("蚌埠","去蚌埠蚌埠","我回蚌埠"),("智能工单","打开智能工单","打开智能工单。")]:
            with self.assertRaises(ValueError):
                make_card(*args)
        c = make_card("智能工单")
        self.assertIn(c.word,c.example)
        self.assertIn(c.word,c.check)
        with self.assertRaises(ValueError):
            Book().add(make_card("P Y T H O N"))


class Profiles(unittest.TestCase):
    def test_neighbor_templates_are_bounded_do_not_cross_pauses_and_clear(self):
        item = card("南")
        raw = item.example
        state = basic()
        for i in range(8):
            rng = np.random.default_rng(i)
            features = rng.integers(-55,56,size=(len(raw)*12,14),dtype=np.int8)
            spans = tuple((k,k+1,k*12,(k+1)*12) for k in range(len(raw)) if raw[k].isalnum())
            t = Trace(raw, sound=Acoustics(raw,features,spans))
            p = observe(item,False,raw,[t])
            self.assertEqual(len(p.links),2)
            self.assertFalse(any("门" in k for k,sample in p.links))
            state = state.read_aloud(p)
        self.assertEqual(len(state.book.get("南").links),10)
        self.assertEqual(state,Learning.read(json.loads(json.dumps(state.dump()))))
        self.assertFalse(state.clear("samples").book.get("南").links)
        changed = raw.replace("南门","南，门")
        spans = tuple((k,k+1,k*12,(k+1)*12) for k in range(len(changed)) if changed[k].isalnum())
        t = Trace(changed,sound=Acoustics(changed,features,spans))
        self.assertEqual(len(observe(item,False,changed,[t]).links),1)

    def test_custom_example_can_share_a_builtin_without_destroying_earlier_samples(self):
        state = teach(basic(),"Python")
        initial = state.book.get("Python")
        custom = make_card("Python","我用 Python 生成报表。","把这段逻辑改成 Python。")
        added = state.add_card(custom)
        self.assertTrue(added.book.last_custom)
        with self.assertRaises(ValueError):
            added.add_card(custom)
        t = trace(custom.example)
        again = added.read_aloud(observe(custom,False,t.text,[t]))
        self.assertEqual(again.book.get("Python").count,2)
        self.assertTrue(Learning.read(again.dump()).book.last_custom)
        self.assertEqual(added.remove_card("Python").book.get("Python"), initial)
        self.assertNotIn(custom,again.remove_card("Python").book.custom)

    def test_encrypted_roundtrip_and_forgetting(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"profile.bin"
            m = Memory(p)
            m.add_history("之前的听写")
            m.remember("旧词","新词")
            c = make_card("测试助手","请打开测试助手。","试试测试助手的效果。")
            m.update_learning("add_card", c)
            raw = "请打开测试助守。"
            obs = observe(c, False, raw, [trace(raw)])
            m.update_learning("read_aloud",obs)
            data = Memory(p)
            self.assertEqual(m.learning,data.learning)
            self.assertNotIn(c.word.encode(),p.read_bytes())
            decoded = win32crypt.CryptUnprotectData(p.read_bytes(),None,None,None,_FLAGS)[1]
            self.assertNotIn(raw.encode(),decoded)
            self.assertNotIn("vectors", decoded.decode("utf8"))
            row = data.learning.book.get(c.word)
            self.assertEqual(row.variants[0].heard,"测试助守")
            self.assertEqual(row.samples,(obs.sample,))
            self.assertTrue(row.review)
            data.update_learning("clear","samples")
            self.assertFalse(data.learning.book.get(c.word).samples)
            self.assertEqual(data.learning.book.get(c.word).count,1)
            data.update_learning("forget","reading/"+c.word)
            self.assertFalse(data.learning.book.lessons)
            self.assertIn(c,data.learning.book.custom)
            data.update_learning("read_aloud",obs)
            data.update_learning("clear","entries")
            self.assertIn(c,data.learning.book.custom)
            self.assertFalse(data.learning.book.lessons)
            data.update_learning("read_aloud",obs)
            data.update_learning("remove_card",c.word)
            self.assertFalse(Memory(p).learning.book.custom)
            self.assertFalse(Memory(p).learning.book.lessons)
            self.assertEqual(data.history,["之前的听写"])
            self.assertEqual(data.rules,{"旧词":"新词"})
            self.assertEqual(p.read_bytes(),(p.parent/"profile.bin.bak").read_bytes())

    def test_bounded_diverse_samples_and_accent_switch(self):
        l = basic()
        c = card("CPU")
        for i in range(9):
            t = trace("CPU")
            t.sound.vectors[:,0] = i
            l = l.read_aloud(observe(c,True,"CPU",[t]))
        self.assertEqual(l.book.get("CPU").singles,9)
        self.assertEqual(len(l.book.get("CPU").samples),5)
        self.assertEqual(Learning.read(json.loads(json.dumps(l.dump()))),l)
        off = l.configure({"accent":False})
        off = teach(off,"CPU")
        self.assertEqual(off.book.get("CPU").samples,l.book.get("CPU").samples)
        self.assertEqual(off.book.get("CPU").sentences,1)
        self.assertEqual(off.book.last,"CPU")
        self.assertEqual(off.book.mode,"sentence")

    def test_legacy_and_bad_card_do_not_lose_other_memory(self):
        l = teach(teach(basic(),"CPU"),"Excel")
        old = l.dump()
        old.pop("reading")
        self.assertEqual(Learning.read(old).book, Book())
        data = json.loads(json.dumps(l.dump()))
        data["reading"]["lessons"][0]["samples"] = ["!x!"]
        data["reading"]["custom"] = [None, [False,"",""]]
        self.assertEqual([row.word for row in Learning.read(data).book.lessons],["CPU"])
        self.assertEqual(Book.read("broken"),Book())


class Recognition(unittest.TestCase):
    def test_guided_prompt_never_escapes(self):
        s = teach(basic(), "Python", "派森")
        phrase = "我用派森处理这些数据。"
        for x in ("", "晚饭吃什么？", phrase):
            self.assertEqual(Plan({"派森":"Python"},s, practice=True).context(x),"")
        self.assertEqual(Plan({},s,practice=True).process(phrase).text,phrase)
        self.assertIn("Python",Plan({},s).context(phrase))
        self.assertNotIn("Python",Plan({},s).context("派森下楼了。"))
        self.assertNotIn("Python",Plan({},s).context(""))

    def test_confirmed_alias_generalization_and_negative_controls(self):
        s = teach(basic(),"Python","派森")
        raw = "试着用派森写个小工具。"
        result = render(s,raw)
        self.assertEqual(result.text,"试着用Python写个小工具。")
        self.assertEqual(result.changes[0].reason,"朗读练习")
        self.assertEqual(render(s,raw,-1).text,raw)
        self.assertEqual(render(s.configure({"accent":False}),raw).text,raw)
        self.assertEqual(render(s.clear("samples"),raw).text,raw)
        self.assertEqual(render(s.forget("reading/Python"),raw).text,raw)
        self.assertEqual(render(teach(s,"Python","派森"),raw,-1).text,result.text)
        for x in ("派森今天要去学校。","我认识一个叫派森的人。","他给派森发了消息。","派森。","明天见"):
            self.assertEqual(render(s,x).text,x)
        undo = result.edit(result.text.index("Python"),"Python","派森")
        self.assertTrue(undo.undo)
        self.assertEqual(render(s.update(undo),raw).text,raw)
        self.assertEqual(render(s,raw,rules={"派森":"个人指定"}).text,"试着用个人指定写个小工具。")

    def test_ordinary_english_case_acronym_and_identifier_boundaries(self):
        s = basic()
        for w in ("API","CPU","Word","GitHub","VS Code","C++","Node.js"):
            s = teach(s,w,isolated=True)
        t = "请在vs code里检查 A P I，看看 c p u 占用率。"
        self.assertEqual(render(s,t).text,"请在VS Code里检查 API，看看 CPU 占用率。")
        self.assertEqual(render(s,"在 git hub 查看 node js。").text,"在 GitHub 查看 Node.js。")
        for raw in ("A word of advice.","word","capita and rapid","cpu_count api_2","张三的 CAPITOL",
                    "foo.api.com","https://github.com/api","api@example.com","CPU 和 GitHub","C++","C# 和 C"):
            self.assertEqual(render(s,raw).text,raw)

    def test_correct_reading_helps_with_new_homophone_only_with_voice_and_context(self):
        state = teach(basic(), "显存")
        old = card("显存").example.replace("显存","现存")
        self.assertEqual(render(state,old).text,card("显存").example)
        self.assertEqual(render(state,old,-1).text,old)
        unrelated = "这座山上的现存树木值得保护。"
        self.assertEqual(render(state,unrelated).text,unrelated)
        self.assertEqual(render(teach(state,"显存","现存"),unrelated).text,unrelated)
        self.assertNotIn("显存",Plan({},state).context(unrelated))

    def test_distinct_words_before_generalizing_a_habit(self):
        s = basic()
        for w in ("奶粉","牛奶"):
            s = s.add_card(make_card(w))
        s = teach(teach(s,"奶粉","来粉"),"奶粉","来粉")
        self.assertEqual(s.habits(),{})
        s = teach(s,"牛奶","牛来")
        self.assertIn(2,s.habits().values())
        self.assertEqual(s.clear("samples").habits(),{})
        self.assertEqual(s.forget("reading/奶粉").habits(),{})

    def test_latin_sound_exemplar_requires_voice_and_local_evidence(self):
        state = teach(basic(),"Python",isolated=True)
        raw = "用 Pyton 编写脚本。"
        self.assertEqual(render(state,raw).text, "用 Python 编写脚本。")
        self.assertEqual(render(state,raw,-1).text, raw)
        for other in ("我家旁边是 Pyton。","代码文件 Pyton.py", "部署 Pythonista","使用 NPU 开发"):
            self.assertEqual(render(state,other).text,other)
        self.assertEqual(render(state.clear("samples"),raw).text,raw)

    def test_single_characters_cannot_turn_into_global_substitutions(self):
        state = teach(basic(),"南","蓝",isolated=True)
        self.assertEqual(render(state,"蓝色的天空").text,"蓝色的天空")
        before = "学校的蓝门已经开了。"
        state = teach(state,"南","蓝")
        self.assertEqual(render(state,before).text,before)
        self.assertEqual(Plan({},state).context(before),"")
        with patch("language.Evidence.support",return_value=3.):
            self.assertEqual(render(state,before).text,card("南").example)
            self.assertEqual(render(state,before,-1).text,before)
            self.assertEqual(render(state,"我最喜欢蓝色").text,"我最喜欢蓝色")

    def test_conflicting_readings_without_a_winner_are_left_unchanged(self):
        s = basic()
        for word in ("语南","羽南"):
            s = s.add_card(make_card(word,"明天请联系"+word+"老师。","这位是"+word+"老师。"))
            s = teach(s,word,"雨南")
        sent = "明天请联系雨南老师。"
        self.assertEqual(render(s,sent).text,sent)

    def test_verification_isolates_practice_changes_and_never_saves(self):
        from practice import CheckPlan
        s = teach(basic(),"CPU")
        plan = CheckPlan({"机器":"电脑"},s)
        self.assertEqual(plan.context("C P U"),"")
        result = plan.process("机器上的 C P U。")
        self.assertEqual(result.text,"机器上的 C P U。")
        self.assertEqual(result.before,"电脑上的 C P U。")
        self.assertEqual(result.after,"电脑上的 CPU。")
        self.assertEqual(plan.learning,s)
        self.assertEqual(plan.learning.book.get("CPU").count,1)
