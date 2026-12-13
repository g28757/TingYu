"""Holdout for the local practice feature. Windows synthetic voices only, never a user's audio.

Run from the project with an explicit package root. --collect <dir> caches only
machine-made speech features and ASR output, --evaluate <dir> scores the same
utterances against both snapshots. Training and verification sentences are disjoint.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np
import pywintypes

ROOT = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from check_dialect_audio import SYNTH, recognize
from learning import Learning, Trace
from memory import Memory
from personal import Plan
from pronunciation import Acoustics
from reading_material import CARDS, GROUPS, HANZI, folded

# Systematic sample chosen before decoding. Keep the original cohort fixed.
SAMPLE = tuple(c for group in GROUPS if group != HANZI
               for c in [x for x in CARDS if x.group == group][:16:4])
VOICES = ("Huihui", "Kangkang")
CONTROLS = ("这里的现存资料只有两份。", "派森今天来公司找我。", "这片树林有几棵白杨树。",
            "你能告诉我现在几点了吗？", "他在四十岁的时候换了工作。", "这个项目的实时数据不全。",
            "那是一本关于历史的书。", "这个计划下个月开始实施。", "明天有可能下雨。",
            "我希望生活中的每一天都顺顺利利。", "请把浅色改成深色。", "把麦克风的声音调大一点。")
if "--additional" in sys.argv or "--fresh" in sys.argv:
    # A third voice, disjoint targets and all the single-character prompts.
    extra = tuple(c for group in GROUPS if group != HANZI
                  for c in [x for x in CARDS if x.group == group][2::4])
    assert not set(extra).intersection(SAMPLE)
    first = SAMPLE
    SAMPLE = extra + tuple(c for c in CARDS if c.group == HANZI)
    VOICES = ("Yaoyao",)
    SYNTH = SYNTH.replace("'Microsoft Huihui Desktop','Microsoft Kangkang'", "'Microsoft Yaoyao'")
    CONTROLS += ("小心路上的行人。","我今天买了五盒牛奶。","我校每年招收新生。","真没想到能找到以前的照片。",
                 "花园里有一座蓝色的长椅。","我对这个决定没有意见。","成绩单已经发给大家了。",
                 "师傅正在修理水管。","这封信来自一个很远的地方。","到车站以后再给我打个电话。")
    if "--fresh" in sys.argv:
        # Final disjoint vocabulary after exploratory testing. Score every item,
        # including the ones we couldn't align at training time.
        SAMPLE = tuple(c for c in CARDS if c not in first and c not in SAMPLE)
        VOICES = ("Huihui",)
        SYNTH = SYNTH.replace("'Microsoft Yaoyao'", "'Microsoft Huihui Desktop'")
        CONTROLS = ("我去隔壁超市买了五盒点心。","蓝天白云，今天适合出去走走。","清点一下现存的货物。",
                    "大家都在讨论下一步怎么实施。","那个问题还没解决，请明天再联系。",
                    "这台冰箱的声音有点大。","明年年初再回来一趟。","孩子今天第一次自己去上学。",
                    "昨天早上看到了彩虹。","我想约个时间聊一聊。","等你忙完了再过来吧。",
                    "花园里的鲜花都盛开了。","他们在淮河边吃了晚饭。","这篇文章中提到了很多城市。",
                    "请发给他一份完整的清单。","天气凉了，出门记得带件外套。","我们还得走多远才能到？",
                    "帮我找一张干净的纸。","这个地方以前是一家书店。","小区附近刚开了一家咖啡馆。")
LINES = [c.example for c in SAMPLE] + [c.check for c in SAMPLE] + list(CONTROLS)


def collect(target):
    target.mkdir(parents=True, exist_ok=True)
    plan = Plan({}, Learning(), practice=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder/"phrases.json").write_text(json.dumps(LINES, ensure_ascii=False), encoding="utf8")
        powershell = shutil.which("pwsh.exe") or Path(os.environ["SystemRoot"])/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", SYNTH], cwd=folder,
                       check=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
        for name in VOICES:
            for i, line in enumerate(LINES):
                src = folder / f"{name}-{i}.wav"
                if not src.is_file():
                    break
                dst = target / f"{name}-{i}.npz"
                fingerprint = hashlib.sha256(src.read_bytes()).hexdigest()
                if dst.exists():
                    with np.load(dst, allow_pickle=False) as earlier:
                        if str(earlier["sha256"]) == fingerprint:
                            continue
                for attempt in range(5):
                    try:
                        raw, audio, ticks = recognize(src, plan)
                        break
                    except pywintypes.error as exc:
                        if (exc.funcname, exc.winerror) not in (("WaitNamedPipe",121),("CreateFile",231)) or attempt==4:
                            raise
                        time.sleep(2)
                voice = Acoustics.extract(raw, audio, ticks)
                np.savez_compressed(dst, line=line, text=raw, sha256=fingerprint,
                                    vectors=voice.vectors if voice else [],
                                    spans=voice.spans if voice else [], heard=voice.heard if voice else [])
                if i % 10 == 0:
                    print("synthesized", name, i, "/", len(LINES), flush=True)
                time.sleep(.18)


def load_trace(target, name, index):
    with np.load(target/f"{name}-{index}.npz", allow_pickle=False) as z:
        assert str(z["line"]) == LINES[index]
        raw = str(z["text"])
        sound = (Acoustics(raw,z["vectors"],tuple(map(tuple,z["spans"])),tuple(z["heard"]))
                 if z["spans"].size else None)
        return Trace(raw, sound=sound)


def public_controls(plan):
    """Replay archived dual ASR results of 84 public, unrelated ASCEND clips."""
    base = Path(__file__).resolve().parents[1]/"work"/"eval"
    public = set()
    for name in ("audit", "manifest", "holdout", "blind"):
        for meta in json.loads((base/(name+".json")).read_text(encoding="utf-8-sig")):
            assert meta["source"].startswith("https://huggingface.co/datasets/CAiRE/ASCEND/")
            public.add(meta["file"])
    changes = []
    for row in json.loads((base/"merged.json").read_text(encoding="utf-8-sig")):
        name = row["file"]
        assert Path(name).name == name
        public.remove(name)
        raw = row["prediction"].strip()
        with wave.open(str(base/name)) as wav:
            assert (wav.getframerate(),wav.getsampwidth(),wav.getnchannels()) == (16000,2,1)
            audio = np.frombuffer(wav.readframes(wav.getnframes()),"<i2").astype("f")/32768.
        sound = Acoustics.extract(raw,audio)
        before, after = plan.before.render(raw,sound),plan.after.render(raw,sound)
        if before.text != after.text:
            changes.append((name,before.text,after.text))
    assert not public
    print("Unrelated public controls, additional changes",len(changes),"/ 84", changes[:6],flush=True)


def evaluate(target):
    from practice import CheckPlan
    from reading import observe, target_hit
    totals = Counter()
    for name in VOICES:
        if not (target/f"{name}-0.npz").exists():
            continue
        stats = Counter()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"read.bin"
            memory = Memory(path)
            for i, card in enumerate(SAMPLE):
                t = load_trace(target, name, i)
                proposal = observe(card, False, t.text, (t,))
                if proposal:
                    memory.update_learning("read_aloud", proposal)
                    stats["taught"] += 1
                    stats["sound"] += int(bool(proposal.sample))
            # Round trip through DPAPI before the holdout. Don't retrain from any of these.
            reloaded = Memory(path)
            assert not reloaded.history and reloaded.learning == memory.learning
            plan = CheckPlan({}, reloaded.learning)
            assert not plan.context("API")
            for i in range(len(SAMPLE),len(LINES)):
                t = load_trace(target, name, i)
                before = plan.before.render(t.text,t.sound)
                after = plan.after.render(t.text,t.sound)
                if i < 2*len(SAMPLE):
                    word = SAMPLE[i-len(SAMPLE)].word
                    a,b = target_hit(before.text, word),target_hit(after.text, word)
                    stats["tests"] += 1
                    stats["before"] += int(a)
                    stats["after"] += int(b)
                    stats["lost"] += int(a and not b)
                    stats["gained"] += int(b and not a)
                    stats["normalized_before"] += int(folded(word) in folded(before.text))
                    stats["normalized_after"] += int(folded(word) in folded(after.text))
                    if not (a and b) or before.text != after.text:
                        print(name, word, before.text, "=>", after.text, flush=True)
                else:
                    stats["controls"] += 1
                    stats["control_changed"] += int(before.text != after.text)
                    if before.text != after.text:
                        print("control changed", name, before.text, after.text)
            assert memory.learning == reloaded.learning
            if "--ascend" in sys.argv:
                public_controls(plan)
        print(name, dict(stats), flush=True)
        totals.update(stats)
    assert totals["tests"] >= len(SAMPLE)
    print("aggregate", dict(totals), flush=True)


if __name__ == "__main__":
    action = {"--collect":collect, "--evaluate":evaluate}[sys.argv[2]]
    action(Path(sys.argv[3]))
