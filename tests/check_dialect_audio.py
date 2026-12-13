r"""Replay a local teaching example against the running ASR service. No user audio or profile.

The installed client's programs can be tested with its isolated interpreter:
  runtime\python.exe -I -B -X utf8 tests\check_dialect_audio.py "C:\Program Files\TingYu"
Use --full for the additional colloquial and negative controls. The Windows desktop
TTS voices here speak Mandarin and are not a test of any real person's accent.
"""
from pathlib import Path
from collections import Counter
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv)>1 and not sys.argv[1].startswith("--") else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from frontend import FrontEnd
from engine import packet
from ipc import request
from memory import Memory
from personal import Plan

TEACH = "不照气"
TEST = "这事不照气"
SENTENCES = [TEACH, TEST, "不胀气", "我今天肚子不胀气", "今儿个斯巴热", "这张调查表讲了什么",
             "俺们啥时候去蚌埠南站", "这事咋办", "你管好今天的工作", "咋解决这个问题",
             "我想买一张去蚌埠的票", "今儿个咱们去吃面条子", "我想学数学", "帮我看看这个文件咋打开",
             "这是我的项目", "今天去公园里散步", "今儿个啥时候开会", "喝完牛奶肚子不胀气",
             "这个平台上了热搜", "这事应该咋办", "请把这份调查表讲了什么说清楚",
             "在蚌埠这边今儿个咋安排", "管道需要维修", "照合同上的日期执行", "他说今天肚子不胀气了"]
EXPECTED = {0:"不行", 1:"不行", 4:"特别热", 6:"我们什么时候", 7:"怎么办", 9:"怎么解决",
            11:"面条", 13:"怎么打开", 16:"今天什么时候",19:"怎么办",21:"今天怎么安排"}
SYNTH = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$fmt=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo -ArgumentList @(16000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
$lines=Get-Content -Encoding UTF8 -Raw -LiteralPath 'phrases.json' | ConvertFrom-Json
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    foreach($voice in @('Microsoft Huihui Desktop','Microsoft Kangkang')) {
        if ($voice -notin $s.GetInstalledVoices().VoiceInfo.Name) { continue }
        $s.SelectVoice($voice)
        $id=$voice.Split(' ')[1]
        foreach ($i in 0..($lines.Count-1)) {
            $s.SetOutputToWaveFile((Join-Path $PWD.Path "$id-$i.wav"),$fmt)
            $s.Speak($lines[$i])
            $s.SetOutputToNull()
        }
    }
} finally { $s.Dispose() }
"""


def recognize(path, plan):
    with wave.open(str(path)) as f:
        assert (f.getframerate(),f.getsampwidth(),f.getnchannels()) == (16000,2,1)
        raw = np.frombuffer(f.readframes(f.getnframes()),"<i2").astype("f") / 32768
    audio = FrontEnd().process(np.pad(raw, (3200,2400)))
    preview = request("preview",packet(audio,adaptive=True))
    reply = request("final",packet(audio,plan.context(preview["text"]),model="dual",adaptive=True))
    assert reply["source"] == "dual"
    return reply["text"], audio, preview["ticks"]


def check(folder):
    n = len(SENTENCES) if "--full" in sys.argv else 6
    (folder/"phrases.json").write_text(json.dumps(SENTENCES[:n], ensure_ascii=False), encoding="utf8")
    powershell = shutil.which("pwsh.exe") or Path(os.environ["SystemRoot"])/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    subprocess.run([powershell,"-NoProfile","-NonInteractive","-Command",SYNTH],cwd=folder,
                   check=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    seen, counts = set(), Counter()
    for voice in ("Huihui", "Kangkang"):
        if not (folder / f"{voice}-0.wav").is_file():
            continue
        profile = folder/f"{voice}.bin"
        data = Memory(profile)
        plan = Plan({}, data.learning, practice=True)
        for index in range(n):
            path = folder/f"{voice}-{index}.wav"
            digest = hashlib.sha256(path.read_bytes()).digest()
            if digest in seen:
                continue
            seen.add(digest)
            text, samples, ticks = recognize(path,plan)
            trace = plan.process(text,samples,ticks)
            if index == 0:
                source = trace.text.strip(" ，。！？,.!?")
                event = trace.edit(0,source,"不行")
                assert event.valid() and event.sound and event.reading
                data.update_learning("learn",event)
                data = Memory(profile)
                assert len(data.learning.entries) == 1 and not data.history
                plan = data.plan()
                trace = plan.process(text,samples,ticks)
            if index in EXPECTED:
                assert EXPECTED[index] in trace.text, (voice,index,text,trace.text)
                counts["expressions"] += 1
            else:
                assert trace.text == text, (voice,index,text,trace.text)
                counts["unchanged"] += 1
            if index == 1:
                change = next(c for c in trace.changes if c.after == "不行")
                undo = trace.edit(change.start,change.after,change.before)
                assert undo.undo
                other = Plan({},data.learning.update(undo))
                assert other.process(text,samples,ticks).text == text
                print(voice,"practice",source,"sentence",text,"written",trace.text,"undo OK",flush=True)
            time.sleep(.12)
    print("distinct",len(seen),dict(counts))
    assert len(seen) >= n and sum(counts.values()) == len(seen)


if __name__ == "__main__":
    print(ROOT,request("status"))
    with tempfile.TemporaryDirectory() as temp:
        check(Path(temp))
