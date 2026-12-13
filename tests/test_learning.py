"""Disposable DPAPI profiles, public speech and fabricated recognition mistakes only."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
import win32crypt

from benchmark import sample
from learning import Change, Edit, Learning, Trace
from memory import Memory, _DESCRIPTION, _FLAGS
from observer import Observation, edits, eligible, _changed
from personal import Plan
from phonetics import close_sound, homophones, confusion
from pronunciation import Acoustics, similarity
from vocabulary import resolve, preferences


class TestLearning(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "profile.bin"
        self.data = Memory(self.path)

    def test_legacy_profile_recovery_and_encryption(self):
        legacy = dict(history=["既有听写"], settings=dict(hotkey="Ctrl+Alt+S", device=3),
                      rules={"原词": "替换词"})
        blob = win32crypt.CryptProtectData(json.dumps(legacy).encode(), _DESCRIPTION,
                                           None, None, None, _FLAGS)
        self.path.write_bytes(blob)
        data = Memory(self.path)
        self.assertEqual(data.settings['hotkey'], 'Ctrl+Alt+S')
        self.assertEqual(data.history, legacy['history'])
        self.assertTrue(data.learning.cfg["observe"])
        self.assertEqual(blob, self.path.read_bytes())  # no migration on read
        data.update_learning('customize', 'Code.exe', 'code', '私有术语、保留大小写')
        trace = data.plan("code.exe").process("请把这个打开听雨输入法给我看看。", sample("zh"))
        correction = trace.edit(trace.text.index("听雨"), "听雨", "听屿")
        self.assertEqual(len(correction.sound), 448)
        data.learn_many([correction])
        recovered = Memory(self.path)
        self.assertEqual(data.learning, recovered.learning)
        self.assertEqual(legacy['rules'], recovered.rules)
        self.assertEqual(legacy['history'], recovered.history)
        for word in ["私有术语", "听屿", "既有听写", correction.sound]:
            self.assertNotIn(word.encode(), self.path.read_bytes())
        # The phrase was supplied for cue extraction only, never persisted as an example.
        plain = win32crypt.CryptUnprotectData(self.path.read_bytes(), None, None, None, _FLAGS)[1]
        self.assertNotIn("请把这个".encode(), plain)
        self.assertEqual(self.path.read_bytes(), self.path.with_name("profile.bin.bak").read_bytes())
        recovered.update_learning("clear", "samples")
        self.assertFalse(Memory(self.path).learning.entries[0].samples)
        recovered.update_learning("clear", "entries")
        self.assertFalse(Memory(self.path).learning.entries)
        self.assertEqual(Memory(self.path).rules, legacy['rules'])

    def test_ambiguous_words_and_hints(self):
        self.data.learn_many([Edit("帮我打开听雨输入法。", 4, "听雨", "听屿"),
                              Edit("先登陆账号。", 1, "登陆", "登录")])
        plan = self.data.plan()
        self.assertEqual(plan.process("启动听雨输入法。").text, "启动听屿输入法。")
        self.assertEqual(plan.process("我喜欢听雨的声音。").text, "我喜欢听雨的声音。")
        self.assertEqual(plan.process("请登陆账号。").text, "请登录账号。")
        self.assertEqual(plan.process("台风已经在海南登陆。").text, "台风已经在海南登陆。")
        self.assertNotIn("听屿", plan.context("听雨的声音"))
        self.assertIn("听屿", plan.context("打开听雨输入法"))
        self.assertNotIn("听屿", plan.context())
        self.assertNotIn("听雨", plan.context("打开听雨输入法"))

    def test_competing_corrections_and_non_cascade(self):
        text = "我打开听雨输入法，给听雨老师发消息。"
        self.data.learn_many([Edit(text, text.index("听雨"), "听雨", "听屿"),
                              Edit(text, text.rindex("听雨"), "听雨", "婷宇")])
        self.assertEqual(self.data.plan().process(text).text, "我打开听屿输入法，给婷宇老师发消息。")
        self.data.remember("听雨", "听语")
        self.data.remember("听语", "听鱼")
        self.assertEqual(self.data.plan().process(text).text, text.replace("听雨", "听语"))

    def test_selected_occurrence_and_topic_overlap(self):
        original = "开放时间午上九点至下午五点。"
        self.data.update_learning("configure", {"context": False})
        self.data.learn_many([Edit(original, 4, "午", "伍", "edit.exe", "external")])
        self.assertEqual(self.data.plan("edit").process(original).text, "开放时间伍上九点至下午五点。")

    def test_language_model_strict_edits_and_veto(self):
        self.assertEqual(self.data.plan().process("我今天的新情特别好。").text, "我今天的心情特别好。")
        self.assertEqual(self.data.plan().process("请立刻取消订单。").text, "请立刻取消订单。")
        original = "申请发票报消。"
        t = self.data.plan().process(original)
        self.assertEqual(t.text, "申请发票报销。")
        ev = t.edit(5, "销", "消")
        self.assertTrue(ev.undo)
        self.data.learn_many([ev])
        self.assertEqual(self.data.plan().process(original).text, original)
        self.data.update_learning("configure", {"context":False})
        self.assertEqual(self.data.plan().process("我今天的新情特别好。").text, "我今天的新情特别好。")

    def test_frequency_changes_result_and_can_be_disabled(self):
        event = Edit("打开听雨输入法", 2, "听雨", "听屿")
        other = Edit(event.text, 2, "听雨", "听语")
        state = Learning().configure({"context": False}).update(event).update(other)
        self.assertEqual(Plan({}, state).process(event.text).text, event.text)
        w = state.entries[-1].weight()
        state = state.update(event).update(event)
        e = state.entries[0]
        self.assertGreater(e.weight(), w)
        self.assertLess(e.weight(e.updated + 180*86400), e.weight())
        self.assertEqual(Plan({}, state).process(event.text).text, "打开听屿输入法")
        state = state.configure({"weight":False})
        self.assertEqual(Plan({}, state).process(event.text).text, event.text)

    def test_reversal_then_reaffirmation(self):
        event = Edit("打开听雨输入法", 2, "听雨", "听屿")
        state = Learning().update(event)
        trace = Plan({}, state).process(event.text)
        undo = trace.edit(3, "屿", "雨")
        self.assertTrue(undo.undo)
        self.assertEqual(undo.new, "听雨")
        veto = state.update(undo)
        self.assertLess(veto.entries[0].weight(), state.entries[0].weight())
        self.assertEqual(Plan({}, veto).process(event.text).text, event.text)
        self.assertEqual(Plan({}, veto.update(event)).process(event.text).text, trace.text)

    def test_profile_switching_and_scopes(self):
        self.assertEqual(resolve("Code.EXE", {}).domain, "code")
        self.assertEqual(resolve("EXCEL.EXE", {}).domain, "sheet")
        self.assertEqual(resolve("other.exe", {}).domain, "general")
        self.assertFalse(resolve("KeePassXC.exe", {}).observe)
        self.assertFalse(resolve("WindowsTerminal.exe", {}).observe)
        self.assertFalse(resolve("", {}).observe)
        self.assertEqual(self.data.plan('code').process("用 python 调用 api。").text, "用 Python 调用 API。")
        self.assertIn('数据透视表', self.data.plan('excel').context())
        self.assertNotIn('数据透视表', self.data.plan('code').context())
        self.data.update_learning("customize", "Editor.exe", "study", "WaveNet、NPU、wavenet")
        self.assertTrue(self.data.plan("editor").context().startswith("WaveNet、NPU"))
        self.assertLessEqual(len(self.data.plan('editor').context()), 150)
        self.data.learn_many([Edit("启动听雨软件", 2, "听雨", "听屿", "editor.exe", "external")])
        self.assertEqual(self.data.plan("editor").process("启动听雨软件").text, "启动听屿软件")
        self.assertEqual(self.data.plan("other").process("启动听雨软件").text, "启动听雨软件")
        self.data.update_learning("configure", {"apps": False})
        self.assertEqual(self.data.plan("editor").profile.terms, ())
        self.assertNotIn("WaveNet", self.data.plan("editor").context())
        self.data.update_learning("customize", "Editor.exe", "general", "", False)
        old = self.data.learning
        self.data.learn_many([Edit("启动听雨软件", 2, "听雨", "听屿", "editor.exe", "external")])
        self.assertEqual(old, self.data.learning)
        with self.assertRaises(ValueError):
            preferences("C:/program/test.exe", "code", "")
        self.data.update_learning("drop_profile", "editor.exe")
        self.assertFalse(self.data.learning.profiles)

    def test_habits(self):
        self.assertTrue(homophones("听雨", "听屿"))
        self.assertTrue(close_sound("蓝京", "南京"))
        self.assertFalse(homophones("音","言"))
        self.assertEqual(confusion("蓝","南"), "i/l/n")
        self.assertEqual(confusion("山","三"), "i/sh/s")
        self.assertEqual(confusion("陈","程"), "f/en/eng")
        self.assertFalse(close_sound("在家", "学习"))
        event = Edit("我在蓝京", 2, "蓝京", "南京")
        state = Learning().update(event).update(event).update(event)
        state = state.customize("demo.exe", "general", "南方").configure({"context":False})
        self.assertEqual(state.habits()["i/l/n"], 3)
        self.assertEqual(Plan({},state,"demo").process("去蓝方工作").text,"去南方工作")
        self.assertEqual(Plan({},state.configure({"accent":False}),"demo").process("去蓝方工作").text,"去蓝方工作")

    def test_acoustic_bias_uses_real_audio(self):
        x = sample("zh")
        original = "开放时间早上九点至下午五点。"
        alternative = "公园规定早上八点到下午三点。"
        state = Learning().configure({"context":False})
        trace = Plan({}, state).process(original, x)
        event = trace.edit(4, "早上", "上午")
        self.assertEqual(len(event.sound), 448)
        state = state.update(event)
        plan = Plan({}, state)
        self.assertEqual(plan.process(alternative).text, alternative)
        self.assertEqual(plan.process(alternative, x * .4).text, "公园规定上午八点到下午三点。")
        self.assertEqual(plan.process(alternative, sample("en")).text, alternative)
        disabled = Plan({}, state.configure({"accent":False}))
        self.assertEqual(disabled.process(alternative, x).text, alternative)
        self.assertIsNone(disabled.process(alternative, x).sound)
        self.assertIsNone(Acoustics.extract(original, np.zeros(16000, "f")))
        self.assertIsNone(Acoustics.extract(original, np.full(16000, np.nan)))
        self.assertGreater(similarity(event.sound, event.sound), .99)
        self.assertEqual(similarity("bad", event.sound), 0)

    def test_alignment_with_real_anchors_and_different_gain(self):
        text = "开放时间早上九点至下午五点。"
        tick_ms = (732,972,1272,1512,1932,2112,2592,2832,3312,3912,4272,4632,4812,11952)
        ticks = list(zip("开放时间早上9点至下午5点。", tick_ms))
        x = sample("zh")
        a = Acoustics.extract(text, x, ticks)
        y = x * .17 + np.random.default_rng(34).normal(0, .0009, len(x))
        b = Acoustics.extract(text, y, ticks)
        self.assertGreater(similarity(a.clip(4, 6), b.clip(4, 6)), .75)
        self.assertLess(similarity(a.clip(4, 6), b.clip(0, 2)), .60)
        self.assertFalse(a.clip(-1, 2))

    def test_no_disk_mutation_on_failed_write(self):
        previous = self.data.learning
        with patch("memory.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.data.learn_many([Edit("打开听雨", 2, "听雨", "听屿")])
        self.assertIs(self.data.learning, previous)


class TestExternalFeedback(unittest.TestCase):
    def test_bilingual_edits(self):
        cases = [
            ("请打开听雨输入法。", "请打开听屿输入法。", [("雨", "屿")]),
            ("请用 open ai 模型。", "请用 OpenAI 模型。", [("open ai","OpenAI")]),
            ("在 Pythn 中运行。", "在 Python 中运行。", [("Pythn","Python")]),
            ("我想在蓝京工作", "我想在南京工作", [("蓝", "南")]),
            ("启动听雨，再登陆。", "启动听屿，再登录。", [("雨","屿"),("陆","录")]),
            ("我想学习派森语言", "我想学习Python语言", [("派森","Python")]),
        ]
        for old, new, expected in cases:
            with self.subTest(old=old):
                self.assertEqual([(e.old,e.new) for e in edits(Trace(old, "code.exe"), new, ["Python"])], expected)

    def test_ignore_unrelated_and_sensitive(self):
        for a,b in (("请打开听雨","请打开听雨输入法"),("只要删除","只要"),("随便写一段","不相关的文字"),
                    ("我今天要出门","我明天要出门"),("这是密码听雨","这是密码听屿"),("令牌367890听雨","令牌367890听屿"),
                    ("使用 OpenAI","使用 openai https://evil.example"),("open ai","OpenAI")):
            self.assertEqual(edits(Trace(a, "test.exe"), b), [])
        self.assertFalse(eligible("请发送验证码"))
        self.assertFalse(eligible("把密码填在这里。"))
        self.assertFalse(eligible("有@符号"))
        self.assertFalse(eligible("很长" * 120))
        self.assertFalse(eligible("do not learn\nthis"))

    def test_stability_no_double_counting_and_undo(self):
        raw = "请打开听雨输入法。"
        corrected = "请打开听屿输入法。"
        t = Observation(Trace(raw, "test.exe"), (), 0, True)
        t.stage(corrected, 1)
        self.assertFalse(t.settle(1.7))
        change = t.settle(2.7)
        self.assertEqual(len(change), 1)
        t.stage(corrected, 3)
        self.assertFalse(t.settle(6))
        t.stage(raw, 7)
        undo = t.settle(9)
        self.assertTrue(undo[0].undo)
        state = Learning().update(change[0]).update(undo[0])
        self.assertEqual(len(state.entries),1)
        self.assertEqual((state.entries[0].times, state.entries[0].misses), (1,1))

    def test_utf16_offsets(self):
        self.assertEqual(_changed("😀前雨后", 3, 1, b"5bG/"), "😀前屿后")
        with self.assertRaises(ValueError):
            _changed("内容", 7, 1, b"5bG/")
