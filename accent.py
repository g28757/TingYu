"""A user-specific acoustic classifier over frozen time-normalized speech features.

Only explicitly accepted practice examples and reviewed segments may enter fit().
The weights are rebuilt deterministically from the encrypted feature records.
"""
from __future__ import annotations
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import unicodedata
import numpy as np
from pronunciation import _decode, _units, Acoustics, signature, similarity

MAX_REVIEW = 256
MAX_UNITS = 64
MAX_SAMPLES = 12*16000
_PROTECTED = re.compile(r"[\d@/._\\]|不|没|未|无|否|别|勿|仅|只|禁|删除|停止")
_TERM = re.compile(r"[\u3400-\u9fff]{1,8}|[a-zA-Z]{2,20}")


def label(token):
    return signature(t[0] for t in _units(unicodedata.normalize('NFKC',token)))


@dataclass(frozen=True)
class Review:
    uid: str
    start: int
    end: int
    track: int
    examples: tuple
    aliases: tuple = ()

    @classmethod
    def read(cls, data):
        uid = data['uid']
        start,end,track = data['start'],data['end'],data['track']
        if (not re.fullmatch('[0-9a-f]{32}',uid) or type(start)!=int or type(end)!=int or
                not 0<=start<end<=900*16000 or end-start>MAX_SAMPLES or track not in (0,1)):
            raise ValueError('Invalid review')
        examples = tuple((k,s) for k,s in data['examples'])
        if (not 1<=len(examples)<=MAX_UNITS+8 or
                not all(re.fullmatch('[0-9a-f]{16}',k) and _decode(s) is not None for k,s in examples)):
            raise ValueError('Invalid pronunciation')
        aliases = tuple((a,b,s,tuple(tags)) for a,b,s,tags in data.get('aliases',()))
        if len(aliases)>8 or not all(_TERM.fullmatch(a) and _TERM.fullmatch(b) and
                not _PROTECTED.search(a+b) and (label(b),s) in examples and len(tags)<=48 and
                all(re.fullmatch('[0-9a-f]{14}',t) for t in tags) for a,b,s,tags in aliases):
            raise ValueError('Invalid correction')
        return cls(uid,start,end,track,examples,aliases)


def records(items):
    if not isinstance(items,(list,tuple)):
        return ()
    valid = []
    for data in items[:MAX_REVIEW]:
        try:
            valid.append(Review.read(data))
        except (ValueError,TypeError,AttributeError,KeyError):
            continue
    return tuple(valid)


def verified(uid, start, track, audio, text, original='', ticks=()):
    """Called after the explicit confirmation only. Never retain the full sentence or waveform."""
    from learning import cues
    tokens = list(_units(text))
    if (not 1<=len(tokens)<=MAX_UNITS or not 3200<=len(audio)<=MAX_SAMPLES or
            not np.isfinite(audio).all() or float(np.std(audio))<.00002):
        raise ValueError("请选择有清晰人声的片段，每次最多 12 秒、64 个字词。")
    if len(tokens)>5+len(audio)/1200:
        raise ValueError("文字比这段录音长得多，请核对选择的范围。")
    sound = Acoustics.extract(text,audio,ticks)
    if sound is None:
        raise ValueError("没有提取到足够的发音，请选择清晰的部分。")
    samples, aliases = [], []
    for key,a,b,_ in tokens:
        if text[a:b].isdigit():
            continue
        sample = sound.clip(a,b)
        if sample:
            samples.append((signature([key]),sample))
    heard = list(_units(original))
    seq = SequenceMatcher(None,[original[a:b].casefold() for _,a,b,_ in heard],
                          [text[a:b].casefold() for _,a,b,_ in tokens],autojunk=False)
    # Only a localized replacement can become an alias. A missing prefix or
    # an edited sentence is useful for training, never a blanket substitution.
    if seq.ratio()>=.45:
        for tag,i,j,k,l in seq.get_opcodes():
            if tag!='replace' or len(aliases)>=8:
                continue
            lo,hi = tokens[k][1],tokens[l-1][2]
            a,b = original[heard[i][1]:heard[j-1][2]],text[lo:hi]
            if (not _TERM.fullmatch(a) or not _TERM.fullmatch(b) or _PROTECTED.search(a+b)
                    or max(j-i,l-k)>4 or abs((l-k)-(j-i))>2):
                continue
            sample = sound.clip(lo,hi)
            if sample:
                samples.append((label(b),sample))
                aliases.append((a,b,sample,tuple(cues(text,lo,hi-lo))[:48]))
    if not samples:
        raise ValueError("没有可用的中英文字词，请核对发音和文字。")
    return Review.read(dict(uid=uid,start=start,end=start+len(audio),track=track,
                            examples=tuple(dict.fromkeys(samples)),aliases=aliases))


def vector(clip):
    frames = _decode(clip)
    if frames is None:
        return None
    # Temporal pooling and first differences make the head less sensitive
    # to speed and small alignment errors than a single mean spectrum.
    pooled = frames.reshape(6,4,-1).mean(1)
    x = np.r_[pooled.ravel(), .42*np.diff(pooled,axis=0).ravel(),frames.std(0)]
    return x/max(.0001,float(np.linalg.norm(x)))


class Head:
    """Fit a regularized least-squares classification head with balanced labels."""
    def __init__(self, book, reviews):
        groups = {}
        for lesson in book.lessons:
            if lesson.samples:
                groups.setdefault(label(lesson.word),[]).extend(lesson.samples)
        self.aliases = {}
        for row in reviews:
            for k,clip in row.examples:
                if len(groups.get(k,()))<12:
                    groups.setdefault(k,[]).append(clip)
            for item in row.aliases:
                self.aliases.setdefault(item[0].casefold(),[]).append(item)
        self.samples = {}
        self.index = {}
        vectors, targets, weights = [], [], []
        for name,clips in groups.items():
            unique = tuple(dict.fromkeys(clips))[:12]
            items = [v for sample in unique if (v:=vector(sample)) is not None]
            if not items:
                continue
            i = len(self.index)
            self.index[name] = i
            self.samples[name] = unique
            vectors.extend(items)
            targets.extend([i]*len(items))
            weights.extend([1./np.sqrt(len(items))]*len(items))
        self.count = len(vectors)
        self.weights = None
        if vectors:
            x = np.asarray(vectors,dtype='f')
            # Solve (X'WX + lambda I) B = X'WY. Avoid a large one-hot matrix.
            w = np.asarray(weights,dtype='f')[:,None]
            gram = x.T@(x*w)
            rhs = np.zeros((len(self.index),x.shape[1]),dtype='f')
            np.add.at(rhs,np.asarray(targets),x*w)
            gram.flat[::len(gram)+1] += .35
            self.weights = np.linalg.solve(gram,rhs.T).T.copy()
            self.weights.setflags(write=False)

    def evidence(self, word, clip):
        k = label(word)
        i = self.index.get(k)
        if i is None or not clip or self.weights is None:
            return 0.
        x = vector(clip)
        if x is None:
            return 0.
        scores = self.weights @ x
        own = float(scores[i])
        scores[i] = -1.
        other = max(0.,float(scores.max()))
        # Open-set rejection. A nearest class alone is not a voice match.
        if own<.18 or own<other+.035:
            return 0.
        sim = max(similarity(clip,s) for s in self.samples[k])
        if sim<.48:
            return 0.
        return min(1.,(own-.13)*2.,(own-other)*3.,(sim-.45)*3.6)

    def proposals(self, text, voice):
        from learning import affinity, cues
        if not self.aliases or voice is None:
            return
        lower = text.lower()
        for old,items in self.aliases.items():
            if old not in lower:
                continue
            for match in re.finditer(re.escape(old), text, re.I):
                start,end = match.span()
                if old.isascii() and (re.search('[a-z0-9_]$',lower[:start]) or
                                     re.match('[a-z0-9_]',lower[end:])):
                    continue
                acoustic = voice.clip(start,end)
                if not acoustic:
                    continue
                context = cues(text,start,end-start)
                for _,word,sample,tags in items[:8]:
                    meaning = affinity(tags,context)
                    if meaning<2.4 or similarity(acoustic,sample)<.61:
                        continue
                    score = self.evidence(word,acoustic)
                    if score>=.20:
                        yield start,match[0],word,score,meaning
