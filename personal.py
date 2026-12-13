"""One-pass recognition reranking. No change can cause a second substitution."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import logging
import re

import language
import dialect
from learning import Learning, Entry, Trace, Change, cues, affinity, digest
from memory import _literal, _LOWER
from phonetics import HAN, close_sound, confusion, homophones, primary
from pronunciation import Acoustics, similarity, spoken_key
from reading import Index

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Pick:
    end: int
    value: str
    score: float
    reason: str
    dialect: str = ""


def _find(word, text):
    return re.finditer(_literal(word), text, re.ASCII | re.IGNORECASE)


def _terms(words):
    used = set()
    out = []
    remaining = 150
    for word in words:
        word = " ".join(word.split())
        if word and word.casefold() not in used and len(word) + bool(out) <= remaining:
            remaining -= len(word) + bool(out)
            used.add(word.casefold())
            out.append(word)
    return "、".join(out)


class Plan:
    """A read-only snapshot for a particular press and target; safe to use off the UI thread."""

    def __init__(self, rules: dict, learning: Learning, application: str = "", *, practice=False):
        self.rules = rules
        self.learning = learning
        self.cfg = learning.cfg
        self.profile = learning.profile(application)
        self.practice = practice
        self.dialect = learning.dialect
        self.region = learning.region
        self.items = tuple(e for e in learning.entries if (not e.app or e.app == self.profile.app)
                           and (not e.dialect or e.dialect == self.dialect))
        self.terms = self.profile.terms
        self.accent = self.cfg["accent"]
        self.local = dialect.PLACES if self.region and self.region.bengbu else ()
        self._patterns = None
        self._fixed = None
        self._reader = None

    def _readings(self, text, *, hints=False):
        if not self.learning.book.lessons or not text:
            return ()
        if self._reader is None:
            self._reader = Index(self.learning.book, self.accent)
        return self._reader.find(text, hints=hints)

    def _weight(self, entry):
        return entry.weight() if self.cfg["weight"] else 1.

    def context(self, draft=""):
        """Never bias Qwen toward an ambiguous word outside its learned context."""
        if self.practice:
            return ""
        ranked = []
        preserved = dialect.preserve(draft) if self.region else set()
        for e in self.items:
            if not e.times or e.times <= e.misses or len(e.new) == 1:
                continue
            # Avoid prompting a speech recognizer to transcribe a paraphrase.
            if e.dialect and not close_sound(e.old, e.new):
                continue
            matches = [m for m in _find(e.old, draft) if not e.dialect or m.start() not in preserved] if draft else []
            matches_cues = [cues(draft, m.start(), len(e.old)) for m in matches]
            score = max((affinity(e.contexts, nearby) for nearby in matches_cues
                         if affinity(e.rejected, nearby) < 1.9), default=0.)
            if homophones(e.old, e.new) or len(e.old) == 1:
                if score < 2.:
                    continue
            elif score < 1. and (e.times < 2 or not matches):
                continue
            ranked.append((score + self._weight(e) + bool(e.app), e.new))
        personal = [term for _, term in sorted(ranked, key=lambda item: -item[0])]
        for candidate in self._readings(draft, hints=True):
            if candidate.old in self.rules or any(
                    e.old.casefold() == candidate.old.casefold() and (e.misses or e.new != candidate.new)
                    for e in self.items):
                continue
            if candidate.hint(draft):
                personal.append(candidate.new)
        # Keep static prompts short. Very long lists can skew a short bilingual utterance.
        matching = [word for word in (*self.terms, *self.local) if word.casefold() in draft.casefold()]
        places = dialect.place_hints(draft) if self.local and not preserved else ()
        return _terms([*personal, *self.profile.custom[:10], *reversed(self.rules.values()), *places,
                       *matching, *self.terms[:10]])

    def _fixed_rules(self, text):
        if not self.rules:
            return ()
        if self._fixed is None:
            keys = sorted(self.rules, key=len, reverse=True)
            self._fixed = (re.compile("|".join(_literal(k) for k in keys), re.ASCII | re.IGNORECASE),
                           {k.translate(_LOWER): v for k, v in self.rules.items()})
        pattern, values = self._fixed
        return [(m.start(), Pick(m.end(), values[m[0].translate(_LOWER)], 100., "固定词条"))
                for m in pattern.finditer(text)]

    def _matches(self, text, voice=None):
        """Match explicit confusions and, with sound evidence, another transcription of one."""
        matches = []
        groups = defaultdict(list)
        readings = defaultdict(list)
        for entry in self.items:
            for match in _find(entry.old, text):
                matches.append((match.start(), match[0], entry, ""))
            if (self.accent and 2 <= len(entry.old) <= 8 and entry.samples
                    and HAN.fullmatch(entry.old) and entry.times > entry.misses):
                groups[tuple(primary(entry.old, i) for i in range(len(entry.old)))].append(entry)
                if voice and voice.heard and entry.manual and entry.dialect:
                    for key in set(entry.readings):
                        if key:
                            readings[len(entry.old), key].append(entry)
        if groups:
            for sequence in HAN.finditer(text):
                phonemes = tuple(primary(sequence[0], i) for i in range(len(sequence[0])))
                for length in {len(k) for k in groups}:
                    for i in range(len(phonemes) - length + 1):
                        chunk = sequence[0][i:i+length]
                        start = sequence.start() + i
                        exact = groups.get(phonemes[i:i+length], ())
                        for entry in exact:
                            if chunk not in (entry.old, entry.new):
                                matches.append((start, chunk, entry, "homophone"))
                        if readings and start < 400:
                            current = voice.reading(start, start + length)
                            # The earlier preview may have heard the same syllables under
                            # different final spellings. Still require a close acoustic clip.
                            for entry in readings.get((length, current), ()):
                                if entry in exact or chunk in (entry.old, entry.new):
                                    continue
                                if sum(x != primary(entry.old, j) for j, x in
                                       enumerate(phonemes[i:i+length])) == 1:
                                    matches.append((start, chunk, entry, "preview"))
        return matches[:120]

    def _accent_terms(self, text):
        if not self.accent or not (self.items or self.learning.book.lessons):
            return []
        habits = self.learning.habits(self.profile.app)
        if not any(v >= 2 for v in habits.values()):
            return []
        terms = {*self.terms, *self.rules.values(),
                 *(e.new for e in self.items if e.times > e.misses)}
        result = []
        for term in sorted(terms):
            if not (2 <= len(term) <= 8 and HAN.fullmatch(term)):
                continue
            for seq in HAN.finditer(text):
                for i in range(len(seq[0]) - len(term) + 1):
                    source = seq[0][i:i+len(term)]
                    diff = [(x, y) for x, y in zip(source, term) if x != y]
                    if len(diff) == 1:
                        pair = confusion(*diff[0])
                        if pair and habits.get(pair, 0) >= 2:
                            result.append((seq.start() + i, source, term, habits[pair]))
        return result[:12]

    def _regional_terms(self, text):
        if not self.dialect or not self.accent or not self.items:
            return []
        if self._patterns is None:
            self._patterns = {p.key: p.votes for p in self.learning.dialect_patterns(self.profile.app)
                              if p.ready}
        if not self._patterns:
            return []
        words = {*self.terms, *self.rules.values(), *self.local,
                 *(e.new for e in self.items if e.times > e.misses)}
        return list(dialect.suggestions(text, words, self._patterns))

    def _rate(self, text, pos, old, entry: Entry, variant, evidence, voice, clips):
        context = cues(text, pos, len(old))
        plus = affinity(entry.contexts, context)
        minus = affinity(entry.rejected, context)
        exact_rejection = any(key in entry.rejected and value[0] == "C" for key, value in context.items())
        if (not entry.times or exact_rejection or (minus >= 2.1 and minus >= plus - .2)
                or entry.times <= entry.misses and plus < 3.):
            return None
        meaning = evidence.support(pos, old, entry.new)
        alike = homophones(old, entry.new)
        # Audio cannot distinguish true homophones. Use it only as corroboration.
        confidence = 0.
        alternate_only = (self.accent and entry.dialect and any(entry.readings)
                          and spoken_key(entry.old) not in entry.readings)
        reading = ""
        if voice is not None and entry.samples:
            key = (pos, pos + len(old))
            if key not in clips:
                clips[key] = voice.clip(*key)
            if clips[key]:
                samples = entry.samples
                if entry.dialect and any(entry.readings):
                    reading = voice.reading(*key)
                    if variant == "preview":
                        samples = [s for s, k in zip(samples, entry.readings) if k == reading]
                confidence = max((similarity(s, clips[key]) for s in samples), default=0.)
        if alternate_only:
            # A correction of a misheard pronunciation must not change an ordinary
            # reading of the same written word. Missing anchors give no such support.
            if reading and reading not in entry.readings:
                return None
            if plus < 3.6 and (not reading or confidence < .59):
                return None
        if variant and confidence < .64:
            return None
        # A standalone expression was explicitly taught as a word or short phrase.
        # A correction in a longer sentence starts out bound to that context.
        phrase = (entry.dialect and entry.manual and not variant and not alike and len(old) >= 2
                  and entry.times > entry.misses and not minus and
                  (digest("alone") in entry.contexts or
                   (self.cfg["weight"] and entry.times - entry.misses >= 2)))
        if phrase and (meaning > -2. or plus >= 3.6 or confidence >= .68):
            return Pick(pos + len(old), entry.new, 4.2 + plus + .6 * self._weight(entry),
                        "方言词条", entry.dialect)
        if alike and plus < 1.9 and meaning < 2.:
            return None
        if meaning <= -2. and plus < 3.6:
            return None
        if len(old) == 1 and plus < 2. and meaning < 2.:
            return None
        if plus < 1.3 and meaning < 1.5 and confidence < .66 and entry.times < 3 and variant != "preview":
            return None
        if entry.app and not entry.manual and not plus and alike:
            return None
        boost = min(2.15, .7 * self._weight(entry))
        direct = .72 if entry.manual else .12
        heard = max(0., min(2.8, (confidence - .46) * 7.))
        speech = min(.4, heard) if alike else heard + (.5 if variant == "preview" else 0.)
        # Local evidence can override a generic model's dislike of a new proper noun.
        lexical = max(-.6 if plus >= 3. else -2., meaning)
        score = .92 * plus + lexical + direct + boost + speech + .32 * bool(entry.app) - min(3., minus)
        if (not alike and len(old) >= 2 and entry.times >= 3 and old.isascii()
                and entry.app and not minus):
            score += 1.
        if score < 2.52:
            return None
        reason = "发音匹配" if speech > 1 else ("方言词条" if entry.dialect else "个人习惯")
        return Pick(pos + len(old), entry.new, score, reason, entry.dialect)

    def process(self, raw, samples=None, ticks=()):
        text = raw.strip()
        if not text:
            return Trace("", self.profile.app, dialect=self.dialect)
        sound = None
        if self.accent and samples is not None:
            try:
                sound = Acoustics.extract(text, samples, ticks)
            except Exception as exc:
                _LOG.warning("Pronunciation features unavailable: %s", type(exc).__name__)
        if self.practice:
            return Trace(text, self.profile.app, sound, dialect=self.dialect)
        return self.render(text, sound)

    def render(self, text, sound):
        """Apply the ordinary personalization pass to an already decoded, aligned utterance."""
        if not self.accent or (sound is not None and sound.text != text):
            sound = None
        preserved = dialect.preserve(text) if self.region else set()
        found = self._matches(text, sound)
        readings = self._readings(text)
        head = self.learning.head if sound is not None else None
        verified = tuple(head.proposals(text,sound)) if head is not None else ()
        variants = self._accent_terms(text)
        regional = self._regional_terms(text)
        probes = [(pos, old, e.new) for pos, old, e, _ in found if e.times]
        probes.extend((pos, old, new) for pos, old, new, _ in variants)
        probes.extend((pos, old, new) for pos, old, new, _ in regional)
        probes.extend((v.start, v.old, v.new) for v in readings if v.kind != "form")
        probes.extend((pos,old,new) for pos,old,new,_,_ in verified)
        evidence = language.evaluate(text, probes) if self.cfg["context"] else language.Evidence()
        picks = defaultdict(list)
        reserved = set()
        for pos, option in self._fixed_rules(text):
            picks[pos].append(option)
            reserved.update(range(pos, option.end))
        # Protect correct professional spellings from unsolicited language-model changes.
        protected = set()
        for word in dict.fromkeys([*self.terms, *self.rules.values(), *self.local,
                                   *(e.new for e in self.items if e.times > e.misses and len(e.new) > 1)]):
            for match in _find(word, text):
                protected.update(range(match.start(), match.end()))
                if word in self.terms and word.isascii() and word != match[0]:
                    picks[match.start()].append(Pick(match.end(), word, 2.8, "应用词库"))
        blocked = set()
        clips = {}
        known = set()
        confirmed = set()
        rejected = set()
        for pos, old, entry, variant in found:
            if not variant and entry.misses and affinity(entry.rejected, cues(text, pos, len(old))) >= 1.9:
                blocked.update(range(pos, pos + len(old)))
                rejected.add((pos, old, entry.new))
        for pos, old, entry, variant in found:
            if entry.dialect and preserved.intersection(range(pos, pos + len(old))):
                continue
            if variant and (pos, old, entry.new) in rejected:
                continue
            if entry.dialect and entry.manual and not variant and entry.times > entry.misses:
                known.add((entry.old, entry.new))
            option = self._rate(text, pos, old, entry, variant, evidence, sound, clips)
            if option:
                picks[pos].append(option)
                confirmed.update(range(pos, option.end))
        # Never chain a practice suggestion over a fixed term, a reversal or a more
        # specific correction. Ambiguous pairs are left for explicit correction.
        learned_spans = set()
        for candidate in readings:
            pos, old, term = candidate.start, candidate.old, candidate.new
            span = range(pos, candidate.end)
            if (reserved.intersection(span) or preserved.intersection(span) or blocked.intersection(span)
                    or confirmed.intersection(span)
                    or (candidate.kind != "form" and protected.intersection(span))):
                continue
            score = candidate.score(text, evidence.support(pos, old, term), sound, clips, self.cfg["weight"],head)
            if score:
                picks[pos].append(Pick(candidate.end, term, score, "朗读练习"))
                learned_spans.update(span)
        protected.update(learned_spans)
        for pos,old,new,certainty,near in verified:
            span = range(pos,pos+len(old))
            if any(s.intersection(span) for s in (reserved,preserved,blocked,confirmed,protected)):
                continue
            meaning = evidence.support(pos,old,new)
            if meaning<=-1. or (meaning<2. and (near<3.6 or certainty<.35)):
                continue
            picks[pos].append(Pick(pos+len(old),new,3.45+certainty,"录音核对"))
        for pos, old, term in dialect.phrases(text, self.region):
            span = range(pos, pos + len(old))
            if (preserved.intersection(span) or blocked.intersection(span)
                    or protected.intersection(span) or confirmed.intersection(span)):
                continue
            picks[pos].append(Pick(pos + len(old), term, 3.5, "书面语", self.dialect))
        for pos, old, term, count in variants:
            if blocked.intersection(range(pos, pos + len(old))):
                continue
            score = evidence.support(pos, old, term)
            if score >= 2. or (score >= 0 and count >= 3 and term in self.profile.custom):
                picks[pos].append(Pick(pos + len(old), term, 2.9 + min(1., count * .12), "发音习惯"))
        for pos, old, term, count in regional:
            span = range(pos, pos + len(old))
            if (preserved.intersection(span) or blocked.intersection(span)
                    or protected.intersection(span) or confirmed.intersection(span)):
                continue
            score = evidence.support(pos, old, term)
            if score >= 2. or (score >= 0 and term in self.profile.custom):
                picks[pos].append(Pick(pos + len(old), term, 3.1 + min(1., count * .12),
                                       "方言发音", self.dialect))
        for pos, (char, gap) in evidence.automatic.items():
            if pos not in protected and pos not in blocked and pos not in preserved:
                picks[pos].append(Pick(pos + 1, char, 2.6 + min(.5, gap / 22), "语境纠错"))

        output = []
        changes = []
        pos = length = 0
        while pos < len(text):
            choices = [o for o in picks[pos] if o.score == 100. or not reserved.intersection(range(pos, o.end))]
            choices.sort(key=lambda o: (-o.score, -o.end))
            pick = choices[0] if choices else None
            if pick and len(choices) > 1:
                second = choices[1]
                if (pick.end == second.end and pick.value != second.value
                        and pick.score - second.score < .42):
                    pick = None  # competing meanings too close
            if not pick:
                output.append(text[pos])
                length += 1
                pos += 1
                continue
            if text[pos:pick.end] != pick.value:
                changes.append(Change(length, text[pos:pick.end], pick.value, pick.reason, pick.dialect))
            output.append(pick.value)
            length += len(pick.value)
            pos = pick.end
        return Trace("".join(output), self.profile.app, sound, tuple(changes), self.dialect,
                     tuple(sorted(known)[:16]))
