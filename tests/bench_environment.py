"""Public ASR stress test: identical speech and background, old and new processing."""
from bench_retention import *
from bench_audio import degrade
import hashlib
import win32api,win32process
from importlib.util import spec_from_file_location,module_from_spec


def scene(x,key,name):
    if name in ("white","fan","far","keyboard","clean"):
        return degrade(x,key,name)
    x = degrade(x,key,"clean")
    x = x*.045/np.std(x)
    if name=="echo":
        return x+.42*np.pad(x[:-1613],(1613,0))
    if name=="collar":
        rng = np.random.default_rng(int(hashlib.sha256(key.encode()).hexdigest()[:8],16))
        wind = np.convolve(rng.normal(size=len(x)),np.ones(180),mode="same")
        for i in range(9100,len(x)-2300,23000):
            burst = .31*rng.normal(size=2200)+.017*wind[i:i+2200]
            x[i:i+2200] += burst*np.exp(-np.arange(2200)/460)
        return np.clip(x,-.995,.995).astype('f')
    if name=="moving":
        a = degrade(x[6400:-11200],key,"white")
        b = degrade(x[6400:-11200],key,"fan")
        scale = np.linspace(0,1,len(x))
        return (a*(1.-scale)+b*scale).astype('f')
    raise ValueError(name)


def run():
    import acoustics,frontend,language
    from engine import Engine,Qwen,FireRed,packet
    from sense import Preview
    from personal import Plan
    from learning import Learning
    import fusion
    spec=spec_from_file_location("original",WORK/"before"/"fusion.py")
    old=module_from_spec(spec)
    spec.loader.exec_module(old)
    win32process.SetPriorityClass(win32api.GetCurrentProcess(),win32process.BELOW_NORMAL_PRIORITY_CLASS)
    fire=FireRed(ROOT/'models'/'fire',threads=5)
    aux=Preview(ROOT/'models'/'sense',WORK/'cache','NPU')
    model=Qwen(ROOT/'models'/'qwen','GPU')
    plan=Plan({},Learning())
    data=WORK/'environment.jsonl'
    done={(r["name"],r["file"]) for r in map(json.loads,data.read_text(encoding='utf8').splitlines())} if data.exists() else set()
    start=time.perf_counter()
    with data.open("a",encoding="utf8") as f:
        for name in ("clean","echo","fan","white","collar","moving","far","keyboard"):
            for i,(r,audio) in enumerate(rows(False)):
                if i not in [1,8,18,25,37,49,62,68]:
                    continue
                if (name,r["file"]) in done:
                    continue
                dry=scene(audio,r["file"],name)
                dry=np.frombuffer(packet(dry)[2:],'<i2').astype("f")/32768
                before=frontend.conditional(dry)
                new=acoustics.second_view(dry)
                a=CONVERT.convert(fire.transcribe(dry))
                b=CONVERT.convert(model.transcribe(before))
                c=CONVERT.convert(aux.transcribe(new))
                d=CONVERT.convert(model.transcribe(new)) if not np.array_equal(before,new) else b
                first=old.combine(a,b)
                second=fusion.combine(a,d,fire=fire.evidence,witness=c,ctc=aux.evidence,truncated=fire.truncated,
                                      noisy=acoustics.noisy(dry))
                choices=fusion.alternatives(second,a,d,"",c)
                last=language.rerank(second,choices,plan,new,aux.ticks)
                obj=dict(file=r["file"],name=name,ref=r["text"],old=first,new=last,fire=a,base=b,alternate=d,
                         witness=c,ctc=aux.evidence,prob=fire.evidence)
                f.write(json.dumps(obj,ensure_ascii=False)+'\n')
                f.flush()
            print(name,"done",round(time.perf_counter()-start,2),flush=True)


def report():
    import acoustics, fusion, language
    from personal import Plan
    from learning import Learning
    samples = {r['file']:x for r,x in rows(False)}
    plan = Plan({},Learning())
    data=list(map(json.loads,(WORK/'environment.jsonl').read_text(encoding='utf8').splitlines()))
    for d in data:
        audio=scene(samples[d["file"]],d["file"],d["name"])
        a,b,c=d['fire'],d['alternate'],d['witness']
        second=fusion.combine(a,b,fire=d['prob'],witness=c,ctc=d['ctc'],noisy=acoustics.noisy(audio))
        d['new']=language.rerank(second,fusion.alternatives(second,a,b,"",c),plan,audio,())
    for name in [*dict.fromkeys(r["name"] for r in data),"all"]:
        part=[r for r in data if name=="all" or r["name"]==name]
        print(name,len(part),*(np.sum([edits(tokenize(r["ref"]),tokenize(r[k])) for r in part],axis=0).tolist()
                                    for k in ("old","new")))


if __name__=='__main__':
    if '--capture' in sys.argv:
        run()
    report()
