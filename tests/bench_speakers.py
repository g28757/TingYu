"""Paired single- vs multi-enrollment screening using only local public ASCEND clips.

Use the same indices for each run. No microphone, ASR service or personal data.
The metric is gate acceptance, not word accuracy or speaker authentication.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--code", type=Path, default=ROOT)
parser.add_argument("--multi", action="store_true")
parser.add_argument("--detail",action="store_true",help="Measure active frame coverage of foreground speech")
parser.add_argument("--data",type=Path,default=ROOT/"work"/"isolation"/"data")
parser.add_argument("--offset",type=int, default=19)
parser.add_argument("--rounds",type=int, default=1)
parser.add_argument("--speakers",nargs="+",default=["3","12","17","20"])
parser.add_argument("--cases",nargs="+",default=["clean","short","quiet","mix","other","other_short"])
args = parser.parse_args()
sys.path.insert(0,str(args.code.resolve()))
import isolation as iso
import voiceprint
from stream import Segmenter, Detector

data = json.loads((args.data/"index.json").read_text("utf8"))
RATE = 16000


def clip(speaker,i):
    source = data[speaker][i]
    x = np.load(args.data/(source["name"]+".npy")).astype("f")
    x -= x.mean()
    return x * (.042 / x.std())


def band(x, hz=3500):
    f = np.fft.rfftfreq(len(x), 1/RATE)
    w = np.clip((f-100)/120,0,1) * np.clip((hz+150-f)/150,0,1)
    return np.fft.irfft(np.fft.rfft(x)*w,n=len(x)).astype("f")


def strongest(x,n):
    if n >= len(x):
        return x
    power = np.cumsum(x*x, dtype="d")
    at = np.argmax(power[n:] - power[:-n])
    return x[at:at+n]


def evaluate(vad, ref, x, target=None):
    selector = iso.Selector("mine",SimpleNamespace(load=lambda:ref))
    final, scanned = [], []
    preview = []
    def check(audio, start):
        scanned.append(len(audio))
        kept = selector.screen(audio, start=start) if hasattr(selector,"match_audio") else selector.screen(audio)
        if kept.size:
            final.append((start,kept))
    def draft(audio):
        if selector.screen(audio,True).size:
            preview.append(1)
    extra = {"protected":True} if hasattr(iso,"MIN_PROOF") else {}
    detector = Segmenter(vad, draft, check, positioned=True,**extra)
    for start in range(0,len(x),320):
        part = selector.feed(x[start:start+320])
        if part.size:
            detector.accept(part)
    detector.accept(selector.feed((),True))
    detector.finish()
    if not final and hasattr(selector, "recover"):
        final.extend(selector.recover(vad))
    out = np.zeros_like(x)
    for start, part in final:
        out[start:start+len(part)] = part[:len(x)-start]
    detail = {}
    if args.detail:
        t = target if target is not None else x
        def power(y):
            return np.mean(y[:len(y)//320*320].reshape(-1,320)**2,axis=1)
        p = power(t)
        active = np.flatnonzero(p > .026*np.percentile(p,95))
        kept = power(out)[active] > np.maximum(1.e-10,.0016*p[active])
        detail.update(active=len(active), retained=int(kept.sum()),
                      edges=int(kept[:7].sum()+kept[-7:].sum()),edge_count=min(len(active),7)*2)
    return dict(**detail,ok=int(bool(final)),preview=int(bool(preview)),vad=len(scanned),
                coverage=round(np.count_nonzero(out)/len(x),3))


def main():
    totals, counts = Counter(), Counter()
    start = time.monotonic()
    vad = Detector()
    for n,speaker in enumerate(args.speakers):
        raw = [np.r_[clip(speaker,i),clip(speaker,i+1)] for i in (0,2,4)]
        ref = voiceprint.enroll(raw[0])
        if args.multi:
            ref = voiceprint.combine([ref,voiceprint.enroll(raw[1]),voiceprint.enroll(band(raw[2]))])
        for j in range(args.rounds):
            index = args.offset + 4*j
            other = args.speakers[(n+1+j%(len(args.speakers)-1))%len(args.speakers)]
            a = strongest(clip(speaker,index),RATE*3)
            b = strongest(clip(other,index+2),RATE*3)
            m = min(len(a),len(b))
            noise = np.random.default_rng(4517+j).normal(size=len(a)).astype("f")
            tests = {"clean":a,"short":strongest(a,9600),"quiet":band(a)*.016 + noise*.000025,
                     "mix":band(a[:m]+.61*b[:m],6400),"other":b,"other_short":strongest(b,9600),
                     "quick":np.interp(np.arange(0,len(a),1.12),np.arange(len(a)),a).astype("f"),
                     "other_band":band(b),"brief":strongest(a,14560),
                     "tiny":strongest(a,4000),"other_tiny":strongest(b,4000),
                     "word":strongest(a,6400),"other_word":strongest(b,6400),
                     "other_fast":np.interp(np.arange(0,len(b),1.12),np.arange(len(b)),b).astype('f')}
            for case in args.cases:
                result = evaluate(vad,ref,tests[case],a[:m] if case=="mix" else None)
                print(json.dumps(dict(speaker=speaker,index=index,case=case,**result)),flush=True)
                counts[case] += 1
                totals[case] += result["ok"]
    for case in args.cases:
        print(case,totals[case],"/",counts[case],file=sys.stderr)
    print("Seconds",round(time.monotonic()-start,1),file=sys.stderr)


if __name__=="__main__":
    main()
