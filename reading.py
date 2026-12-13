"""Confirmed reading samples. No raw utterance, exercise sentence or PCM goes into a template."""
from __future__ import annotations

import base64
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import re

from phonetics import close_sound, HAN, homophones, primary
from pronunciation import similarity
from reading_material import Card, CARDS, CUSTOM, HANZI, MAX_CUSTOM, make_card, folded

_LIMIT = len(CARDS) + MAX_CUSTOM
_MAX_SAMPLES = 5
_MAX_ALIASES = 4


def _mapped(text):
    units, offsets = [], []
    for i, c in enumerate(text):
        s = folded(c)
        units.append(s)
        offsets.extend([i] * len(s))
    return "".join(units), offsets


def _token(text, start, end):
    # Do not teach a substring of an identifier, C++ as C, or a word spanning a pause.
    if not 0 <= start < end <= len(text):
        return False
    isid = lambda c: c.isascii() and (c.isalnum() or c in "_+#")
    return not ((start and isid(text[start - 1]) and isid(text[start]))
                or (end < len(text) and isid(text[end - 1]) and isid(text[end]))
                or re.search(r"[!?。，、；：！？,;:\n/\\]", text[start:end]))


def _ratio(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def target_hit(text, word):
    """Exact target spelling, including word boundaries, capitalization and internal spaces."""
    return any(_token(text, m.start(), m.end()) for m in re.finditer(re.escape(word), text))


def check_sentence(card, raw):
    """Count comparable sentences, without requiring the tested word to be right."""
    other = folded(card.check.replace(card.word, ""))
    speech = folded(raw)
    if not speech or not other or len(speech) > 2 * len(folded(card.check)) + 4:
        return False
    common = SequenceMatcher(None, other, speech, autojunk=False).get_matching_blocks()
    return sum(x.size for x in common) >= .62 * len(other)


def _plausible(actual, target, isolated):
    old, new = folded(actual), folded(target)
    if old == new:
        return True
    if len(new) == 1 and HAN.fullmatch(new):
        return len(old) == 1 and close_sound(old, new)
    if not 2 <= len(old) <= 24 or len(actual) > 24 or len(old) > max(6, len(new) * 2):
        return False
    if old in new or new in old:
        return False  # e.g. Pythonista and GitHub are distinct identifiers
    if HAN.fullmatch(old) and HAN.fullmatch(new):
        return close_sound(old, new)
    # Cross-script transliterations require the sentence's anchors and explicit review.
    if bool(HAN.search(old)) != bool(HAN.search(new)):
        return not isolated and len(old) <= 10
    return _ratio(old, new) >= (.66 if isolated else .56)


def align(card, isolated, raw):
    """Find the actual audio span for one target. Reject omissions and poorly anchored readings."""
    if len(raw) > 160:
        return None
    actual, offsets = _mapped(raw)
    wanted = folded(card.word)
    if not actual:
        return None
    if isolated:
        a, b = 0, len(actual)
    else:
        left, right = map(folded, card.example.split(card.word, 1))
        if actual.count(wanted) == 1:
            i = actual.index(wanted)
            j = i + len(wanted)
            if (_ratio(left, actual[:i]) >= .68 and _ratio(right, actual[j:]) >= .68
                    and _token(raw, offsets[i], offsets[j-1] + 1)):
                return offsets[i], offsets[j-1] + 1
        # Map the two context boundaries independently. Never expand an omitted word
        # to include its neighbors or borrow syllables from a second occurrence.
        if len(actual) > 2 * (len(left) + len(wanted) + len(right)) + 4:
            return None
        def boundary(prefix, sequence):
            if not prefix:
                return 0
            matches = SequenceMatcher(None, prefix, sequence, autojunk=False).get_matching_blocks()[:-1]
            if not matches or sum(m.size for m in matches) < .67 * len(prefix):
                return None
            last = matches[-1]
            if last.a + last.size != len(prefix):
                return None
            return last.b + last.size

        a = boundary(left, actual)
        remainder = boundary(right[::-1], actual[::-1])
        if a is None or remainder is None:
            return None
        b = len(actual) - remainder
        if (a >= b or _ratio(left, actual[:a]) < .70 or _ratio(right, actual[b:]) < .70
                or actual.count(wanted) > 1):
            return None
        if actual[a:b] != wanted and len(left) + len(right) < 3:
            return None
    start, end = offsets[a], offsets[b - 1] + 1
    if _token(raw, start, end) and _plausible(raw[start:end], card.word, isolated):
        return start, end
    return None


@dataclass(frozen=True)
class Observation:
    """A short-lived proposal. Only the confirmation button may commit this."""
    word: str
    heard: str
    isolated: bool
    sample: str
    tags: tuple
    links: tuple = ()
    custom: bool = False

    @property
    def different(self):
        return folded(self.word) != folded(self.heard)


def _linked(voice, start, end):
    """Capture coarticulation on either side without keeping the sentence or crossing a pause."""
    from learning import digest
    text = voice.text
    previous = next((s for s in reversed(voice.spans) if s[1] <= start), None)
    following = next((s for s in voice.spans if s[0] >= end), None)
    for side, nearby in (("L",previous),("R",following)):
        if not nearby:
            continue
        a, b = nearby[:2]
        gap = text[b:start] if side == "L" else text[end:a]
        if gap.strip() or len(gap)>2 or b-a>7:
            continue
        clip = voice.clip(min(a,start), max(b,end))
        if clip:
            yield digest(side + folded(text[a:b])), clip


def observe(card, isolated, raw, traces):
    from learning import cues
    from stream import join_parts

    span = align(card, isolated, raw)
    if not span or not traces or join_parts(t.text for t in traces) != raw:
        return None
    start, end = span
    consumed = 0
    for trace in traces:
        pos = raw.find(trace.text, consumed)
        if pos < 0:
            return None
        consumed = pos + len(trace.text)
        if not pos <= start < end <= consumed:
            continue
        clip, links = "", ()
        if trace.sound is not None and trace.sound.text == trace.text:
            clip = trace.sound.clip(start - pos, end - pos)
            if clip and not isolated:
                links = tuple(_linked(trace.sound, start-pos, end-pos))
        # Standalone repetitions must not provide evidence of sentence-level meaning.
        tags = () if isolated else tuple(cues(raw, start, end-start))
        return Observation(card.word, raw[start:end], isolated, clip, tags, links, card.group == CUSTOM)
    return None


def _merge(tags, previous=()):
    return tuple(dict.fromkeys((*tags, *previous)))[:96]


@dataclass(frozen=True)
class Variant:
    heard: str
    count: int
    tags: tuple


@dataclass(frozen=True)
class Lesson:
    word: str
    singles: int = 0
    sentences: int = 0
    review: bool = False
    tags: tuple = ()
    samples: tuple = ()
    variants: tuple[Variant, ...] = ()
    links: tuple = ()

    @property
    def count(self):
        return self.singles + self.sentences

    def learn(self, obs, accent):
        samples, variants = self.samples, self.variants
        links = self.links
        if accent and obs.sample and obs.sample not in samples:
            samples = (*samples[1-_MAX_SAMPLES:], obs.sample)
        if accent and obs.sample and obs.links:
            links = tuple(dict.fromkeys((*obs.links, *links)))[:_MAX_SAMPLES*2]
        if obs.different:
            key = folded(obs.heard)
            prev = next((v for v in variants if folded(v.heard) == key), Variant(obs.heard, 0, ()))
            heard = Variant(obs.heard, prev.count + 1, _merge(obs.tags, prev.tags))
            variants = (heard, *[v for v in variants if folded(v.heard) != key][:_MAX_ALIASES - 1])
        return replace(self, samples=samples, variants=variants, links=links, review=obs.heard != obs.word,
                       singles=self.singles + int(obs.isolated), sentences=self.sentences + int(not obs.isolated),
                       tags=_merge(obs.tags, self.tags))

    @classmethod
    def read(cls, record):
        def tags(seq):
            if not isinstance(seq, (list, tuple)) or len(seq) > 96 or not all(
                    re.fullmatch("[a-f0-9]{14}", key) for key in seq):
                raise ValueError("朗读上下文无效")
            return tuple(seq)

        variants = tuple(Variant(v["heard"], v["count"], tags(v["tags"])) for v in record["variants"])
        word = record["word"]
        samples = tuple(record["samples"])
        links = tuple((k,s) for k,s in record.get("links", ()))
        counts = [record["singles"], record["sentences"], *(v.count for v in variants)]
        if (type(record["review"]) is not bool or not all(type(n) is int and n >= 0 for n in counts)
                or sum(counts[:2]) < max(1, sum(counts[2:])) or len(variants) > _MAX_ALIASES
                or any(not v.count or not _plausible(v.heard, word, False) or not v.heard.isprintable()
                       or folded(v.heard) == folded(word) for v in variants)
                or len(samples) > _MAX_SAMPLES or len(links) > 2*_MAX_SAMPLES or (links and not samples)
                or not all(re.fullmatch("[a-f0-9]{14}", k) for k,_ in links)
                or not all(isinstance(s, str) and len(s) == 448 and len(base64.b64decode(s, validate=True)) == 336
                           for s in (*samples, *(s for _,s in links)))):
            raise ValueError("朗读记录无效")
        return cls(word, counts[0], counts[1], record["review"], tags(record["tags"]), samples, variants, links)


@dataclass(frozen=True)
class Book:
    lessons: tuple[Lesson, ...] = ()
    custom: tuple[Card, ...] = ()
    last: str = ""
    mode: str = "sentence"
    last_custom: bool = False

    def dump(self):
        return dict(lessons=[{**vars(row), "variants": [vars(v) for v in row.variants]} for row in self.lessons],
                    custom=[[c.word, c.example, c.check] for c in self.custom], last=self.last, mode=self.mode,
                    last_custom=self.last_custom)

    @classmethod
    def read(cls, data):
        # An invalid practice record cannot prevent access to an existing dictation profile.
        if not isinstance(data, dict):
            return cls()
        book = cls()
        custom = data.get("custom")
        for item in custom[:MAX_CUSTOM] if isinstance(custom, list) else ():
            try:
                if isinstance(item, (tuple, list)) and len(item) == 3:
                    book = book.add(make_card(*item))
            except (AttributeError, TypeError, ValueError):
                continue
        cards = {c.word for c in book.cards}
        lessons = {}
        records = data.get("lessons")
        if isinstance(records, list):
            for record in records[:_LIMIT]:
                try:
                    if record["word"] in cards:
                        row = Lesson.read(record)
                        lessons[row.word] = row
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue
        last = data.get("last")
        mode = "word" if data.get("mode") == "word" else "sentence"
        return cls(tuple(lessons.values()), book.custom, last if isinstance(last, str) and last in cards else "", mode,
                   data.get("last_custom") is True and any(c.word == last for c in book.custom))

    @property
    def cards(self):
        return CARDS + self.custom

    def get(self, word):
        return next((row for row in self.lessons if row.word == word), Lesson(word))

    def add(self, card):
        if card != make_card(card.word, card.example, card.check):
            raise ValueError("请检查练习内容")
        if len(self.custom) >= MAX_CUSTOM:
            raise ValueError(f"最多可添加 {MAX_CUSTOM} 个练习，请先移除一条。")
        for c in self.cards:
            if folded(card.word) != folded(c.word):
                continue
            if c.word != card.word:
                raise ValueError(f"请沿用已有写法「{c.word}」。")
            if c.group == CUSTOM:
                raise ValueError("已经添加过这个词，可以在「我的练习」里找到它。")
            if folded(card.example) == folded(c.check) or folded(card.check) == folded(c.example):
                raise ValueError("请把练习句和这个词的验证句分开，换一种说法。")
        return replace(self, custom=(*self.custom, card), last=card.word, last_custom=True, mode="sentence")

    def remember(self, obs, accent):
        if (not any(c.word == obs.word for c in self.cards)
                or not _plausible(obs.heard, obs.word, obs.isolated)):
            raise ValueError("练习内容已更改，请再读一次。")
        row = self.get(obs.word).learn(obs, accent)
        return replace(self, lessons=(row, *(x for x in self.lessons if x.word != row.word)),
                       last=obs.word, last_custom=obs.custom, mode="word" if obs.isolated else "sentence")

    def forget(self, word, drop=False):
        shared = drop and any(c.word == word for c in CARDS)
        return replace(self, lessons=tuple(r for r in self.lessons if shared or r.word != word),
                       custom=tuple(c for c in self.custom if not (drop and c.word == word)),
                       last="" if self.last == word else self.last, last_custom=self.last != word and self.last_custom)

    def clear(self, samples_only=False):
        if samples_only:
            return replace(self, lessons=tuple(replace(r, samples=(), links=()) for r in self.lessons))
        return Book(custom=self.custom)


# Domain evidence is intentionally independent of all held-out sentences.
_TECH = re.compile(
    r"模型|推理|显卡|训练|微调|向量|智能体|语音识别|本地部署|开源|大语言|数据库|服务器|前端|后端|"
    r"开发|编程|编译|代码|接口|脚本|程序|软件|硬件|插件|运行|安装|部署|版本|环境变量|网络|浏览器|"
    r"操作系统|内存|处理器|占用率|机器人|算法|函数|命令行|工具|应用|容器|集群|文件|数据|文档|调试|"
    r"终端|驱动|升级|更新|配置|依赖|线程|异常|故障|排查|测试|构建|崩溃|日志|运行时|打包|渲染|"
    r"音频|采样|噪声|降噪|声纹|麦克风|字幕|转写|听写|语料|中文输入|文本|提示词|问答|对话框|"
    r"(?<!\w)(?:ai|gpu|cpu|api|llm|ide|windows|python|linux|sql)(?!\w)", re.I | re.ASCII)
_TECH_WORDS = frozenset(c.word for c in CARDS if c.group not in (HANZI, "日常表达", "中文易混音", "蚌埠与出行"))
_ENGLISH = re.compile(r"[a-zA-Z]")
# Common English words require additional evidence even when the spelling differs only in case.
_ORDINARY = {"word", "rust", "windows", "excel", "token", "react", "go", "swift", "java", "code", "claude"}
_LATIN = re.compile(r"(?<![\w.@/\\-])[a-zA-Z]{4,20}(?![\w@/\\-]|\.[a-zA-Z0-9])", re.ASCII)


def _neighbor(a, b):
    """One internal letter difference, never an extension or truncation of an identifier."""
    if abs(len(a)-len(b)) > 1 or a in b or b in a:
        return False
    if len(a) == len(b):
        return sum(x != y for x,y in zip(a,b)) == 1
    short, long = sorted((a,b),key=len)
    mismatch = next((i for i, (x,y) in enumerate(zip(short,long)) if x != y), len(short))
    return short[mismatch:] == long[mismatch+1:]


@dataclass(frozen=True)
class Candidate:
    start: int
    old: str
    row: Lesson
    kind: str
    variant: Variant | None = None

    @property
    def new(self):
        return self.row.word

    @property
    def end(self):
        return self.start + len(self.old)

    def evidence(self, text):
        from learning import affinity, cues
        near = cues(text, self.start, len(self.old))
        positive = affinity(self.variant.tags if self.variant else self.row.tags, near)
        before = text[max(0, self.start-26):self.start]
        after = text[self.end:self.end+26]
        tech = self.new in _TECH_WORDS and bool(_TECH.search(before + " " + after))
        return positive, tech

    def hint(self, draft):
        # No blind vocabulary dump or prompts for uncertain phonetic alternatives.
        if len(self.new) == 1 or self.kind == "sound" or homophones(self.old, self.new):
            return False
        plus, tech = self.evidence(draft)
        if self.kind == "form":
            return tech or plus >= 2. or folded(self.new) not in _ORDINARY
        return plus >= 2.8 or bool(tech and self.variant.count >= 2)

    def score(self, text, meaning, voice, clips, weighted, head=None):
        plus, tech = self.evidence(text)
        if self.kind == "form":
            if folded(self.new) in _ORDINARY and not tech and plus < 2.:
                return 0.
            return 4.3
        quality = 0.
        if voice is not None and self.row.samples:
            span = self.start, self.end
            if span not in clips:
                clips[span] = voice.clip(*span)
            if clips[span]:
                quality = max(similarity(clips[span], s) for s in self.row.samples)
                if head is not None and quality >= .48:
                    # A classifier trained on the user's confirmed labels can
                    # strengthen a close match. Meaning checks below still apply.
                    quality = min(1., quality + .13*head.evidence(self.new,clips[span]))
                # The surrounding syllable can help with a clipped boundary. It may not
                # substitute for evidence from the target sound itself.
                if .40 <= quality < .78 and self.row.links:
                    if ("links",span) not in clips:
                        clips["links",span] = dict(_linked(voice, *span))
                    local = clips["links",span]
                    linked = max((similarity(local[k], s) for k,s in self.row.links if k in local), default=0.)
                    quality = max(quality, min(.96*linked, quality+.14))
        count = (self.variant.count if self.variant else self.row.count) if weighted else 1
        if len(self.new) == 1:
            # An isolated character must never become a global replacement.
            if quality < .62 or meaning < 2. or plus < 2.7:
                return 0.
        chinese = HAN.fullmatch(self.old) and HAN.fullmatch(self.new)
        # A distinctive compound can retain three or more correct characters and
        # vary at one homophone. Require both a strong recording and domain cues.
        compound = (chinese and tech and quality >= .76 and meaning > -1. and len(self.new) >= 4
                    and homophones(self.old, self.new)
                    and sum(a != b for a,b in zip(self.old,self.new)) == 1)
        if self.kind == "sound":
            # A correctly read sample permits a new spelling of the same syllables only
            # with corroborating speech AND linguistic evidence.
            linked = tech and quality >= .72 and _ENGLISH.search(self.new)
            if quality < .63 or (meaning < 2. and plus < 3.5 and not linked and not compound):
                return 0.
        if meaning <= -2. and plus < 4.5:
            return 0.
        if chinese:
            # Same sounds cannot determine which written meaning the speaker intended.
            if meaning < 2. and plus < 2.7 and not compound:
                return 0.
            if homophones(self.old, self.new) and meaning <= -1. and plus < 4.5:
                return 0.
        elif plus < 2.4:
            # A name such as "Queen" must not become a model name in ordinary conversation.
            if not tech or (quality < .56 and count < 2):
                return 0.
        return 3.1 + min(1.1, .2 * plus) + min(.65, max(0., quality-.45)*2.) + min(.45, .12*(count-1))


class Index:
    """Bounded, per-plan lookup. Exact spellings and learned aliases precede weaker hypotheses."""
    def __init__(self, book, accent):
        self.rows = []
        self.syllables = {}
        self.latin = {}
        self.sizes = set()
        for row in book.lessons:
            self.rows.append((folded(row.word), row, None))
            for v in row.variants:
                self.rows.append((folded(v.heard), row, v))
            if not accent or not row.samples:
                continue
            if re.fullmatch("[a-zA-Z]{5,19}", row.word):
                self.latin.setdefault(row.word[0].lower(), []).append(row)
            for word in (row.word, *(v.heard for v in row.variants)):
                if 1 <= len(word) <= 8 and HAN.fullmatch(word) and (len(word) > 1 or row.tags):
                    key = tuple(primary(word, j) for j in range(len(word)))
                    self.sizes.add(len(key))
                    self.syllables.setdefault(key, []).append(row)

    def find(self, text, *, hints=False):
        if not self.rows or not text:
            return []
        plain, offsets = _mapped(text[:600])
        seen = set()
        found = []
        for key, row, variant in self.rows:
            at = plain.find(key)
            while at != -1:
                start, end = offsets[at], offsets[at+len(key)-1]+1
                actual = text[start:end]
                at = plain.find(key, at+len(key))
                lid = (start, end, row.word)
                if (lid in seen or actual == row.word or not _token(text, start, end)
                        or (variant is None and not _ENGLISH.search(row.word))
                        or len(actual) > 28):
                    continue
                if _ENGLISH.search(actual) and (
                        (start and text[start-1] in "@/\\.")
                        or (end < len(text) and text[end] in "@/\\")
                        or re.match(r"\.[a-zA-Z0-9_]", text[end:])):
                    continue
                candidate = Candidate(start, actual, row, "alias" if variant else "form", variant)
                if len(row.word) == 1 and (hints or candidate.evidence(text)[0] < 2.7):
                    continue
                seen.add(lid)
                found.append(candidate)
                if len(found) == 48:
                    return found
        if self.latin and not hints:
            for m in _LATIN.finditer(text[:400]):
                actual = m[0].lower()
                for row in self.latin.get(actual[0], ()):
                    lid = (m.start(), m.end(), row.word)
                    if lid not in seen and _neighbor(actual, row.word.lower()):
                        seen.add(lid)
                        found.append(Candidate(m.start(), m[0], row, "sound"))
                        if len(found) == 48:
                            return found
        if self.syllables and not hints:
            for run in HAN.finditer(text[:400]):
                keys = tuple(primary(run[0], j) for j in range(len(run[0])))
                for length in sorted(self.sizes):
                    for i in range(len(keys)-length+1):
                        start = run.start()+i
                        old = text[start:start+length]
                        for row in self.syllables.get(keys[i:i+length], ()):
                            lid = (start, start+length, row.word)
                            if old != row.word and lid not in seen:
                                candidate = Candidate(start, old, row, "sound")
                                if length == 1 and candidate.evidence(text)[0] < 2.7:
                                    continue
                                seen.add(lid)
                                found.append(candidate)
                                if len(found) == 48:
                                    return found
        return found
