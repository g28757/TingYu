"""Dialect learning on synthetic feedback and public, non-user speech."""
import json
from pathlib import Path
import tempfile
import unittest

from benchmark import sample
from dialect import sound_change
from learning import Edit, Learning, Trace
from memory import Memory
from observer import edits
from personal import Plan
from phonetics import confusion, primary


def teach(state, before, after, sentence=None, app=""):
    text = sentence or before
    return state.update(Edit(text, text.index(before), before, after, app, dialect=state.dialect))


def hear(state, text, app="", **kwargs):
    return Plan({}, state, app).process(text, **kwargs)


class TestDialects(unittest.TestCase):
    def setUp(self):
        self.state = Learning().configure({"context": False})

    def test_normalization_and_opt_out(self):
        cases = [
            ("今儿个斯巴热！", "今天特别热！"),
            ("今儿个丝芭热！", "今天特别热！"),
            ("看看今天的丝芭热搜。", "看看今天的丝芭热搜。"),
            ("这张调查表讲了什么？", "这张调查表讲了什么？"),
            ("俺们啥时候去蚌埠南站？", "我们什么时候去蚌埠南站？"),
            ("用 Python 咋处理这个表？", "用 Python 怎么处理这个表？"),
            ("你在干啥呢？", "你在做什么？"),
            ("你管好你的事，照合同办。", "你管好你的事，照合同办。"),
            ("请代表讲了再走。这张调查表讲了什么？", "请代表讲了再走。这张调查表讲了什么？"),
            ("“今儿个斯巴热”咋写？", "“今儿个斯巴热”怎么写？"),
            ("今天学方言，俺们是怎么读的？", "今天学方言，俺们是怎么读的？"),
            ("https://example.org/咋用", "https://example.org/咋用"),
            ("请保留「啥时候」和《俺们》。", "请保留「啥时候」和《俺们》。"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(hear(self.state, raw).text, expected)
                self.assertEqual(hear(self.state.select_dialect(""), raw).text, raw)
        paused = self.state.save_dialect(self.state.dialect, "蚌埠话", False, True)
        self.assertEqual(hear(paused, "今儿个斯巴热！").text, "今儿个斯巴热！")
        self.assertFalse(self.state.entries)

    def test_named_profiles_and_no_global_leak(self):
        s = teach(self.state, "不照气", "不行")
        original = s.dialect
        before = Plan({}, s)
        s = s.save_dialect("", "另一个地方")
        other = s.dialect
        self.assertEqual(hear(s, "今天不照气。").text, "今天不照气。")
        self.assertEqual(hear(s, "斯巴热。").text, "斯巴热。")
        self.assertEqual(before.process("这事不照气。").text, "这事不行。")
        s = teach(s, "不照气", "不合适")
        self.assertEqual(hear(s, "今天不照气。").text, "今天不合适。")
        s = s.save_dialect(original, "我的家乡话", False, True)
        self.assertEqual(s.region.name, "我的家乡话")
        self.assertEqual(hear(s, "今天不照气。").text, "今天不行。")
        s = s.update(Edit("普通用语", 0, "普通用语", "通用写法"))
        s = s.drop_dialect(original)
        self.assertIsNone(s.region)
        self.assertEqual(hear(s, "今天不照气。").text, "今天不照气。")
        self.assertEqual(hear(s, "普通用语").text, "通用写法")
        self.assertEqual({e.dialect for e in s.entries}, {"", other})
        self.assertEqual(Learning.read(json.loads(json.dumps(s.dump()))), s)

    def test_city_prompt_is_contextual(self):
        p = Plan({}, self.state)
        self.assertEqual(primary("回蚌埠", 1), "beng")
        self.assertEqual(primary("河蚌", 1), "bang")
        self.assertIn("蚌埠南站", p.context("去崩步南站的票"))
        self.assertNotIn("蚌埠", p.context("公司本部的票"))
        self.assertEqual(p.process("回公司本部开会").text, "回公司本部开会")
        self.assertNotIn("蚌埠", Plan({},self.state.select_dialect("")).context("去崩步南站"))

    def test_second_selection_preserves_acoustic_alignment(self):
        raw = "开放时间早上九点至下午五点。"
        t = hear(self.state, raw, samples=sample("zh"))
        original = t.edit(9,"下午","中午")
        self.assertTrue(original.sound)
        updated = t.revised(0,"开放时间","营业的时间",self.state.dialect)
        after = updated.edit(updated.text.index("下午"),"下午","中午")
        self.assertEqual(original.sound,after.sound)
        self.assertEqual(original.text,after.text)
        self.assertEqual(original.pos,after.pos)
        back = updated.edit(0,"营业的时间","开放时间")
        self.assertTrue(back.undo)
        self.assertTrue(back.valid())

    def test_profile_name_and_validation(self):
        for name in ("", "  ", "关闭方言", "家\n乡", "故乡" * 9, "蚌埠话"):
            with self.assertRaises(ValueError):
                self.state.save_dialect("", name)
        with self.assertRaises(ValueError):
            self.state.select_dialect("unknown")
        with self.assertRaises(ValueError):
            self.state.drop_dialect("")
        with self.assertRaises(ValueError):
            Learning.read({"dialects":{}, "dialect":"no-such-profile"})

    def test_learned_and_builtin_reversal_in_multi_change_sentence(self):
        raw = "俺们今儿个斯巴热，啥时候走？"
        t = hear(self.state, raw)
        self.assertEqual(t.text, "我们今天特别热，什么时候走？")
        e = t.edit(t.text.index("特别"), "特别", "斯巴")
        self.assertTrue(e.valid() and e.undo)
        self.assertEqual((e.old, e.new, e.dialect), ("特别热", "斯巴热", self.state.dialect))
        s = self.state.update(e)
        self.assertEqual(hear(s, raw).text, "我们今天斯巴热，什么时候走？")
        self.assertEqual(hear(s, "太远了，天气斯巴热。").text, "太远了，天气特别热。")
        custom = t.edit(t.text.index("特别"), "特别", "十分")
        self.assertEqual(custom.old, "斯巴热")
        self.assertEqual(custom.new, "十分热")
        self.assertTrue(custom.valid() and not custom.undo)
        self.assertEqual(hear(s.update(custom), raw).text, "我们今天十分热，什么时候走？")
        personal = teach(self.state, "不照气", "不行")
        t = hear(personal, "开会不照气。")
        self.assertEqual(t.text, "开会不行。")
        u = t.edit(2, "不行", "不照气")
        self.assertTrue(u.undo)
        s = personal.update(u)
        self.assertEqual(hear(s, "开会不照气。").text, "开会不照气。")
        self.assertEqual(s.entries[0].misses, 1)

    def test_single_syllable_needs_context(self):
        s = teach(self.state, "管", "可以", "这周末管吗")
        self.assertEqual(hear(s, "这周末管吗").text, "这周末可以吗")
        self.assertEqual(hear(s, "请管理好合同").text, "请管理好合同")
        self.assertEqual(hear(s, "管道需要检修").text, "管道需要检修")
        self.assertNotIn("可以", Plan({}, s).context("管道需要检修"))

    def test_real_pronunciation_and_practice_bypass(self):
        raw = "开放时间早上九点至下午五点。"
        audio = sample("zh")
        s = teach(self.state, "早上", "上午")
        plan = Plan({"五点":"六点"}, s, practice=True)
        self.assertFalse(plan.context(raw))
        t = plan.process(raw, audio)
        self.assertEqual(t.text, raw)
        self.assertFalse(t.changes)
        event = t.edit(4, "早上", "上午")
        self.assertEqual((event.dialect, len(event.sound)), (s.dialect, 448))
        s = s.update(event)
        self.assertEqual(len(s.entries[0].samples), 1)
        self.assertFalse(s.clear("samples").entries[0].samples)
        self.assertIsNone(hear(s.configure({"accent":False}), raw, samples=audio).sound)

    def test_two_decodings_share_a_reading_but_not_an_ordinary_word(self):
        # Labels are fabricated. Reuse a public acoustic clip to isolate recognition logic.
        clip = sample("zh")[:32000]
        heard = (("不",600),("兆",900),("气",1200))
        base = Plan({},self.state,practice=True).process("不胀气。",clip,heard)
        first = base.edit(0,"不胀气","不行")
        self.assertTrue(first.reading and first.sound)
        s = self.state.update(first)
        serialized = json.dumps(s.dump(), ensure_ascii=False)
        self.assertNotIn("兆", serialized)
        self.assertEqual(s,Learning.read(json.loads(serialized)))
        h = hear(s,"不照气。",samples=clip,ticks=heard)
        self.assertEqual(h.text,"不行。")
        self.assertEqual(hear(s,"不照气。",samples=clip,ticks=heard[:2]).text,"不照气。")
        self.assertEqual(hear(s,"不照气。",samples=sample("en")[:32000],ticks=heard).text,"不照气。")
        ordinary = (("不",600),("胀",900),("气",1200))
        self.assertEqual(hear(s,"不胀气。",samples=clip,ticks=ordinary).text,"不胀气。")
        self.assertEqual(hear(s,"我吃完饭不胀气。").text,"我吃完饭不胀气。")
        undo = h.edit(0,"不行","不照气")
        self.assertEqual(hear(s.update(undo),"不照气。",samples=clip,ticks=heard).text,"不照气。")
        cleared = s.clear("samples")
        self.assertFalse(cleared.entries[0].readings)
        self.assertEqual(hear(cleared,"不照气。",samples=clip,ticks=heard).text,"不照气。")

    def test_data_derived_patterns_require_distinct_syllables(self):
        # Not in the old hardcoded m/w list. This stands for confirmed ASR errors,
        # not an assumption about how any region or individual speaks.
        self.assertIsNone(confusion("闷", "问"))
        self.assertEqual(sound_change("闷", "问")[0], ("声母","m","w"))
        s = self.state.customize("docs.exe", "general", "晚饭")
        for i in range(4):
            s = teach(s,"闷路","问路")
        self.assertFalse(s.dialect_patterns()[0].ready)
        self.assertEqual(hear(s,"去吃满饭","docs").text,"去吃满饭")
        s = teach(s,"木理","物理")
        self.assertTrue(s.dialect_patterns()[0].ready)
        self.assertEqual(hear(s,"去吃满饭","docs").text,"去吃晚饭")
        self.assertEqual(hear(s,"去吃满饭","other").text,"去吃满饭")
        self.assertEqual(hear(s,"去吃碗饭","docs").text,"去吃碗饭")
        self.assertEqual(hear(s,"请保留“满饭”","docs").text,"请保留“满饭”")
        self.assertEqual(hear(s.configure({"accent":False}),"去吃满饭","docs").text,"去吃满饭")
        self.assertEqual(hear(s.select_dialect(""),"去吃满饭","docs").text,"去吃满饭")
        self.assertEqual(hear(s.forget(s.entries[0].key),"去吃满饭","docs").text,"去吃满饭")

    def test_direction_threshold_and_scoped_patterns(self):
        s = self.state.customize("docs.exe", "general", "上海、私人")
        s = s.customize("next.exe", "general", "上海、私人")
        s = teach(s, "私傅", "师傅", app="docs.exe")
        s = teach(s, "桑班", "上班", app="docs.exe")
        self.assertFalse(s.dialect_patterns("docs.exe")[0].ready)
        self.assertEqual(hear(s, "我去桑海", "docs").text, "我去桑海")
        s = teach(s, "桑班", "上班", app="docs.exe")
        t = hear(s, "我去桑海", "docs")
        self.assertEqual(t.text, "我去上海")
        self.assertEqual(t.changes[0].reason, "方言发音")
        self.assertEqual(hear(s, "遇到诗人", "docs").text, "遇到诗人")
        self.assertEqual(hear(s, "我去桑海", "next").text, "我去桑海")
        u = t.edit(2,"上海","桑海")
        self.assertEqual(hear(s.update(u),"我去桑海","docs").text,"我去桑海")

    def test_fixed_priority_and_no_chain(self):
        p = Plan({"斯巴热": "很热", "很热": "炎热"}, self.state)
        self.assertEqual(p.process("今儿个斯巴热。").text, "今天很热。")
        self.assertEqual(Plan({"巴热":"保留"}, self.state).process("斯巴热").text, "斯保留")
        self.assertEqual(Plan({}, teach(self.state,"斯巴热","非常热")).process("今儿个斯巴热").text,
                         "今天非常热")

    def test_external_confirmations_and_rejections(self):
        t = hear(self.state, "今儿个斯巴热。","editor")
        events = edits(t,"今天斯巴热。")
        self.assertEqual(len(events),1)
        self.assertTrue(events[0].undo)
        s = self.state.update(events[0])
        self.assertEqual(hear(s,"今儿个斯巴热。","editor").text, "今天斯巴热。")
        self.assertEqual(hear(s,"今儿个斯巴热。","other").text, "今天特别热。")
        self.assertFalse(edits(t,"今天非常有趣。"))
        self.assertFalse(edits(t,"今天的密码是1234。"))
        s = teach(self.state, "不照气", "不行", "家里停电不照气。")
        t = hear(s, "这事不照气。", "editor")
        self.assertEqual(t.text,"这事不照气。")
        positive = edits(t,"这事不行。")
        self.assertEqual([(e.old,e.new,e.dialect) for e in positive], [("不照气","不行",s.dialect)])
        self.assertEqual(s.select_dialect("").update(positive[0]), s.select_dialect(""))
        self.assertFalse(edits(Trace("这事不照气。","editor.exe",dialect=s.dialect),"这事不行。"))

    def test_legacy_persistence_and_isolation(self):
        legacy = Learning().update(Edit("旧词",0,"旧词","新词")).dump()
        del legacy["dialects"], legacy["dialect"], legacy["entries"][0]["dialect"]
        s = Learning.read(legacy)
        self.assertEqual(s.region.name, "蚌埠话")
        self.assertEqual(s.entries[0].dialect, "")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'profile.bin'
            data = Memory(path)
            data.update_learning("save_dialect", "", "第二方言", True, False)
            key = data.learning.dialect
            data.update_learning("learn",Edit("方言表达",0,"方言表达","标准写法",dialect=key))
            self.assertNotIn("第二方言".encode(), path.read_bytes())
            self.assertNotIn("标准写法".encode(), path.read_bytes())
            restored = Memory(path)
            self.assertEqual(restored.learning, data.learning)
            self.assertEqual(restored.plan().process("方言表达").text, "标准写法")
            restored.update_learning("select_dialect","")
            self.assertEqual(Memory(path).plan().process("方言表达").text, "方言表达")
            restored.update_learning("drop_dialect", key)
            self.assertFalse(Memory(path).learning.entries)
            self.assertEqual(path.read_bytes(), path.with_suffix(".bin.bak").read_bytes())

if __name__ == "__main__":
    unittest.main()
