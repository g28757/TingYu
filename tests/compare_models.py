"""Evaluate local ASR on a supplied manifest of 16 kHz mono samples. No microphone."""
from pathlib import Path
import argparse
import json
import re
import statistics
import sys
import time
import unicodedata
import wave

import numpy as np
from opencc import OpenCC

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import engine
import ipc

CONVERT = OpenCC('t2s')


def tokenize(s):
    s = unicodedata.normalize('NFKC', CONVERT.convert(s)).casefold()
    return re.findall(r"[\u3400-\u9fff]|[a-z]+(?:'[a-z]+)?|[0-9]+", s.replace("’", "'"))


def distance(a, b):
    row = list(range(1 + len(b)))
    for i, x in enumerate(a, 1):
        out = [i]
        for j, y in enumerate(b, 1):
            out.append(min(1+out[-1], 1+row[j], row[j-1]+int(x != y)))
        row = out
    return row[-1]


def read(path):
    with wave.open(str(path), 'rb') as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1,16000,2)
        return np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(np.float32)/32768


def report(rows):
    for group in ('zh', 'mix', 'en', 'zh+mix', 'all'):
        sub = [r for r in rows if group == 'all' or r['kind'] in group.split('+')]
        if not sub:
            continue
        units = sum(r['units'] for r in sub)
        errors = sum(r['edits'] for r in sub)
        timing = ''
        if all(r['seconds'] is not None for r in sub):
            timing = f"median {statistics.median(r['seconds'] for r in sub):.3f}s"
        print(group, len(sub), f'{errors}/{units} = {errors/units:.2%}', timing)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('model')
    cli.add_argument('manifest', type=Path)
    cli.add_argument('--out', type=Path)
    cli.add_argument('--language', default='auto')
    cli.add_argument('--threads', type=int)
    cli.add_argument('--prompt', default='')
    cli.add_argument('--drafts', type=Path)
    cli.add_argument('--words-only', action='store_true')
    cli.add_argument('--normalize-draft', action='store_true')
    cli.add_argument('--limit', type=int, default=0)
    cfg = cli.parse_args()
    records = json.loads(cfg.manifest.read_text(encoding='utf-8-sig'))
    t0 = time.perf_counter()
    if cfg.model=='cohere':
        from cohere import Cohere
        folder = ROOT/'models'/'cohere'
        if not folder.exists():
            folder = ROOT/'work'/'cohere'
        candidate = Cohere(folder, threads=cfg.threads or 6)
        def transcribe(x):
            return candidate.transcribe(x, language=cfg.language)
    elif cfg.model=='fire':
        from firered import FireRed
        transcribe = FireRed(ROOT/'models'/'fire', threads=cfg.threads or 8).transcribe
    elif cfg.model=='refine':
        drafts = {r['file']: r['prediction'] for r in json.loads(cfg.drafts.read_text(encoding='utf8'))}
        def transcribe(x):
            hint = drafts[row['file']]
            if cfg.normalize_draft:
                hint = re.sub(r"[A-Z]{3,}",lambda m:m[0].lower(),hint) if re.search('[一-龥]',hint) else ''
            if cfg.words_only:
                terms = list(dict.fromkeys(re.findall(r"[A-Za-z]+(?:['-][A-Za-z]+)*",hint)))
                hint = '、'.join(terms)
            return ipc.request('final',engine.packet(x,cfg.prompt+hint[:150]))['text']
    elif cfg.model=='guided':
        def transcribe(x):
            preview=ipc.request('preview',engine.packet(x))['text']
            terms = list(dict.fromkeys(re.findall(r"[A-Za-z]+(?:['-][A-Za-z]+)*",preview)))
            hint = cfg.prompt + '、'.join(terms)
            return ipc.request('final',engine.packet(x,hint))['text']
    else:
        def transcribe(x):
            data = engine.packet(x,cfg.prompt) if cfg.model=='qwen' else engine.packet(x,cfg.prompt,model=cfg.model)
            result = ipc.request('final',data)
            if result['source'] != cfg.model:
                raise RuntimeError(f"Unexpected fallback to {result['source']}")
            return result['text']
    print('ready',cfg.model,round(time.perf_counter()-t0,3),flush=True)
    rows = []
    for row in records[:cfg.limit or None]:
        audio = read(cfg.manifest.parent/row['file'])
        if cfg.model in ('cohere','fire'):
            audio = np.frombuffer(engine.packet(audio)[2:],dtype='<i2').astype('f')/32768
        start = time.perf_counter()
        pred = CONVERT.convert(transcribe(audio))
        elapsed = time.perf_counter()-start
        ref = tokenize(row['text'])
        edits = distance(ref,tokenize(pred))
        result = dict(file=row['file'], kind=row['kind'],units=len(ref),edits=edits,
                      prediction=pred,seconds=round(elapsed,4),duration=len(audio)/16000)
        print(result['file'], result['kind'],round(elapsed,2),edits,len(ref),flush=True)
        rows.append(result)
        if cfg.out:
            cfg.out.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    report(rows)


if __name__=='__main__':
    main()
