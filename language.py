"""Offline contextual scoring. Only Chinese candidate substitutions may leave this module."""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re
import threading
import numpy as np

from phonetics import DATA, HAN, same_sound, syllables

_LOG = logging.getLogger(__name__)
_TOKENS = re.compile(r"[a-zA-Z0-9]+|[^\s]")
# Ambiguous particles, names and pronouns are poor candidates for unsolicited edits.
_COMMON = frozenset("的地得他她它它们你您和了着这哪那在再做作是事式时市事之只值至制治要药一二三四五六七八九十零两亿万")


@dataclass
class Evidence:
    automatic: dict[int, tuple[str, float]] = field(default_factory=dict)
    direct: dict[tuple[int, str], float] = field(default_factory=dict)
    masked: dict[tuple[int, str], float] = field(default_factory=dict)

    def support(self, start, old, new):
        """Prefer a masked comparison for known confusions, avoiding BERT's copy bias."""
        if len(old) != len(new):
            return 0.
        scores = []
        for i, (x, y) in enumerate(zip(old, new), start):
            if x == y or (i, y) not in self.direct:
                continue
            direct = self.direct[i, y]
            gap = self.masked.get((i, y))
            if direct >= 2:
                scores.append(3.)
            elif gap is None:
                scores.append(-1.8 if direct < -16 else 0.)
            elif gap >= 4:
                scores.append(2.7)
            elif gap <= -6 or (gap <= -2 and direct < -15):
                scores.append(-3.)
            else:
                scores.append(max(-1., min(1., gap / 3)))
        return sum(scores) / len(scores) if scores else 0.


class LanguageModel:
    def __init__(self):
        import onnxruntime as ort
        # There are Unicode line separators in BERT's vocabulary. splitlines() shifts token IDs.
        self.tokens = (DATA / "vocab.txt").read_text(encoding="utf-8").rstrip("\n").split("\n")
        self.ids = {token: i for i, token in enumerate(self.tokens)}
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 4
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.net = ort.InferenceSession(str(DATA / "macbert.int8.onnx"), sess_options=opts,
                                        providers=["CPUExecutionProvider"])
        if self.net.get_outputs()[0].shape[-1] != len(self.tokens):
            raise ValueError("Inconsistent model vocabulary")

    def _predict(self, tokens):
        x = np.asarray(tokens, np.int64)
        inputs = {"input_ids": x, "attention_mask": np.ones_like(x),
                  "token_type_ids": np.zeros_like(x)}
        return self.net.run(["logits"], inputs)[0]

    def question_margin(self, sentence):
        tokens = [self.ids.get(m[0].lower(), self.ids["[UNK]"])
                  for m in _TOKENS.finditer(sentence[-64:])]
        sequence = [self.ids["[CLS]"], *tokens, self.ids["[MASK]"], self.ids["[SEP]"]]
        logits = self._predict([sequence])[0, -2]
        return float(logits[self.ids["？"]] - logits[self.ids["。"]])

    def rerank(self, sentence, options):
        """Compare full, position-matched hypotheses by masked pseudo-log-likelihood."""
        units = list(_TOKENS.finditer(sentence))
        if not 4<=len(units)<=108:
            return sentence
        ids = self.ids
        tokens = [ids["[CLS]"],*(ids.get(m[0].casefold(),ids["[UNK]"]) for m in units),ids["[SEP]"]]
        positions = {m.start():i+1 for i,m in enumerate(units)}
        batch,plans = [],[]
        for start,old,new,margin in options:
            if (sentence[start:start+len(old)]!=old or start not in positions or
                    len(old)!=len(new) or any(c not in ids for c in old+new)):
                continue
            # Score the two competing full sentences at the changed positions.
            # A multi-character word's other characters remain visible for
            # each comparison. Reuse identical masked rows for single words.
            pair = []
            at = positions[start]
            replacement = tokens.copy()
            replacement[at:at+len(old)] = [ids[c] for c in new]
            for pos,(u,v) in enumerate(zip(old,new),at):
                if u==v:
                    continue
                indices = []
                for trial in (tokens,replacement):
                    masked = trial.copy()
                    masked[pos] = ids['[MASK]']
                    if masked not in batch:
                        batch.append(masked)
                    indices.append(batch.index(masked))
                pair.append((pos,indices,ids[u],ids[v]))
            if pair:
                plans.append((start,old,new,margin,pair))
            if len(batch)>=5:
                break
        if not plans:
            return sentence
        logits = self._predict(batch)
        changes = []
        for start,old,new,margin,pair in plans:
            gain = 0.
            for pos,(a,b),u,v in pair:
                left,right = logits[a,pos],logits[b,pos]
                if a==b:
                    gain += float(left[v]-left[u])
                else:
                    def logp(row,i):
                        row = row-row.max()
                        return float(row[i]-np.log(np.exp(row).sum()))
                    gain += logp(right,v)-logp(left,u)
            gain = gain/len(pair)+margin
            if gain>4.8:
                changes.append((gain,start,old,new))
        # Close candidates at the same position are ambiguous. Limit edits
        # to one independent conflict per clause-sized neighborhood.
        occupied = set()
        for gain,start,old,new in sorted(changes,reverse=True):
            if (occupied.intersection(range(start,start+len(old))) or
                any(t==start and w!=new and abs(z-gain)<1.2 for z,t,_,w in changes)):
                continue
            sentence = sentence[:start]+new+sentence[start+len(old):]
            occupied.update(range(start-3,start+len(old)+3))
        return sentence

    def evaluate(self, text, probes):
        # Bound time and memory even on a pathological decoder result.
        sequence = [self.ids["[CLS]"]]
        positions = {}
        for match in _TOKENS.finditer(text[:360]):
            if len(sequence) >= 110:
                break
            token = match[0].lower()
            if HAN.fullmatch(token) and token in self.ids:
                positions[match.start()] = len(sequence)
            sequence.append(self.ids.get(token, self.ids["[UNK]"]))
        sequence.append(self.ids["[SEP]"])
        result = Evidence()
        if len(positions) < 3:
            return result
        direct = self._predict([sequence])[0]
        # Blind changes are deliberately much stricter than a user-supplied alternative.
        auto = []
        for offset, i in positions.items():
            row = direct[i]
            best = int(row.argmax())
            if best == sequence[i]:
                continue
            original, proposed = text[offset], self.tokens[best]
            diff = float(row[best] - row[sequence[i]])
            if (diff < 4.6 or len(proposed) != 1 or original in _COMMON or proposed in _COMMON
                    or not same_sound(original, proposed)):
                continue
            # A close second choice or near ties between three words need a human correction.
            if row[best] - np.partition(row, -2)[-2] < 3.0:
                continue
            auto.append((offset, proposed, diff))
        for offset, char, diff in sorted(auto, key=lambda t: -t[2])[:2]:
            if all(abs(offset - prior) >= 3 for prior in result.automatic):
                result.automatic[offset] = (char, diff)

        compare = {}
        for start, old, new in probes:
            if len(old) != len(new):
                continue
            for offset, (x, y) in enumerate(zip(old, new), start):
                if x == y or offset not in positions or y not in self.ids or not HAN.fullmatch(y):
                    continue
                i = positions[offset]
                delta = direct[i, self.ids[y]] - direct[i, sequence[i]]
                result.direct[offset, y] = float(delta)
                if delta < 2 and (offset in compare or len(compare) < 3):
                    compare.setdefault(offset, set()).add(y)
        if compare:
            masked_batch = []
            for offset in compare:
                masked = sequence.copy()
                masked[positions[offset]] = self.ids["[MASK]"]
                masked_batch.append(masked)
            logits = self._predict(masked_batch)
            for rows, (offset, candidates) in zip(logits, compare.items()):
                i = positions[offset]
                for char in candidates:
                    result.masked[offset, char] = float(rows[i, self.ids[char]] - rows[i, sequence[i]])
        return result


_model = None
_lock = threading.Lock()


def warmup():
    global _model
    with _lock:
        if _model is None:
            try:
                syllables()
                _model = LanguageModel()
            except Exception as exc:
                _model = False
                _LOG.warning("Context model unavailable: %s", type(exc).__name__)
    return bool(_model)


def question_margin(sentence):
    """A relative language cue. These logits are not calibrated probabilities."""
    if not warmup():
        return None
    return _model.question_margin(sentence)


def evaluate(text, probes=()):
    if len(HAN.findall(text)) == 0 or not warmup():
        return Evidence()
    try:
        return _model.evaluate(text, probes)
    except Exception as exc:
        _LOG.warning("Context score unavailable: %s", type(exc).__name__)
        return Evidence()


def rerank(text, choices, plan, audio, ticks):
    from phonetics import close_sound,homophones
    from pronunciation import Acoustics
    candidates = []
    voice = None
    retained = (*plan.rules.values(),*plan.terms,*plan.local,*(e.new for e in plan.items))
    for start,old,new,votes in choices[:4]:
        if not close_sound(old,new) or any(word and word in text and old in word for word in retained):
            continue
        bias = min(1.,max(-1.,votes))*.95
        if not homophones(old,new):
            bias -= 1.45
        if plan.accent and plan.learning.head is not None:
            if voice is None:
                voice = Acoustics.extract(text,audio,ticks)
            if voice:
                clip = voice.clip(start,start+len(old))
                bias += 2.4*(plan.learning.head.evidence(new,clip)-plan.learning.head.evidence(old,clip))
        candidates.append((start,old,new,bias))
    return _model.rerank(text,candidates) if candidates and warmup() else text
