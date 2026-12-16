"""Use the current account's real Windows DPAPI with disposable data only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory import Memory


class TestMemory(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "听屿" / "memory.dat"
        self.backup = self.path.with_name("memory.dat.bak")
        self.data = Memory(self.path)

    def test_defaults_and_encryption(self):
        self.assertEqual(self.data.settings, {
            "hotkey": "Ctrl+Win", "device": -1, "auto_insert": True, "live_insert": True, "history": True,
            "model": "dual", "transparency": 52, "recordings": True, "builtin_lead": False,
        })
        self.assertEqual(self.data.context(), "")
        self.data.remember("错别词", "正确写法")
        self.data.add_history("Private dictation 9326")
        self.data.update_settings({"auto_insert": False, "device": 15, "hotkey": "Ctrl+Shift+D",
                                   "model": "qwen"})
        for path in (self.path, self.backup):
            blob = path.read_bytes()
            for private in ("Private dictation 9326", "正确写法", "错别词", "Ctrl+Shift+D"):
                self.assertNotIn(private.encode(), blob)
                self.assertNotIn(private.encode("utf-16-le"), blob)
        other = Memory(self.path)
        self.assertEqual(other.settings, self.data.settings)
        self.assertEqual(other.rules, {"错别词": "正确写法"})
        self.assertEqual(other.history, ["Private dictation 9326"])
        self.assertEqual(other.context(), "正确写法")

    def test_panel_transparency(self):
        for value, expected in ((70,70), (0,0), (111,85), (-5,0), (True,52), ("40",52)):
            self.data.update_settings({"transparency": value})
            self.assertEqual(Memory(self.path).settings["transparency"], expected)

    def test_longest_and_non_recursive(self):
        self.data.remember("听雨", "听屿")
        self.data.remember("听雨科技", "听语科技")
        self.data.remember("听屿", "听鱼")
        self.assertEqual(self.data.apply("听雨和听雨科技。听屿"), "听屿和听语科技。听鱼")
        self.data.forget("听雨科技")
        self.assertEqual(self.data.apply("听雨科技"), "听屿科技")
        self.assertEqual(Memory(self.path).apply("听雨科技"), "听屿科技")

    def test_english_boundaries_and_mixed_script(self):
        self.data.remember("ai", "AI")
        self.data.remember("open ai", "OpenAI")
        self.data.remember("音平ASR", "音频 ASR")
        self.assertEqual(
            self.data.apply("用ai开发 Open AI 和音平asr模型，mail aI AIR ai2 _ai AI_DB"),
            "用AI开发 OpenAI 和音频 ASR模型，mail AI AIR ai2 _ai AI_DB",
        )
        self.data.remember("Ai", "人工智能")
        self.assertEqual(len(self.data.rules), 3)
        self.assertEqual(self.data.apply("ai 和 AI"), "人工智能 和 人工智能")
        self.data.forget("AI")
        self.assertEqual(self.data.apply("ai"), "ai")

    def test_literal_replacements(self):
        self.data.remember("C++", "现代 C++")
        self.data.remember("A.B", r"C:\1\2")
        self.assertEqual(self.data.apply("用c++，A.B 和 AXB"), r"用现代 C++，C:\1\2 和 AXB")
        for pair in (("  ", "词"), ("原文", ""), ("不变", "不变")):
            with self.assertRaises(ValueError):
                self.data.remember(*pair)

    def test_history_limit_opt_out_and_clear(self):
        for i in range(32):
            self.data.add_history(str(i))
        self.data.add_history("  ")
        self.assertEqual(Memory(self.path).history, [str(i) for i in range(31, 1, -1)])
        self.data.clear_history()
        self.assertEqual(Memory(self.path).history, [])
        self.assertEqual(self.path.read_bytes(), self.backup.read_bytes())
        self.data.add_history("之前的文字")
        self.data.remember("爱皮", "IP")
        self.data.update_settings({"history": False})
        before = self.path.read_bytes()
        self.data.add_history("不会落盘的文字")
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(before, self.backup.read_bytes())
        other = Memory(self.path)
        self.assertFalse(other.settings["history"])
        self.assertEqual(other.history, [])
        self.assertEqual(other.rules, {"爱皮": "IP"})
        other.update_settings({"history": True})
        self.assertEqual(other.history, [])

    def test_context_recent_unique_terms_under_limit(self):
        self.data.remember("旧词", "较旧" * 70)
        self.data.remember("旧拼法", "Intel Core Ultra")
        self.data.remember("另一种拼法", "Intel Core Ultra")
        self.data.remember("有误", "OpenVINO")
        self.assertEqual(self.data.context(), "OpenVINO、Intel Core Ultra")
        self.data.remember("新词", "词" * 150)
        self.assertEqual(len(self.data.context()), 150)

    def test_recovers_invalid_primary(self):
        self.data.remember("百度云", "百度云盘")
        self.path.write_bytes(b"bad file")
        with self.assertLogs("memory", level="WARNING"):
            other = Memory(self.path)
        self.assertEqual(other.rules, self.data.rules)
        self.assertEqual(self.path.read_bytes(), self.backup.read_bytes())
        self.path.write_bytes(b"")
        self.backup.write_bytes(b"bad backup")
        with self.assertLogs("memory", level="WARNING"):
            fallback = Memory(self.path)
        self.assertEqual(fallback.rules, {})
        self.assertEqual(fallback.history, [])

    def test_failed_replace_preserves_old_state_and_removes_temp(self):
        self.data.remember("原词", "新词")
        previous = self.path.read_bytes()
        with patch("memory.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.data.remember("另一个", "写入失败")
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(self.data.rules, {"原词": "新词"})
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.backup})


if __name__ == "__main__":
    unittest.main()
