"""Punctuation-only CT-Transformer with CTC timing and measured pause support."""
from __future__ import annotations
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
import logging
import re
import threading

import numpy as np

_TOK = re.compile(r"[\u3400-\u9fff]|[a-zA-Z]+(?:['’\-][a-zA-Z]+)*|[0-9]+(?:[.][0-9]+)*")
_PROTECTED = re.compile(r"(?i)(?:https?://|www\.)[^\s\u3400-\u9fff]+|"
                        r"[a-z0-9]+(?:[._\\/@:+\-][a-z0-9]+)+|[a-z]+[+#]+|"
                        r"[\d]+(?:[./:年月日点时分秒%-]\d+)*[%％]?|[\x60][^\x60]*[\x60]")
_QUESTION = re.compile(r"吗|么|呢|嘛|什么|怎么|多少|能不能|可不可以|有没有|是否|哪[儿里个]|为什么|是不是|"
                       r"(?i:\b(?:can|could|would|should|when|why|where|how|what|which|do|does|did|is|are)\b)")
_lock = threading.Lock()


class Model:
    def __init__(self):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning","0")
        self.net = ort.InferenceSession(str(Path(__file__).with_name("models")/"learning"/"punct.int8.onnx"),
                                        sess_options=options,providers=["CPUExecutionProvider"])
        meta = self.net.get_modelmeta().custom_metadata_map
        if meta["punctuations"]!="<unk>|_|，|。|？|、" or meta["model_type"]!="ct_transformer":
            raise ValueError("Unexpected punctuation metadata")
        self.tokens = {w:i for i,w in enumerate(meta["tokens"].split('|'))}
        self.unk = self.tokens[meta["unk_symbol"]]

    def predict(self, words):
        x = np.asarray([[self.tokens.get(w,self.unk) for w in words]],dtype=np.int32)
        y = self.net.run(None,{"inputs":x,"text_lengths":np.asarray([len(words)],'i')})[0][0]
        p = np.exp(y - y.max(1,keepdims=True))
        return p / p.sum(1,keepdims=True)


@lru_cache(maxsize=1)
def _model():
    try:
        return Model()
    except Exception as exc:
        logging.warning("Punctuation unavailable: %s",type(exc).__name__)
        return None


def warmup():
    with _lock:
        return _model() is not None


def _pauses(words, ticks, audio):
    if not ticks or audio is None or len(audio)<1600:
        return set()
    heard = [(w.casefold(),ms) for token,ms in ticks for w in _TOK.findall(token)]
    matches = SequenceMatcher(None,words,[w for w,_ in heard],autojunk=False)
    anchors = {i+t:heard[j+t][1] for i,j,n in matches.get_matching_blocks() for t in range(n)}
    n = len(audio)//160
    energy = np.mean(audio[:n*160].reshape(-1,160)**2,1)
    threshold = max(1.e-10,.009*np.percentile(energy,90))
    quiet = set()
    for i,ms in anchors.items():
        end = anchors.get(i+1,ms)
        if 290<=end-ms<=2200:
            lo,hi = max(0,int(ms)//10),min(n,int(end)//10)
            if hi-lo>12 and np.any(np.convolve((energy[lo:hi]<threshold).astype('i'),
                                               np.ones(12,'i'),'valid')==12):
                quiet.add(i)
    return quiet


def refine(text, audio=None, ticks=(), glossary=''):
    if not text or len(text)>480 or '\n' in text:
        return text
    tokens = list(_TOK.finditer(text))
    if not 4<=len(tokens)<=192:
        return text
    if not warmup():
        return text
    words = [m[0].casefold() for m in tokens]
    scores = _model().predict(words)
    gaps = _pauses(words,ticks,audio)
    spans = [m.span() for m in _PROTECTED.finditer(text)]
    for term in re.split('[、,，]',glossary):
        if term.strip():
            spans.extend(m.span() for m in re.finditer(re.escape(term.strip()),text,re.I))
    chinese = bool(re.search(r'[\u3400-\u9fff]',text))
    marks = "  ，。？、" if chinese else "  ,.?,"
    edits = []
    last = -1
    for i,m in enumerate(tokens):
        end = i+1==len(tokens)
        stop = m.end()
        gap = text[stop:(len(text) if end else tokens[i+1].start())]
        if gap.strip():
            # Literal punctuation stays in place, including all code and
            # named entities. Only consider a very clear question at the end.
            if gap.strip() in ("。",".","，",",","?","？","！","!"):
                last = i
            if (end and gap in ("。",".") and scores[i,4]>=.90 and
                    _QUESTION.search(text[-70:]) and not any(a<stop<=b for a,b in spans)):
                edits.append((stop,stop+1,marks[4]))
            elif (not end and gap in ("，",",") and scores[i,4]>=.91 and
                  re.search(r'(吗|么|呢|嘛|是不是|行不行|好不好)$',text[:stop]) and
                  not any(a<stop<b for a,b in spans)):
                edits.append((stop,stop+1,marks[4]))
            continue
        if any(a<stop<b or (end and stop==b) for a,b in spans):
            continue
        if not end and (words[i].isdigit() or words[i+1].isdigit()):
            continue
        tag = int(np.argmax(scores[i]))
        if tag<2:
            continue
        confidence = float(scores[i,tag])
        if end:
            if tag not in (3,4) or len(words)<5 or confidence<(.90 if tag==4 else .94):
                continue
            if tag==4 and not _QUESTION.search(text[-70:]):
                continue
        else:
            if i-last<2 or i>=len(words)-2:
                continue
            if words[i].isascii() and words[i+1].isascii() and (not gap or chinese):
                continue
            limit = {2:.89,3:.954,4:.91,5:.92}[tag]
            if i not in gaps and tag!=4 and text[-1] in '。！？?!.' and re.search(r'[，。？！、,?!]',text[:-1]):
                limit = max(limit,.985)
            if confidence < limit-(.19 if i in gaps else 0):
                continue
            if tag==4 and not _QUESTION.search(text[max(0,stop-46):stop]):
                continue
        edits.append((stop,stop,marks[tag]))
        last = i
    for lo,hi,mark in reversed(edits):
        text = text[:lo]+mark+text[hi:]
    return text
