"""Compare acoustic front ends with identical VAD cuts and both independent recognizers."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
import numpy as np

from bench_audio import ROOT, engine, degrade, read, segment, Detector, tokenize, distance, join_parts
from frontend import FrontEnd, spectral
from fusion import combine

directory = ROOT / "work" / "eval"


def scores(rows, modes):
    modes = [label for label in modes if all(label in r['outputs'] for r in rows)]
    for family in ('zh+mix','en','all'):
        subset = [r for r in rows if family == 'all' or r['kind'] in family.split('+')]
        if not subset:
            continue
        total = sum(len(tokenize(r['ref'])) for r in subset)
        print(f"{family} ({total}) FireRed rows / Qwen columns", modes)
        for f in modes:
            errors = []
            for q in modes:
                n = 0
                for row in subset:
                    outs = row['outputs']
                    mix = join_parts(combine(x[0], y[1]) for x, y in zip(outs[f], outs[q], strict=True))
                    n += distance(tokenize(row['ref']), tokenize(mix))
                errors.append(n)
            print(f,errors)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--sets", nargs="+", default=["manifest"])
    cli.add_argument("--scenes", nargs="+", default=["fan", "white", "far"])
    cli.add_argument("--modes", nargs="+", default=["raw", "light", "spec", "strong"])
    cli.add_argument("--out", default="views")
    cli.add_argument("--score", action="store_true")
    args = cli.parse_args()
    dest = directory / (args.out + ".jsonl")
    records = [json.loads(line) for line in dest.read_text(encoding='utf8').splitlines()] if dest.exists() else []
    if args.score:
        for scene in args.scenes:
            rows = [r for r in records if r['scene'] == scene]
            print(scene, len(rows))
            scores(rows, args.modes)
        print("combined", len(records))
        scores(records, args.modes)
        return
    done = {(r['file'], r['scene']) for r in records if set(args.modes).issubset(r['outputs'])}
    vad = Detector()
    fire = engine.FireRed(engine.MODELS / "fire", threads=5)
    qwen = engine.Qwen(engine.MODELS / "qwen", "GPU")
    from opencc import OpenCC
    convert = OpenCC('t2s').convert
    pool = ThreadPoolExecutor(1)
    refs = sum((json.loads((directory / (name + ".json")).read_text(encoding="utf-8-sig"))
                for name in args.sets), [])
    for scene in args.scenes:
        rows = []
        for ref in refs:
            if (ref["file"], scene) in done:
                continue
            x = degrade(read(directory / ref["file"]), ref["file"], scene)
            parts, _, _ = segment(x, vad, "raw")
            outputs = {m: [] for m in args.modes}
            for part in parts:
                fe = FrontEnd("strong")
                raw, wet = fe.feed(part, finish=True).T
                views = {"raw":raw, "light":raw * .62 + wet * .38, "strong":raw * .12 + wet * .88,
                         "spec":spectral(raw)}
                for key in outputs:
                    audio = np.frombuffer(engine.packet(views[key])[2:], dtype="<i2").astype('f') / 32768
                    future = pool.submit(fire.transcribe, audio)
                    transcript = qwen.transcribe(audio)
                    outputs[key].append([convert(future.result()), convert(transcript)])
            row = dict(scene=scene, file=ref["file"], ref=ref["text"], kind=ref["kind"], outputs=outputs)
            with dest.open('a', encoding='utf-8') as handle:
                print(json.dumps(row, ensure_ascii=False),file=handle)
            rows.append(row)
            print(scene, len(rows), ref['file'], flush=True)
        scores(rows, args.modes)
    pool.shutdown()


if __name__ == "__main__":
    main()
