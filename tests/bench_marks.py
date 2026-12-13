"""Offline BZNSYP benchmark. No user recordings, no microphone."""
from pathlib import Path
import json,sys, re, difflib
from collections import Counter
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from frontend import FrontEnd
from engine import packet
from sense import Preview
import punctuation,prosody

def normalized(text):
    words=[]; labels={}
    for t in re.findall(r'[\u3400-\u9fff]|[a-zA-Z]+|\d+|[，。？！、；]',text):
        if t in '，。？！、；':
            if words:
                labels[len(words)-1]=t
        else:
            words.append(t.lower())
    return words,labels


def question(text):
    return text.rstrip('”’」』」》" ').endswith(('？','?'))


def test():
    base=ROOT/'work/prosody'
    cache=ROOT/'work/retention/marks.json'
    ticks=json.loads(cache.read_text('utf8')) if cache.exists() else {}
    aux=None
    for name in ('human-out','extra'):
        cases=list(map(json.loads,(base/(name+'.jsonl')).read_text(encoding='utf8').splitlines()))
        allstats={k:Counter() for k in ('base','punct','tone')}
        for case in cases:
            s=case['asr']
            ref=case['w']
            audio=FrontEnd().process(np.pad(np.load(base/'baker'/(case['name']+'.npy')),(3200,2400)))
            audio=np.frombuffer(packet(audio)[2:],dtype='<i2').astype('f')/32768
            if case['name'] not in ticks:
                aux=aux or Preview(ROOT/'models'/'sense', ROOT/'work/retention/cache', 'NPU')
                aux.transcribe(audio)
                ticks[case['name']]=aux.ticks
            t=punctuation.refine(s,audio,ticks[case['name']])
            for key,value in [('base',s),('punct',t),('tone',prosody.refine(t,audio,context=True))]:
                stats=allstats[key]
                if value!=s:
                    stats.update(edits=1)
                a,lk=normalized(ref)
                b,rk=normalized(value)
                assert normalized(s)[0]==b
                stats.update(final=int(question(ref)==question(value)),cases=1)
                for i,j,n in difflib.SequenceMatcher(None,a,b,autojunk=False).get_matching_blocks():
                    for d in range(n-1):
                        old,new=lk.get(i+d),rk.get(j+d)
                        stats.update(tp=int(old is not None and new==old),guess=int(new is not None),gold=int(old is not None))
        cache.write_text(json.dumps(ticks,ensure_ascii=False),encoding='utf8')
        for k,v in allstats.items():
            print(name,k,dict(v),flush=True)

if __name__=='__main__':
    test()
