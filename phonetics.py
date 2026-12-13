"""Local syllable comparisons and bounded pronunciation confusions for Mandarin."""
from __future__ import annotations

import functools
import json
from pathlib import Path
import re
import zlib

HAN = re.compile(r"[\u3400-\u9fff]+")
DATA = Path(__file__).resolve().parent / "models" / "learning"
_POLYPHONES = frozenset("行长重乐还调数着和得降传藏参曾应觉便角省弹朝单解率分会都区模薄差强露给为相背仔处转量空切更正难要蚌")


@functools.lru_cache(1)
def syllables():
    try:
        return json.loads(zlib.decompress((DATA / "sounds.z").read_bytes()))
    except (OSError, ValueError, zlib.error):
        return {}


def primary(word, pos):
    """Use the place-name pronunciation in 蚌埠, without changing 河蚌."""
    if word.startswith("蚌埠", pos):
        return "beng"
    c = word[pos]
    return syllables().get(c, (c,))[0]


def same_sound(a: str, b: str) -> bool:
    if a == b:
        return True
    sounds = syllables()
    # Check the primary pronunciation against the other's common alternatives.
    x, y = sounds.get(a), sounds.get(b)
    return bool(x and y and (x[0] == y[0] or (b in _POLYPHONES and x[0] in y)
                             or (a in _POLYPHONES and y[0] in x)))


def homophones(a: str, b: str) -> bool:
    return (len(a) == len(b) and a != b and HAN.fullmatch(a) is not None
            and all(same_sound(x, y) for x, y in zip(a, b)))


def split(syllable):
    onset = re.match(r"zh|ch|sh|[bpmfdtnlgkhjqxrzcswy]", syllable)
    n = onset.end() if onset else 0
    return syllable[:n], syllable[n:]


_INITIALS = {frozenset(ab) for ab in (("n", "l"), ("f", "h"), ("l", "r"), ("z", "zh"),
             ("c", "ch"), ("s", "sh"), ("r", "y"), ("j", "z"), ("x", "s"), ("k", "g"),
             ("b", "p"), ("d", "t"), ("n", "r"), ("h", "sh"))}
_FINALS = {frozenset(ab) for ab in (("an", "ang"), ("ian", "iang"), ("uan", "uang"),
           ("en", "eng"), ("in", "ing"), ("ei", "ai"), ("e", "o"), ("un", "ong"),
           ("uo", "o"), ("ou", "uo"), ("ui", "ei"), ("ue", "ie"), ("i", "v"))}


def confusion(a: str, b: str):
    """A *directed* recognition habit, e.g. l pronounced/heard in place of n."""
    if a == b or same_sound(a, b):
        return None
    sounds = syllables()
    if a not in sounds or b not in sounds:
        return None
    left, end = split(sounds[a][0])
    right, final = split(sounds[b][0])
    if end == final and frozenset((left, right)) in _INITIALS:
        return "i/" + left + "/" + right
    if left == right and frozenset((end, final)) in _FINALS:
        return "f/" + end + "/" + final
    return None


def close_sound(a: str, b: str) -> bool:
    if not a or len(a) != len(b) or not HAN.fullmatch(a) or not HAN.fullmatch(b):
        return False
    variants = []
    for x, y in zip(a, b):
        if same_sound(x, y):
            continue
        habit = confusion(x, y)
        if not habit:
            return False
        variants.append(habit)
    return len(variants) <= max(1, len(a) // 3)
