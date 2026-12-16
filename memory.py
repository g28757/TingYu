"""User-local correction rules, history and settings for the desktop session."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import string
import tempfile
from collections.abc import Iterable

import pywintypes
import win32crypt
from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN
from learning import Learning


DEFAULT_TRANSPARENCY = 52
MAX_TRANSPARENCY = 85
_DEFAULTS = {"hotkey": "Ctrl+Win", "device": -1, "builtin_lead": False,
             "auto_insert": True, "live_insert": True, "history": True, "recordings": True,
             "model": "dual", "transparency": DEFAULT_TRANSPARENCY}
_DESCRIPTION = "TingYu preferences v1"
_FLAGS = CRYPTPROTECT_UI_FORBIDDEN  # DPAPI current user, no prompt, no machine scope.
_WORD = string.ascii_letters + string.digits + "_"
_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_LOG = logging.getLogger(__name__)


def _atomic_write(path: Path, encrypted: bytes | Iterable[bytes]) -> None:
    # Only encrypted data ever reaches the temporary file.
    file = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".ty-", delete=False)
    temp = Path(file.name)
    try:
        with file:
            if isinstance(encrypted, bytes):
                file.write(encrypted)
            else:
                file.writelines(encrypted)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _settings(values: dict) -> dict:
    if not isinstance(values, dict):
        raise ValueError("设置格式错误")
    result = _DEFAULTS.copy()
    for key, default in _DEFAULTS.items():
        value = values.get(key, default)
        if type(value) is type(default):
            result[key] = value
    if not result["hotkey"].strip():
        result["hotkey"] = _DEFAULTS["hotkey"]
    result["transparency"] = min(MAX_TRANSPARENCY, max(0, result["transparency"]))
    # A number from the old profile is migrated once by the desktop client.
    # New explicit choices use an opaque Windows endpoint ID encrypted by DPAPI.
    endpoint = values.get("device")
    if isinstance(endpoint, str) and endpoint.startswith("wasapi:") and 7 < len(endpoint) <= 1024:
        result["device"] = endpoint
    elif result["device"] < -1:
        result["device"] = -1
    return result


def _decode(encrypted: bytes) -> tuple[dict, list[str], list[str], dict[str, str], Learning]:
    description, plain = win32crypt.CryptUnprotectData(encrypted, None, None, None, _FLAGS)
    if description != _DESCRIPTION:
        raise ValueError("文件版本不受支持")
    data = json.loads(plain)
    settings, history, rules = data["settings"], data["history"], data["rules"]
    if not isinstance(history, list) or not all(isinstance(item, str) for item in history):
        raise ValueError("听写记录格式错误")
    if not isinstance(rules, dict) or any(
        not key.strip() or not isinstance(value, str) or not value.strip()
        for key, value in rules.items()
    ):
        raise ValueError("纠错词典格式错误")
    settings = _settings(settings)
    history = history[:30] if settings["history"] else []
    ids = data.get("history_ids", [])
    if not isinstance(ids, list) or len(ids) != len(history) or not all(isinstance(i, str) for i in ids):
        ids = [""] * len(history)
    return settings, history, ids, rules, Learning.read(data.get("learning", {}))


def _literal(key: str) -> str:
    # ASCII boundaries let us match "AI" in "用AI写作", but keep "mail" intact.
    before = r"(?<!\w)" if key[0] in _WORD else ""
    after = r"(?!\w)" if key[-1] in _WORD else ""
    return before + re.escape(key) + after


class Memory:
    """Owned by the GUI thread. A write is committed only after atomic replacement."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._backup = self.path.with_name(self.path.name + ".bak")
        self.settings = _DEFAULTS.copy()
        self.history: list[str] = []
        self.history_ids: list[str] = []
        self.rules: dict[str, str] = {}
        self.learning = Learning()
        self._pattern = None
        self._replacements = {}
        for source in (self.path, self._backup):
            try:
                blob = source.read_bytes()
                self.settings, self.history, self.history_ids, self.rules, self.learning = _decode(blob)
            except FileNotFoundError:
                continue
            except (pywintypes.error, OSError, ValueError, TypeError, KeyError, RecursionError):
                _LOG.warning("无法读取听写数据文件 %s", source.name)
                continue
            if source == self._backup:
                try:
                    _atomic_write(self.path, blob)
                except OSError:
                    _LOG.warning("已加载加密备份，但暂时无法修复主文件")
            break

    def _commit(self, *, settings=None, history=None, history_ids=None, rules=None, learning=None) -> None:
        settings = self.settings if settings is None else settings
        history = self.history if history is None else history
        if history_ids is None:
            history_ids = self.history_ids if history else []
        rules = self.rules if rules is None else rules
        learning = self.learning if learning is None else learning
        state = {"settings": settings, "history": history, "history_ids": history_ids,
                 "rules": rules, "learning": learning.dump()}
        plain = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        protected = win32crypt.CryptProtectData(plain, _DESCRIPTION, None, None, None, _FLAGS)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.path, protected)
        if rules is not self.rules:
            self._pattern, self._replacements = None, {}
        self.settings, self.history, self.rules = settings, history, rules
        self.history_ids = history_ids
        self.learning = learning
        # Keep a mirrored copy, never a previous revision with deleted dictations.
        try:
            _atomic_write(self._backup, protected)
        except OSError:
            self._backup.unlink(missing_ok=True)
            _LOG.warning("无法更新加密备份，主文件已保存")

    def update_settings(self, settings: dict) -> None:
        merged = _settings({**self.settings, **settings})
        if merged != self.settings:
            self._commit(settings=merged, history=self.history if merged["history"] else [])

    def add_history(self, text: str, recording_id="") -> None:
        if self.settings["history"] and text.strip():
            self._commit(history=[text, *self.history[:29]], history_ids=[recording_id, *self.history_ids[:29]])

    def clear_history(self) -> None:
        self._commit(history=[])

    def update_learning(self, operation, *args):
        methods = {"configure": self.learning.configure, "customize": self.learning.customize,
                   "confirm_recording": self.learning.confirm_recording, "untrain": self.learning.untrain,
                   "save_dialect": self.learning.save_dialect, "select_dialect": self.learning.select_dialect,
                   "drop_dialect": self.learning.drop_dialect,
                   "read_aloud": self.learning.read_aloud, "add_card": self.learning.add_card,
                   "remove_card": self.learning.remove_card,
                   "drop_profile": self.learning.drop_profile, "forget": self.learning.forget,
                   "clear": self.learning.clear, "learn": self.learning.update}
        result = methods[operation](*args)
        if result != self.learning:
            self._commit(learning=result)

    def learn_many(self, edits):
        result = self.learning
        for edit in edits:
            result = result.update(edit)
        if result != self.learning:
            self._commit(learning=result)

    def plan(self, application=""):
        from personal import Plan
        return Plan(self.rules, self.learning, application)

    def remember(self, wrong: str, right: str) -> None:
        wrong, right = wrong.strip(), right.strip()
        if not wrong or not right or wrong == right:
            raise ValueError("请填写不同的识别结果和正确写法")
        rules = self._without(wrong)
        rules[wrong] = right
        self._commit(rules=rules)

    def _without(self, wrong: str) -> dict[str, str]:
        normalized = wrong.strip().translate(_LOWER)
        return {k: v for k, v in self.rules.items() if k.translate(_LOWER) != normalized}

    def forget(self, wrong: str) -> None:
        rules = self._without(wrong)
        if len(rules) != len(self.rules):
            self._commit(rules=rules)

    def apply(self, text: str) -> str:
        if not self.rules or not text:
            return text
        if self._pattern is None:
            keys = sorted(self.rules, key=len, reverse=True)
            self._pattern = re.compile("|".join(map(_literal, keys)), re.ASCII | re.IGNORECASE)
            self._replacements = {k.translate(_LOWER): v for k, v in self.rules.items()}
        # One left-to-right pass on the original string. Literal replacements cannot cascade.
        return self._pattern.sub(lambda match: self._replacements[match[0].translate(_LOWER)], text)

    def context(self) -> str:
        """Recent, distinct spellings for the recognizer. Exclude incorrect terms and history."""
        terms = []
        remaining = 150
        for value in reversed(self.rules.values()):
            word = " ".join(value.split())
            if word in terms:
                continue
            cost = len(word) + bool(terms)
            if cost <= remaining:
                terms.append(word)
                remaining -= cost
            if remaining <= 1:
                break
        return "、".join(terms)
