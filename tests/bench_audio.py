"""A/B dictation on public ASCEND audio, never the microphone or user profile.

Produces identical degraded PCM for each mode. The decoder has no access to references.
Run from the project directory: python tests/bench_audio.py --sets manifest holdout
"""
from pathlib import Path
import argparse
import hashlib
import json
import time
import numpy as np

from compare_models import ROOT, read, distance, tokenize, report
import engine
from frontend import FrontEnd, rms
from stream import Segmenter, Detector, join_parts


def degrade(x, filename, scene):
    seed = int(hashlib.sha256(filename.encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    initial = np.pad(x, (6400, 11200))
    if scene == "clean":
        return initial
    t = np.arange(len(initial)) / 16000
    x = initial / max(.0001, rms(x))
    if scene in ("quiet", "tiny"):
        y = x * .0014 + rng.normal(0, .000055, len(x))
        if scene == "tiny":
            y *= .052
    else:
        if scene == "far":
            # Low direct level, 3 early wall reflections, short diffuse room tail.
            decay = np.exp(-np.arange(6400) / 920)
            ir = rng.standard_normal(len(decay)) * decay * .020
            ir[:220] = 0
            ir[[0, 250, 607, 911]] = [1., .32, -.19, .14]
            n = 1 << (len(x) + len(ir) - 1).bit_length()
            x = np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(ir, n), n)[:len(x)]
        noise = rng.standard_normal(len(x))
        if scene in ("fan", "far"):
            # Fan rumble, power line harmonics, wind and broadband electronics.
            w = np.convolve(noise, np.ones(29) / np.sqrt(29), mode="same")
            noise = .35 * noise + .7 * w + .52 * np.sin(2 * np.pi * 100 * t)
            noise += .20 * np.sin(2 * np.pi * 50 * t)
        elif scene == "keyboard":
            for i in range(0, len(x) - 1400, 3900):
                noise[i:i + 1200] += rng.normal(size=1200) * 18 * np.exp(-np.arange(1200) / 150)
        snr = {"fan": 3, "far": 6, "white": 4, "keyboard": 6}[scene]
        y = (x + noise / rms(noise) * 10 ** (-snr / 20)) * (.008 if scene == "far" else .044)
    return np.clip(y, -1, 1).astype("f")


def segment(x, vad, mode):
    parts = []
    processor = None if mode == "raw" else FrontEnd(mode)
    start = time.perf_counter()
    pipeline = Segmenter(vad, lambda _: None, parts.append, processor)
    for i in range(0, len(x), 320):
        pipeline.accept(x[i:i+320])
    pipeline.finish()
    return parts, round(processor.mix, 2) if processor else 0., time.perf_counter()-start


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sets", nargs="+", default=["manifest"])
    parser.add_argument("--scenes", nargs="+", default=["clean", "quiet", "fan", "far", "white", "keyboard"])
    parser.add_argument("--modes", nargs="+", default=["raw", "auto"])
    parser.add_argument("--out", default="audio-ab")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    directory = ROOT / "work" / "eval"
    output = directory / (args.out + ".jsonl")
    refs = sum((json.loads((directory / (name + ".json")).read_text(encoding="utf-8-sig"))
                for name in args.sets), [])[:args.limit]
    existing = [json.loads(line) for line in output.read_text(encoding="utf8").splitlines()] if output.exists() else []
    prior = {(r["file"], r["scene"], r["mode"]): r for r in existing}
    vad = Detector()
    # A separate low-priority instance keeps tests out of the user's service queues.
    decoder = engine.Engine(ROOT / "work" / "ab-cache")
    decoder.fire = engine.FireRed(engine.MODELS / "fire", threads=5)
    decoder.final = engine.Qwen(engine.MODELS / "qwen", "GPU")
    print("Loaded", len(refs), "utterances", flush=True)
    cache = {}
    for scene in args.scenes:
        rows = []
        for ref in refs:
            x = degrade(read(directory / ref["file"]), ref["file"], scene)
            for mode in args.modes:
                key = ref["file"], scene, mode
                if key in prior:
                    rows.append(prior[key])
                    continue
                parts, mix, frontend_time = segment(x, vad, mode)
                texts = []
                start = time.perf_counter()
                for part in parts:
                    packet = engine.packet(part, model="dual", adaptive=mode == "auto")
                    sha = hashlib.sha256(packet).digest()
                    if sha not in cache:
                        try:
                            result = decoder.process("final", packet)
                        except RuntimeError:
                            # Both final decoders may abstain under noise. Count a miss.
                            result = {"text": "", "source": "empty"}
                        if result["source"] != "dual":
                            print("fallback", scene, mode, ref["file"], result["source"], flush=True)
                        cache[sha] = result["text"]
                    texts.append(cache[sha])
                text = join_parts(texts)
                target = tokenize(ref["text"])
                r = dict(file=ref["file"], scene=scene, mode=mode, kind=ref["kind"],
                         seconds=round(time.perf_counter() - start, 3), n=len(parts), mix=mix,
                         front=round(frontend_time, 3), units=len(target),
                         edits=distance(target, tokenize(text)), prediction=text)
                with output.open("a", encoding="utf8") as out:
                    print(json.dumps(r, ensure_ascii=False, separators=(",", ":")), file=out)
                rows.append(r)
        for mode in args.modes:
            subset = [r for r in rows if r["mode"] == mode]
            print(scene, mode, "missed", sum(r["n"] == 0 for r in subset))
            report(subset)
        print("done", scene, flush=True)
    decoder.cpu_worker.shutdown()


if __name__ == "__main__":
    main()
