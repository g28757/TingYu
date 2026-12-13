"""Reproducible public ASCEND ablation. Reads no microphone or application data."""
from pathlib import Path
import argparse
import json
import sys
import time
from collections import Counter
import numpy as np
from compare_models import ROOT, read, tokenize, CONVERT

WORK = ROOT/'work'/'retention'
EVAL = ROOT/'work'/'eval'
DATA = ROOT/'work'/'isolation'/'data'


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def rows(extra):
    from engine import packet
    def wire(x):
        return np.frombuffer(packet(x)[2:],dtype='<i2').astype("f")/32768
    seen = set()
    for i, name in enumerate(('manifest','holdout','blind','audit')):
        suffix = str(i+1) if i else ''
        for ref,q,f in zip(load(EVAL/(name+'.json')),load(EVAL/('qwen'+suffix+'.json')),
                           load(EVAL/('fire'+suffix+'.json')), strict=True):
            assert ref['file'] == q['file'] == f['file']
            seen.add(Path(ref['file']).stem)
            if not extra:
                yield dict(**ref, group=name, q=q['prediction'], old_fire=f['prediction']), wire(read(EVAL/ref['file']))
    if extra:
        for who,items in load(DATA/'index.json').items():
            if len(items) < 100:
                continue
            chosen = [x for x in items[6:] if x['name'].split('_',1)[1] not in seen and
                      7200 <= x['n'] <= 172800 and x['lang'] in ('zh','mixed')]
            for kind in ('zh','mixed'):
                subset = [x for x in chosen if x['lang'] == kind]
                for i in np.linspace(0,len(subset)-1,min(12,len(subset)),dtype=int):
                    x = subset[i]
                    yield dict(file=x['name'],text=x['word'],group='extra',kind=kind[:3]), wire(np.load(DATA/(x['name']+'.npy')).astype('f'))


def capture(path, extra=False, device='CPU', qdevice='CPU'):
    import win32api, win32process
    from firered import FireRed
    from sense import Preview
    from engine import Qwen
    win32process.SetPriorityClass(win32api.GetCurrentProcess(), win32process.BELOW_NORMAL_PRIORITY_CLASS)
    fire = FireRed(ROOT/'models'/'fire',threads=8)
    sense = Preview(ROOT/'models'/'sense', WORK/'cache', device)
    qwen = Qwen(ROOT/'models'/'qwen', qdevice) if extra else None
    done = {json.loads(x)['file'] for x in path.read_text(encoding='utf8').splitlines()} if path.exists() else set()
    start = time.perf_counter()
    with path.open('a',encoding='utf8') as out:
        for i,(row,audio) in enumerate(rows(extra)):
            if row['file'] in done:
                continue
            if qwen:
                row['q'] = CONVERT.convert(qwen.transcribe(audio))
            row['fire'] = CONVERT.convert(fire.transcribe(audio))
            row.setdefault('old_fire',row['fire'])
            row['p'] = fire.evidence
            row['limited'] = fire.truncated
            row['c'] = CONVERT.convert(sense.transcribe(audio))
            row['s'] = sense.evidence
            row['ticks'] = sense.ticks
            row['seconds'] = round(len(audio)/16000,3)
            out.write(json.dumps(row,ensure_ascii=False)+'\n')
            out.flush()
            if i % 8 == 0:
                print(i+1, round(time.perf_counter()-start,1),flush=True)


def edits(ref, hyp):
    # Minimum edit alignment, breaking ties in favor of substitutions.
    prev = [(i,0,i,0) for i in range(len(hyp)+1)]
    for i,x in enumerate(ref,1):
        row = [(i,i,0,0)]
        for j,y in enumerate(hyp,1):
            a,d,k,s = prev[j-1]
            b,u,v,t = prev[j]
            c,h,l,w = row[j-1]
            row.append(min((a+(x!=y),d,k,s+(x!=y)),(b+1,u+1,v,t),(c+1,h,l+1,w),key=lambda x:(x[0],x[1]+x[2])))
        prev = row
    return np.array((*prev[-1],len(ref)))


def score(path, show=False):
    from fusion import combine, alternatives
    from acoustics import noisy
    from personal import Plan
    from learning import Learning
    from language import rerank
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location('old', WORK/'before'/'fusion.py')
    old = module_from_spec(spec)
    spec.loader.exec_module(old)
    stats = {}
    plan=Plan({},Learning())
    for x,(refrow,audio) in zip(map(json.loads,path.read_text(encoding='utf8').splitlines()),
                               rows(path.name.startswith('extra')),strict=True):
        assert refrow['file']==x['file']
        base = old.combine(x['old_fire'],x['q'])
        new = combine(x['fire'],x['q'],fire=x['p'],witness=x['c'],ctc=x['s'],truncated=x['limited'],noisy=noisy(audio))
        choices = alternatives(new,x['fire'],x['q'],'',x['c'])
        new = rerank(new,choices,plan,audio,x['ticks'])
        ref = tokenize(x['text'])
        for k,value in [('qwen',x['q']),('fire',x['fire']),('sense',x['c']),('old',base),('new',new)]:
            metrics = edits(ref,tokenize(value))
            for group in ('all',x['kind']):
                stats.setdefault((group,k),np.zeros(5,int))[:] += metrics
        if show and base!=new:
            print(x['file'],edits(ref,tokenize(base))[0],metrics[0],x['text'], '|',base,'|',new,'|',x['c'])
    for (group,k),v in stats.items():
        if group=='all' or k in ('new','old'):
            print(group,k, v.tolist(), f'{v[0]/v[-1]:.2%}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--capture', action='store_true')
    parser.add_argument('--extra', action='store_true')
    parser.add_argument('--show', action='store_true')
    parser.add_argument('--sense',default='CPU')
    parser.add_argument('--qwen',default='CPU')
    args = parser.parse_args()
    path = WORK/('extra-wire.jsonl' if args.extra else 'public-wire.jsonl')
    if args.capture:
        capture(path,args.extra,args.sense,args.qwen)
    else:
        score(path,args.show)
