"""Local dialect profiles, conservative written forms and directed sound correspondences."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata

from phonetics import HAN, same_sound, split, syllables

DEFAULT = "bengbu"
MAX_PROFILES = 16


@dataclass(frozen=True)
class Profile:
    name: str
    written: bool = True
    bengbu: bool = False

    def __post_init__(self):
        if (not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 16
                or self.name != self.name.strip() or self.name == "关闭方言"
                or any(unicodedata.category(c).startswith("C") for c in self.name)
                or type(self.written) is not bool or type(self.bengbu) is not bool):
            raise ValueError("请用 1 至 16 个可见字符为方言命名")


def initial():
    return {DEFAULT: Profile("蚌埠话", True, True)}


def read(data):
    if "dialects" not in data:
        return initial(), DEFAULT
    raw = data["dialects"]
    active = data.get("dialect", "")
    if (not isinstance(raw, dict) or len(raw) > MAX_PROFILES or not isinstance(active, str)
            or (active and active not in raw) or any(
                k != DEFAULT and not re.fullmatch("[a-f0-9]{32}", k) for k in raw)):
        raise ValueError("方言档案格式错误")
    profiles = {k: Profile(**v) for k, v in raw.items()}
    if len({p.name.casefold() for p in profiles.values()}) != len(profiles):
        raise ValueError("方言名称重复")
    return profiles, active


# Written alternatives are separate from the user's evidence. One-character
# answers like 管 and 照 cannot safely be translated without more context.
_COMMON = {
    "今儿个": "今天", "明儿个": "明天", "昨儿个": "昨天", "今个儿": "今天",
    "明个儿": "明天", "昨个儿": "昨天", "前儿个": "前天", "后儿个": "后天",
    "啥时候": "什么时候", "啥意思": "什么意思", "啥情况": "什么情况",
    "啥原因": "什么原因", "啥问题": "什么问题", "啥办法": "什么办法",
    "为啥要": "为什么要", "为啥不": "为什么不", "有啥事": "有什么事",
    "咋回事": "怎么回事", "咋办": "怎么办", "咋弄": "怎么弄", "咋样": "怎么样",
    "咋说": "怎么说", "咋做": "怎么做", "咋走": "怎么走", "咋用": "怎么用",
    "咋解决": "怎么解决", "咋处理": "怎么处理", "咋联系": "怎么联系",
    "咋打开": "怎么打开", "咋安排": "怎么安排", "咋设置": "怎么设置",
    "咋改": "怎么改", "咋写": "怎么写", "咋整": "怎么办", "咋回事儿": "怎么回事",
    "咋回事啊": "怎么回事", "咋回去": "怎么回去", "啥地方": "什么地方",
    "啥时间": "什么时间", "干啥用": "做什么用", "啥事儿": "什么事",
    "啥东西": "什么东西", "啥要求": "什么要求", "啥区别": "什么区别",
    "为啥会": "为什么会", "为啥没": "为什么没", "为啥是": "为什么是",
    "干啥呢": "在做什么", "弄啥呢": "在做什么", "没啥事": "没什么事",
    "没啥问题": "没有什么问题", "俺们": "我们", "这会儿": "现在",
}
# Examples of intensifiers in Bengbu speech, 蚌埠日报, 2024-11-20.
# https://www.peopleapp.com/rmharticle/30047420013
_LOCAL = {
    "斯巴热": "特别热", "斯巴远": "特别远", "斯巴重": "特别重",
    "瞎巴轻": "特别轻", "瞎巴短": "特别短", "瞎巴稀": "特别稀",
    "面条子": "面条", "表讲了": "别说了",
}
# No unconditional place-name rewrites. These are vocabulary candidates only.
PLACES = ("蚌埠", "蚌埠南站", "龙子湖", "蚌山区", "禹会区", "淮上区", "怀远县", "五河县", "固镇县", "淮河")
_CITY = re.compile(r"[崩绷蹦蚌][布步埠部]")


def place_hints(draft):
    """A hint at a likely city name, never a blanket substitution such as 本部 → 蚌埠."""
    for m in _CITY.finditer(draft):
        left, right = draft[max(0,m.start()-4):m.start()], draft[m.end():m.end()+4]
        if right.startswith("南站"):
            return ("蚌埠南站",)
        if right.startswith(("站", "市", "的票")) or left.endswith(("安徽", "安徽省", "开往", "前往")):
            return ("蚌埠",)
    return ()

_LITERAL = re.compile(
    r"https?://\S+|www\.\S+|[a-zA-Z]:[\\/]\S+|\x60[^\x60]*\x60|“[^”]*”|「[^」]*」|"
    r"『[^』]*』|《[^》]*》|‘[^’]*’|" + r'"[^"\n]*"|(?<!\w)\'[^\'\n]+\'', re.I)
_MENTION = re.compile(r"学方言|方言[里面中]|[说叫的]方言|土话|原话|原文|称为|写作|读作|这个词|这几个字|这个说法|这个字|怎么写|怎么读")
_HEAT = re.compile(r"(?:丝芭|斯芭|丝巴|思巴)热(?!度|搜|门|线|点|播|议|情|潮)")
_WEATHER = re.compile(r"天气|今天|今儿|今个|昨[天儿]|外面|外头|屋里|室外|屋外|夏天|气温|天儿")


def preserve(text):
    """Avoid rewording quotations, code, or a discussion of a dialect expression."""
    reserved = set()
    for m in _LITERAL.finditer(text):
        reserved.update(range(m.start(), m.end()))
    for sentence in re.finditer(r"[^。！？!?\n]+", text):
        if _MENTION.search(sentence[0]):
            reserved.update(range(sentence.start(), sentence.end()))
    return reserved


@lru_cache(2)
def written_forms(local):
    forms = {**_COMMON, **(_LOCAL if local else {})}
    return forms, re.compile("|".join(sorted(forms, key=len, reverse=True)))


def phrases(text, profile):
    if profile and profile.written:
        if profile.bengbu:
            for m in _HEAT.finditer(text):
                previous = re.split("[。；！？.!?\n]", text[max(0, m.start()-14):m.start()])[-1]
                if _WEATHER.search(previous):
                    yield m.start(), m[0], "特别热"
        words, pattern = written_forms(profile.bengbu)
        for match in pattern.finditer(text):
            start, old = match.start(), match[0]
            # "干啥呢" -> "在做什么", but do not duplicate an existing 在.
            new = words[old]
            if old in ("干啥呢", "弄啥呢") and start and text[start-1] in "在想要能去来":
                new = "做什么"
            # Avoid matching the end of 调查表, 代表, 图表 or a compound such as 子项目.
            if old == "表讲了" and start and text[start-1] not in "，。；！？,.!? \n":
                continue
            if old == "面条子" and text[match.end():].startswith(("项目", "系统", "目录", "类", "集", "公司", "模块")):
                continue
            yield start, old, new


def sound_change(x, y):
    """A data-derived, directed change, not limited to a hand-picked list of pairs."""
    sounds = syllables()
    if x not in sounds or y not in sounds or same_sound(x, y):
        return None
    left, right = sounds[x][0], sounds[y][0]
    a, b = split(left)
    c, d = split(right)
    if b == d and a != c and b:
        return ("声母", a, c), (left, right)
    if a == c and b != d and b and d:
        return ("韵母", b, d), (left, right)
    return None


@dataclass(frozen=True)
class Pattern:
    key: tuple
    votes: int
    distinct: int

    @property
    def ready(self):
        return self.distinct >= 2 and self.votes >= 3

    @property
    def label(self):
        kind, src, dst = self.key
        return f"{kind}  {src or '零声母'} → {dst or '零声母'}"


def patterns(entries):
    """Recompute after forget/undo. Count independent syllables, never ASR output alone."""
    votes = defaultdict(Counter)
    for e in entries:
        net = e.times - e.misses
        if (net <= 0 or not e.dialect or not 1 <= len(e.old) <= 8 or len(e.old) != len(e.new)
                or not HAN.fullmatch(e.old) or not HAN.fullmatch(e.new)):
            continue
        changed = [(x, y) for x, y in zip(e.old, e.new) if x != y]
        # Whole paraphrases must not create a handful of spurious pronunciation rules.
        if len(changed) != 1:
            continue
        delta = sound_change(*changed[0])
        if delta:
            key, example = delta
            votes[key][example] += net
    result = [Pattern(key, sum(count.values()), len(count)) for key, count in votes.items()]
    return sorted(result, key=lambda row: (not row.ready, -row.distinct, -row.votes, row.key))


def suggestions(text, terms, ready):
    """Only one learned substitution per confirmed term. Index by the unchanged letters."""
    if not ready:
        return
    index = defaultdict(list)
    sizes = set()
    for target in sorted(set(terms), key=lambda x: (-len(x), x)):
        if not 2 <= len(target) <= 8 or not HAN.fullmatch(target):
            continue
        sizes.add(len(target))
        for j in range(len(target)):
            index[target[:j], target[j+1:]].append(target)
    count = 0
    for seq in HAN.finditer(text[:400]):
        for n in sorted(sizes, reverse=True):
            for i in range(len(seq[0]) - n + 1):
                source = seq[0][i:i+n]
                for j in range(n):
                    for term in index.get((source[:j], source[j+1:]), ()):
                        if source == term:
                            continue
                        delta = sound_change(source[j], term[j])
                        if delta and delta[0] in ready:
                            yield seq.start() + i, source, term, ready[delta[0]]
                            count += 1
                            if count >= 16:
                                return
