"""Run every growing preview window using only the packaged samples."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import benchmark, sense, stream, engine
from vad_npu import Detector

p = sense.Preview(Path('models/sense'),Path('work/sense-cache'),device='NPU')
v = Detector(Path('work/diag-vad'))
for language in ['zh','en']:
    results = {}
    def check(x):
        pcm = np.frombuffer(engine.packet(x)[2:],dtype='<i2').astype(np.float32) / 32768
        results[len(x)] = p.transcribe(pcm)
    segmenter = stream.Segmenter(v,check,lambda _:None)
    segmenter.accept(benchmark.sample(language))
    segmenter.finish()
    print(language, len(results), 'windows, empty:', [n for n,s in results.items() if not s])
    assert results and results[max(results)]
    if language == 'en' and 57856 in results:
        print('English window', results[57856])
        assert 'tribal' in results[57856].lower()
