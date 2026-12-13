"""Repeat the local screening benchmark with public Krisp recordings.

Dataset (CC BY-NC 4.0) https://huggingface.co/datasets/Krisp-AI/VoiceIsolation-Benchmark-Dataset
Revision 626bac8ca07fb9b4846d4f62d27c321753160b36. Provide its local root as the
first argument. Does not download data, call ASR, open a device or create a profile.
A positive means at least one accepted segment, not a correct transcript.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import wave
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import isolation
from stream import Detector, Segmenter
from voiceprint import enroll

GROUPS = {
    "call_center": "005 019 031 053 089 102",
    "phone_calls": "143",
    "work": "171 174 182 185 187 189 190 192 196 197 202 207 211 216 217 220 225 229 230 238 243 250 251 255 258 260 264",
}
LABELS = ("primary", "mix", "secondary")


def samples(root, names):
    for group, ids in GROUPS.items():
        subset = [i for i in ids.split() if not names or i in names]
        if not subset:
            continue
        folder = root / group
        lines = (folder / "metadata.jsonl").read_text(encoding="utf-8").splitlines()
        metadata = {r["file_name"]: r for r in map(json.loads, lines)}
        for name in subset:
            filename = name + ".wav"
            with wave.open(str(folder / filename)) as f:
                if (f.getframerate(), f.getnchannels(), f.getsampwidth()) != (32000, 1, 2):
                    raise ValueError(f"Expected 32 kHz 16-bit mono PCM for {name}")
                x = np.frombuffer(f.readframes(f.getnframes()), "<i2").astype("f") / 32768
            # Match the original bench's decimation filter, including its ramps.
            hz = np.fft.rfftfreq(len(x), d=1 / 32000)
            gain = np.clip((hz + 90) / 200, 0, 1) * np.clip((7900 - hz) / 300, 0, 1)
            signal = np.fft.irfft(np.fft.rfft(x) * gain, n=len(x)).astype("f")[::2]
            segments = {}
            for part in metadata[filename]["segments"]:
                label = part["label"]
                if label in LABELS:
                    clip = signal[int(part["start"] * 16000):int(part["end"] * 16000)]
                    if len(clip) > len(segments.get(label, ())):
                        segments[label] = clip
            main = segments["primary"]
            pivot = min(160000, len(main) - 32000)
            if pivot < 80000:
                raise ValueError(f"No separate reference and target for {name}")
            segments["primary"] = main[pivot:]
            yield name, main[:pivot], {label: segments[label][:84000] for label in LABELS}


def screen(mode, reference, x, batched=False):
    selector = isolation.Selector(mode, SimpleNamespace(load=lambda:reference))
    counts = Counter()
    def accept(audio, start=None, draft=False):
        if selector.screen(audio, draft, start=start).size:
            counts["draft" if draft else "final"] += 1

    detector = Detector()
    vad = Segmenter(detector, lambda audio: accept(audio, draft=True), accept, positioned=True)
    for pos in range(0, len(x), 320):
        if batched:
            selector.backlog((len(x) - pos) // 320)
        result = selector.feed(x[pos:pos + 320])
        if result.size:
            vad.accept(result)
    vad.accept(selector.feed((), finish=True))
    vad.finish()
    if mode == "mine" and not counts["final"]:
        counts["final"] += len(selector.recover(detector))
    return counts["final"], counts["draft"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--ids", nargs="+", choices=" ".join(GROUPS.values()).split())
    parser.add_argument("--modes", nargs="+", choices=("mine", "near"), default=("near", "mine"))
    parser.add_argument("--labels", nargs="+", choices=LABELS, default=LABELS)
    parser.add_argument("--batched", action="store_true", help="stress larger model blocks, still check every draft")
    args = parser.parse_args()
    totals = Counter()
    for name, source, segments in samples(args.dataset, args.ids):
        reference = enroll(source) if "mine" in args.modes else None
        for mode in args.modes:
            for label in args.labels:
                n, draft = screen(mode, reference, segments[label], args.batched)
                print(json.dumps(dict(name=name, mode=mode, label=label, n=n, draft=draft)), flush=True)
                totals[mode, label, "samples"] += 1
                totals[mode, label, "passed"] += bool(n)
                totals[mode, label, "preview"] += bool(draft)
    for mode in args.modes:
        for label in args.labels:
            total, passed, preview = (totals[mode, label, key] for key in ("samples", "passed", "preview"))
            print(f"{mode} {label}: final {passed}/{total}, preview {preview}/{total}", file=sys.stderr)


if __name__ == "__main__":
    main()
