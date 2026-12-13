"""Align two independent transcripts without running a generative text editor."""
from difflib import SequenceMatcher
import re

HAN = re.compile(r'[\u3400-\u9fff]')
TOKEN = re.compile(r"[\u3400-\u9fff]|[A-Za-z]+(?:[’'-][A-Za-z]+)*|[0-9]+")

SPECIAL = re.compile(r'[\d@%％#/\\“”《》()（）_+<>=&\[\]{}]|[A-Za-z]\.[A-Za-z]')
CODE = re.compile(r'(?i)(?:\b(?:https?://|www\.)\S+|[a-z0-9]+(?:[._+\\/@:-][a-z0-9]+)+|[a-z0-9]*\d[a-z0-9]*|[a-z]+[+#]+)')
NEG = re.compile(r"没有|不用|不要|不|未|莫|无|别|禁|停|勿|否|非|没|甭|仅|只|必须|不能")
NUMBER = re.compile(r"[零一二三四五六七八九十百千万亿两点分秒年月日号时百分之]+")
HAN_ONE = re.compile(r"[\u3400-\u9fff]\Z")


def _matching(a, b):
    """Map exact occurrences in order. A repeated word elsewhere is no vote."""
    result = {}
    for i, k, n in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        result.update((i+t, k+t) for t in range(n))
    return result


def _confidence(words, trace):
    # SentencePiece can split an English word into many pieces. Pool the
    # probabilities only over pieces which really contributed to this word.
    if not trace:
        return {}
    text, spans = [], []
    for top in trace:
        if not top:
            continue
        text.append(top[0][0])
        spans += [top]*len(top[0][0])
    ms = list(TOKEN.finditer(''.join(text)))
    surface = [m[0].casefold() for m in ms]
    mapping = dict(enumerate(range(len(surface)))) if surface == words else _matching(words, surface)
    result = {}
    for i,j in mapping.items():
        m = ms[j]
        entries = spans[m.start():m.end()]
        conf = sum(x[0][1] for x in entries) / len(entries)
        others = {w.casefold().strip(): p for w,p in entries[0][1:]} if len(entries)==1 else {}
        result[i] = (conf,others)
    return result


def _support(mapping, confidence, i, j):
    if i == j:
        return 0.
    return sum(.55+.45*confidence.get(mapping[p],(.6,{}))[0]
               for p in range(i,j) if p in mapping)/(j-i)


def _protected(formatted, glossary):
    spans = [m.span() for m in CODE.finditer(formatted)]
    for term in re.split(r'[、,，\n]',glossary):
        term = term.strip()
        if term:
            spans.extend(m.span() for m in re.finditer(re.escape(term), formatted, re.I))
    return spans


def _loop(words):
    return any(len(words) >= 4*n and any(words[i:i+n]*4 == words[i:i+4*n]
               for i in range(len(words)-4*n+1)) for n in (1,2,3))


def alternatives(winner, first, formatted, glossary='', witness=''):
    """Small Chinese conflicts for the user's local, sentence-level rescoring.

    No unrestricted rewrite. These candidates must have been decoded from
    this exact audio by one of the two full recognizers.
    """
    tokens = list(TOKEN.finditer(winner))
    base = [x[0].casefold() for x in tokens]
    if not 4<=len(tokens)<=108:
        return []
    anchors = [w.casefold() for w in TOKEN.findall(witness)]
    held = _matching(base,anchors)
    protected = _protected(winner,glossary)
    result = []
    for version in (first,formatted):
        source = [x.casefold() for x in TOKEN.findall(version)]
        match = SequenceMatcher(None,base,source,autojunk=False)
        if match.ratio()<.57:
            continue
        support = _matching(source,anchors)
        for tag,i,j,k,l in match.get_opcodes():
            if tag!='replace' or j-i!=l-k or j-i>3:
                continue
            a,b = tokens[i].start(),tokens[j-1].end()
            old,new = winner[a:b],''.join(source[k:l])
            if (len(old)!=len(new) or not all(HAN_ONE.fullmatch(w) for w in old+new)
                    or NEG.search(old+new) or NUMBER.search(old+new)
                    or any(s<b and a<t for s,t in protected)):
                continue
            votes = sum(p in support for p in range(k,l))-sum(p in held for p in range(i,j))
            proposal = (a,old,new,votes)
            if proposal not in result:
                result.append(proposal)
            if len(result)>=4:
                return result
    return result


def combine(first, formatted, glossary='', *, fire=(), witness='', ctc=(), truncated=False, noisy=False):
    """Retain formatting and align independent ASR hypotheses span by span."""
    if not first or not formatted:
        return formatted or first
    left = list(TOKEN.finditer(first))
    right = list(TOKEN.finditer(formatted))
    if not right:
        return first
    words = [m[0] for m in left]
    a = [w.casefold() for w in words]
    b = [m[0].casefold() for m in right]
    if not a or a == b:
        return formatted
    c = [w.casefold() for w in TOKEN.findall(witness)]
    fa, sc = _confidence(a, fire), _confidence(c, ctc)
    ac, bc = _matching(a,c), _matching(b,c)
    matcher = SequenceMatcher(None,a,b,autojunk=False)
    ratio = matcher.ratio()
    # When persistent noise obscures a word, the speech decoder's local
    # evidence deserves more weight than two confident language completions.
    acoustic = noisy and bool(fa) and not truncated and bool(HAN.search(first)) and ratio>=.46
    if _loop(b) and not _loop(a) and not truncated and not SPECIAL.search(formatted) and len(ac)>=.8*len(a):
        return first.rstrip('。！？') + (formatted[-1] if formatted[-1] in '。！？' else '')
    if ratio < .32 and not (len(ac)>=max(2,.75*len(a)) and len(bc)<.45*len(b)):
        return formatted
    protected = _protected(formatted, glossary)
    edits = []
    for tag,i,j,k,l in matcher.get_opcodes():
        # Do not erase words heard only by the contextual decoder.
        if tag == 'equal' or i==j:
            continue
        src, dst = ''.join(a[i:j]), ''.join(b[k:l])
        lo = right[k].start() if k<len(b) else right[-1].end()
        hi = right[l-1].end() if k<l else lo
        if k==l and k:
            lo = hi = right[k-1].end()
        if any(start < hi and lo < end for start,end in protected):
            continue
        if SPECIAL.search(formatted[lo:hi]) or SPECIAL.search(first[left[i].start():left[j-1].end()]):
            continue
        if k==l and ((NUMBER.fullmatch(src) and any(w.isdigit() for w in b[max(0,k-1):k+1])) or
                     any(ch in formatted[lo:lo+1] for ch in ':/._@#')):
            continue
        if truncated and j==len(a):
            continue
        if _loop(a[max(i-3,0):min(j+3,len(a))]):
            continue
        f = sum(fa.get(h,(.75,{}))[0] for h in range(i,j))/(j-i)
        # A runner-up on the same acoustic prefix can favor the formatted word.
        alternative = sum(fa.get(h,(0,{}))[1].get(w,0)
                          for h,w in zip(range(i,j),b[k:l]))/max(1,l-k)
        support = _support(ac,sc,i,j)
        other = _support(bc,sc,k,l)
        if j-i == l-k:
            for u,v in zip(range(i,j),range(k,l)):
                if u in ac:
                    other += sc.get(ac[u],(0,{}))[1].get(b[v],0)/(j-i)
                if v in bc:
                    support += sc.get(bc[v],(0,{}))[1].get(a[u],0)/(j-i)
        difference = support-other
        has_cn = HAN.search(src)
        bilingual = has_cn and any(w.isascii() for w in a[i:j])
        if NEG.findall(dst) and NEG.findall(dst)!=NEG.findall(src):
            # Never erase an actual negative command. A single syllable in
            # an English loanword may be rendered as a Chinese negative.
            if not (bilingual and NEG.findall(dst)==['不'] and support>=.56 and
                    difference>.27 and f>.64 and not any(t in dst for t in ('不要','不能','不是','不用'))):
                continue
        if k==l:
            # FireRed heard an extra span. Favor high-confidence, well-anchored
            # speech, requiring stronger corroboration for long or English gaps.
            if not has_cn and support<.55:
                continue
            if (ratio<.48 or j-i>4 or f<.52) and support<.60:
                continue
            if (j-i>9 or (f<.32 and support<.85)) and support<.92:
                continue
            if not c and j-i>3:
                continue
        else:
            if ratio<.5 and difference<.65:
                continue
            if not has_cn and not HAN.search(dst):
                if (difference<.65 or f<.60 or src==dst or j-i!=l-k or dst.startswith(src) or
                        right[k][0][:1].isupper() or src.rstrip('s')==dst.rstrip('s')):
                    continue
            # A contraction or hyphen is part of an English token. It must
            # not block recovery of an entire independently confirmed phrase.
            if (not re.sub("[’'-]","",dst).isalpha() or (not HAN.search(dst) and has_cn
                                      and difference<.45 and f<.85)):
                continue
            # Do not shorten a phrase on a split vote or change a negation
            # on the strength of one unsupported guess.
            stable_shorter = (acoustic and j-i>=2 and f>.91 and alternative<.05 and other<.30
                              and l-k<=j-i+2 and not NUMBER.fullmatch(dst))
            if ((l-k>j-i and has_cn and difference<.58 and not stable_shorter
                 and not (acoustic and bilingual and f>.51))
                    or (NEG.search(src) and support<.55)):
                continue
            if (j-i>l-k+3 or max(j-i,l-k)>6) and support<.72:
                continue
            if difference<-.28 and not (acoustic and f-alternative>.76 and l-k<=j-i):
                continue
            if difference<.38 and f-alternative<(.27 if acoustic else .42):
                continue
        pieces = []
        for w in words[i:j]:
            value = w.lower() if w.isascii() and len(w)>2 else w
            if w.isascii():
                value = next((t.strip() for t in glossary.split('、') if t.strip().casefold()==w.casefold()),value)
            if pieces and (value[0].isascii() or pieces[-1][-1].isascii()):
                pieces.append(' ')
            pieces.append(value)
        value = ''.join(pieces)
        if lo and formatted[lo-1].isalnum() and (value[0].isascii() or formatted[lo-1].isascii()):
            value = ' ' + value
        if hi<len(formatted) and formatted[hi].isalnum() and (value[-1].isascii() or formatted[hi].isascii()):
            value += ' '
        edits.append((lo,hi,value))
    for lo,hi,value in reversed(edits):
        formatted = formatted[:lo]+value+formatted[hi:]
    return formatted.strip()
