"""Reproducible timing with public 16 kHz test phrases. Does not access a microphone."""
import sys
import time
import wave
from pathlib import Path
import numpy as np
from engine import MODELS, Qwen


def sample(language):
    path = MODELS / 'sense' / 'test_wavs' / (language+'.wav')
    with wave.open(str(path),'rb') as file:
        assert file.getframerate() == 16000 and file.getnchannels() == 1
        return np.frombuffer(file.readframes(file.getnframes()),dtype='<i2').astype('float32') / 32768


if __name__ == '__main__':
    device = sys.argv[1]
    t0 = time.perf_counter()
    if '--preview' in sys.argv:
        from sense import Preview
        engine = Preview(MODELS/'sense',Path('work/sense-cache').resolve(),device)
    else:
        engine = Qwen(MODELS/'qwen',device)
    print(device,'load',round(time.perf_counter()-t0,3),flush=True)
    for lang in ['zh','en','zh','mix']:
        audio = sample(lang) if lang != 'mix' else np.concatenate([sample('zh'),sample('en')[:64000]])
        t0 = time.perf_counter()
        if lang=='mix' and isinstance(engine,Qwen):
            result = engine.transcribe(audio,'开放时间，景区')
        else:
            result = engine.transcribe(audio)
        print(lang,round(len(audio)/16000,3),round(time.perf_counter()-t0,3),result,flush=True)
