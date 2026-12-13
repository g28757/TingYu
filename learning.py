"""Personal vocabulary. Immutable snapshots are handed to ASR workers, only the GUI commits."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from functools import cached_property
import accent as adaptation
import hashlib
import math
import re
import time
import uuid

from phonetics import HAN, confusion, homophones
from pronunciation import Acoustics
import dialect as regional
import vocabulary
from reading import Book

OPTIONS = dict(context=True, weight=True, accent=True, apps=True, observe=True,
               audio="auto", voice="auto", prosody=False, punctuation=True, sentence=True)
_LIMIT = 600


def options(old):
    cfg = OPTIONS.copy()
    if isinstance(old, dict):
        cfg.update({k: old[k] for k, v in cfg.items() if type(old.get(k)) is type(v)})
    if cfg["audio"] not in ("auto", "strong", "off"):
        cfg["audio"] = "auto"
    if cfg["voice"] not in ("auto", "off", "near", "mine"):
        cfg["voice"] = "auto"
    return cfg


def digest(key):
    return hashlib.blake2s(key.encode("utf8"), digest_size=7).hexdigest()


def cues(text: str, pos: int, length: int):
    """Hashes of local cues, never the sentence around an edit. Stop at sentence boundaries."""
    chunks = re.compile(r"[，。；！？,!?\n;]")
    left = chunks.split(text[max(0, pos-24):pos].casefold())[-1].strip()
    right = chunks.split(text[pos+length:pos+length+24].casefold())[0].strip()
    result = {}
    # An exact local neighborhood can hold a veto even after a different usage is reaffirmed.
    result[digest("C" + left[-5:] + "\0" + right[:5])] = ("C", 4.8)
    for side, word in (("L", left[::-1]), ("R", right)):
        for n, value in ((1, .65), (2, 2.45), (3, 3.15), (4, 3.6)):
            if len(word) >= n:
                result[digest(side + word[:n])] = (side, value)
        for match in re.finditer("[a-z]{2,}|[\u3400-\u9fff]+", word):
            run = match[0]
            if run.isascii():
                result[digest("T" + (run[::-1] if side == "L" else run))] = ("T", 1.1)
            else:
                for i in range(len(run) - 1):
                    topic = run[i:i+2]
                    result[digest("T" + (topic[::-1] if side == "L" else topic))] = ("T", .8)
    if left and right:
        result[digest("B" + left[-1] + right[0])] = ("B", 2.2)
    if not left and not right:
        result[digest("alone")] = ("A", 2.8)
    return result


def affinity(stored, current):
    matches, topics = {}, 0.
    for tag, (side, value) in current.items():
        if tag not in stored:
            continue
        if side == "T":
            topics += value
        else:
            matches[side] = max(matches.get(side, 0.), value)
    # Two occurrences in the same sentence share almost all topic words. Require a
    # local anchor before topic overlap can provide more than a weak prior.
    topic_cap = 1.5 if max(matches.values(), default=0.) >= 2. else .85
    return min(6., sum(matches.values()) + min(topic_cap, topics))


@dataclass(frozen=True)
class Edit:
    text: str
    pos: int
    old: str
    new: str
    app: str = ""
    source: str = "manual"
    sound: str = ""
    undo: bool = False
    dialect: str = ""
    reading: str = ""

    def valid(self):
        return (0 <= self.pos and self.old == self.text[self.pos:self.pos + len(self.old)]
                and self.old.strip() and self.new.strip() and self.old != self.new
                and max(len(self.old), len(self.new)) <= 64
                and not any(ch in self.old + self.new for ch in "\r\n\0"))


@dataclass(frozen=True)
class Change:
    start: int
    before: str
    after: str
    reason: str
    dialect: str = ""


@dataclass(frozen=True)
class Trace:
    text: str
    app: str = ""
    sound: Acoustics | None = None
    changes: tuple[Change, ...] = ()
    dialect: str = ""
    known: tuple = ()

    def edit(self, pos, old, new, source="manual", scope=None, dialect=None):
        """Expand partial reversals to the actual substituted span before penalizing it."""
        if dialect is None:
            dialect = self.dialect if HAN.search(old) and HAN.search(new) else ""
        undo = False
        source_text = self.text
        for change in self.changes:
            start, stop = change.start, change.start + len(change.after)
            if pos < stop and pos + len(old) > start:
                left, right = min(pos, start), max(pos + len(old), stop)
                rendered = self.text[left:pos] + new + self.text[pos + len(old):right]
                original = self.text[left:start] + change.before + self.text[stop:right]
                if rendered == original:
                    undo = True
                    pos, old, new = left, self.text[left:right], original
                    dialect = change.dialect
                    source_text, pos = self._surroundings(left, right, old)
                    break
                if (change.dialect and change.dialect == dialect and start <= pos
                        and pos + len(old) <= stop and source == "manual"):
                    # Teach the decoder's original form when editing a proposed written form.
                    # Keep a real sentence for the cues, but never persist it.
                    reported, position = self._surroundings(start, stop, change.before)
                    sample, reading = self._capture(start, stop, dialect)
                    return Edit(reported, position, change.before, rendered,
                                self.app if scope is None else scope, source, sample, False, dialect, reading)
        clip, reading = ("","") if undo else self._capture(pos, pos + len(old), dialect)
        if not undo and self.changes:
            source_text, pos = self._surroundings(pos, pos + len(old), old)
        return Edit(source_text, pos, old, new, self.app if scope is None else scope, source, clip, undo, dialect, reading)

    def _surroundings(self, start, stop, word):
        """Compare subsequent recognition against *raw* cues, even after other rewrites."""
        left, right = self.text[:start], self.text[stop:]
        for item in reversed(self.changes):
            a, b = item.start, item.start + len(item.after)
            if b <= start:
                left = left[:a] + item.before + left[b:]
            elif a >= stop:
                right = right[:a-stop] + item.before + right[b-stop:]
        return left + word + right, len(left)

    def revised(self, pos, old, new, dialect):
        """Keep an in-memory alignment when a second selection follows the first."""
        stop = pos + len(old)
        if self.text[pos:stop] != old:
            return self
        left, right = pos, stop
        delta = len(new) - len(old)
        changes, overlaps = [], []
        for c in self.changes:
            end = c.start + len(c.after)
            if end <= pos:
                changes.append(c)
            elif c.start >= stop:
                changes.append(replace(c, start=c.start + delta))
            else:
                left, right = min(left, c.start), max(right, end)
                overlaps.append(c)
        before = self.text[left:right]
        for c in reversed(overlaps):
            a = c.start - left
            before = before[:a] + c.before + before[a + len(c.after):]
        text = self.text[:pos] + new + self.text[stop:]
        after = text[left:right+delta]
        if before != after:
            changes.append(Change(left, before, after, "手动纠错", dialect))
        return replace(self, text=text, changes=tuple(sorted(changes, key=lambda c: c.start)))

    def _capture(self, begin, end, dialect):
        if not self.sound:
            return "", ""
        if self.sound.text != self.text:
            # Map protected spellings of different lengths back to original speech.
            remap = dict()
            for op, a, b, i, j in SequenceMatcher(None, self.text, self.sound.text,
                                                   autojunk=False).get_opcodes():
                if op == "equal":
                    remap.update((a + k, i + k) for k in range(b - a + 1))
                else:
                    remap[a], remap[b] = i, j
            begin, end = remap.get(begin, -1), remap.get(end, -1)
        clip = self.sound.clip(begin, end)
        return clip, self.sound.reading(begin, end) if dialect and clip else ""


@dataclass(frozen=True)
class Entry:
    key: str
    old: str
    new: str
    app: str
    times: int = 0
    misses: int = 0
    manual: int = 0
    updated: int = 0
    contexts: dict = field(default_factory=dict)
    rejected: dict = field(default_factory=dict)
    samples: tuple = ()
    dialect: str = ""
    readings: tuple = ()

    def weight(self, now=None):
        age = max(0., ((time.time() if now is None else now) - self.updated) / 86400)
        value = (math.log2(1 + self.times) + .35 * math.log2(1 + self.manual))
        value *= .55 + .45 * 2 ** (-age / 60)
        return round(max(0., value - 1.2 * math.log2(1 + self.misses)), 3)

    def record(self, event, reject=False, accent=True):
        bucket = dict(self.rejected if reject else self.contexts)
        seen = cues(event.text, event.pos, len(event.old))
        for tag in seen:
            bucket[tag] = min(9999, 1 + bucket.get(tag, 0))
        bucket = dict(sorted(bucket.items(), key=lambda v: -v[1])[:120])
        base = replace(self, updated=int(time.time()))
        if reject:
            return replace(base, rejected=bucket, misses=self.misses + 1)
        samples = self.samples
        readings = self.readings
        if accent and event.sound and event.sound not in samples:
            readings = (*(readings or ("",) * len(samples))[-2:], event.reading) if self.dialect else ()
            samples = (*samples[-2:], event.sound)
        # A later confirmation supersedes a reversal of the same local use. Different
        # negative contexts keep their exact signatures, even when a neighbor overlaps.
        rejected = {k: v for k, v in self.rejected.items() if k not in seen}
        return replace(base, contexts=bucket, rejected=rejected, times=self.times + 1,
                       samples=samples, readings=readings,
                       manual=self.manual + int(event.source == "manual"))

    @classmethod
    def read(cls, obj):
        row = cls(**{**obj, "samples": tuple(obj.get("samples", ())),
                     "readings": tuple(obj.get("readings", ()))})
        if (not re.fullmatch("[a-f0-9]{32}", row.key)
                or not isinstance(row.dialect, str)
                or not all(isinstance(x, str) and 0 < len(x) <= 64 for x in (row.old, row.new))
                or row.old == row.new or row.app != vocabulary.executable(row.app)
                or not all(type(n) is int and n >= 0 for n in
                           (row.times, row.misses, row.manual, row.updated))
                or not all(isinstance(c, dict) and len(c) <= 120
                           and all(type(v) is int and v > 0 for v in c.values())
                           for c in (row.contexts, row.rejected))
                or (row.readings and (not row.dialect or len(row.readings) != len(row.samples)
                        or not all(isinstance(k, str) and (not k or re.fullmatch("[a-f0-9]{16}", k))
                                   for k in row.readings)))
                or len(row.samples) > 3 or not all(isinstance(s, str) and len(s) == 448 for s in row.samples)):
            raise ValueError("学习数据格式错误")
        return row


@dataclass(frozen=True)
class Learning:
    cfg: dict = field(default_factory=lambda: OPTIONS.copy())
    profiles: dict = field(default_factory=dict)
    entries: tuple[Entry, ...] = ()
    dialects: dict = field(default_factory=regional.initial)
    dialect: str = regional.DEFAULT
    book: Book = field(default_factory=Book)
    reviews: tuple = ()

    def dump(self):
        return {"options": self.cfg, "profiles": self.profiles,
                "dialects": {key: vars(p) for key, p in self.dialects.items()}, "dialect": self.dialect,
                "entries": [vars(e) for e in self.entries], "reading": self.book.dump(),
                "verified":[vars(row) for row in self.reviews]}

    @classmethod
    def read(cls, data):
        profiles = {}
        for name, item in data.get("profiles", {}).items():
            key, spec = vocabulary.preferences(name, item["domain"], "\n".join(item["words"]),
                                                item.get("observe", True))
            profiles[key] = spec
        items = tuple(Entry.read(item) for item in data.get("entries", []))
        registered, active = regional.read(data)
        if any(e.dialect and e.dialect not in registered for e in items):
            raise ValueError("方言档案不存在")
        return cls(options(data.get("options")), profiles, items[:_LIMIT], registered, active,
                   Book.read(data.get("reading")),adaptation.records(data.get("verified")))

    @cached_property
    def head(self):
        if self.cfg["accent"] and (self.reviews or any(s.samples for s in self.book.lessons)):
            return adaptation.Head(self.book,self.reviews)
        return None

    def trained(self,uid):
        return sum(item.uid==uid for item in self.reviews)

    def confirm_recording(self,item):
        if not self.cfg["accent"]:
            raise ValueError("请先启用发音学习。")
        checked = adaptation.Review.read(vars(item))
        # A repeated confirmation (even on the other track) must not
        # artificially boost the weight of the same utterance.
        remaining = [x for x in self.reviews if x.uid!=checked.uid or
                     x.start>=checked.end or x.end<=checked.start]
        return replace(self,reviews=(checked,*remaining[:adaptation.MAX_REVIEW-1]))

    def untrain(self,uid):
        return replace(self,reviews=tuple(item for item in self.reviews if item.uid!=uid))

    def read_aloud(self, observation):
        return replace(self, book=self.book.remember(observation, self.cfg["accent"]))

    def add_card(self, card):
        return replace(self, book=self.book.add(card))

    def remove_card(self, word):
        return replace(self, book=self.book.forget(word, drop=True))

    @property
    def region(self):
        return self.dialects.get(self.dialect)

    def select_dialect(self, key):
        if key and key not in self.dialects:
            raise ValueError("请重新选择方言")
        return replace(self, dialect=key)

    def save_dialect(self, key, name, written=True, bengbu=False):
        profile = regional.Profile(name.strip(), written, bengbu)
        if any(k != key and p.name.casefold() == profile.name.casefold() for k, p in self.dialects.items()):
            raise ValueError("已有同名方言，请换一个名称")
        if key:
            if key not in self.dialects:
                raise ValueError("方言档案已删除")
        else:
            if len(self.dialects) >= regional.MAX_PROFILES:
                raise ValueError("最多可添加 16 个方言档案")
            key = uuid.uuid4().hex
        return replace(self, dialects={**self.dialects, key: profile}, dialect=key)

    def drop_dialect(self, key):
        if not key or key not in self.dialects:
            raise ValueError("请选择要删除的方言")
        return replace(self, dialects={k: v for k, v in self.dialects.items() if k != key},
                       dialect="" if self.dialect == key else self.dialect,
                       entries=tuple(e for e in self.entries if e.dialect != key))

    def dialect_patterns(self, app=""):
        if not self.dialect or not self.cfg["accent"]:
            return []
        return regional.patterns(e for e in self.entries
                                 if e.dialect == self.dialect and (not e.app or e.app == app))

    def profile(self, name):
        return vocabulary.resolve(name, self.profiles, self.cfg["apps"])

    def configure(self, cfg):
        return replace(self, cfg=options({**self.cfg, **cfg}))

    def customize(self, app, domain, words, observe=True):
        key, value = vocabulary.preferences(app, domain, words, observe)
        return replace(self, profiles={**self.profiles, key: value})

    def drop_profile(self, app):
        return replace(self, profiles={k: v for k, v in self.profiles.items() if k != app})

    def update(self, event: Edit):
        if not event.valid() or event.app != vocabulary.executable(event.app):
            raise ValueError("请在同一行选择错词，并填写不同的正确写法（最多 64 字）")
        if event.dialect and event.dialect not in self.dialects:
            if event.source == "external":
                return self
            raise ValueError("原方言档案已删除，请重新选择")
        if event.source == "external" and (not self.cfg["observe"] or not self.profile(event.app).observe
                                            or (event.dialect and event.dialect != self.dialect)):
            return self
        old, new = (event.new, event.old) if event.undo else (event.old, event.new)
        same = [e for e in self.entries if e.dialect == event.dialect
                and e.old.casefold() == old.casefold() and e.new == new]
        match = next((e for e in same if e.app == event.app), None)
        if not match and event.undo and event.app:
            match = next((e for e in same if not e.app), None)
        if not match:
            match = Entry(uuid.uuid4().hex, old, new, event.app, dialect=event.dialect)
        # External edits can teach text preferences. They are not an explicit
        # confirmation of the recorded speech or its alignment.
        row = match.record(event, reject=event.undo, accent=self.cfg["accent"] and event.source!="external")
        others = [e for e in self.entries if e.key != row.key]
        # Explicitly correcting a previous correction is evidence against its inverse.
        if not event.undo:
            for i, e in enumerate(others):
                if (e.dialect == event.dialect and e.app == event.app
                        and e.old == event.new and e.new == event.old):
                    others[i] = e.record(event, reject=True)
        return replace(self, entries=(row, *others[:_LIMIT - 1]))

    def forget(self, key):
        if key.startswith("reading/"):
            return replace(self, book=self.book.forget(key[8:]))
        return replace(self, entries=tuple(e for e in self.entries if e.key != key))

    def clear(self, kind):
        if kind == "samples":
            return replace(self, entries=tuple(replace(e, samples=(), readings=()) for e in self.entries),
                           book=self.book.clear(samples_only=True),reviews=())
        if kind=="reviews":
            return replace(self,reviews=())
        if kind == "entries":
            return replace(self, entries=(), book=self.book.clear(),reviews=())
        raise ValueError("未知的清除选项")

    def habits(self, app=None):
        counts = Counter()
        if self.cfg["accent"]:
            for e in self.entries:
                if e.dialect or (app is not None and e.app and e.app != app):
                    continue
                if len(e.old) == len(e.new):
                    for x, y in zip(e.old, e.new):
                        key = confusion(x, y)
                        if key:
                            counts[key] += max(0, e.times - e.misses)
            # Require agreement across distinct words before extrapolating to other terms.
            votes = Counter()
            for row in self.book.lessons:
                if not row.samples:
                    continue
                patterns = {confusion(x, y) for v in row.variants if len(v.heard) == len(row.word)
                            for x, y in zip(v.heard, row.word) if x != y}
                votes.update(patterns - {None})
            counts.update({k: n for k, n in votes.items() if n >= 2})
        return {key: n for key, n in counts.items() if n}
