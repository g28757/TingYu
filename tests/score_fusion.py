"""Re-score two saved outputs and their fusion, never using references for inference."""
from compare_models import report, tokenize, distance
from fusion import combine
from pathlib import Path
import json
import sys


def read(file):
    return json.loads(file.read_text(encoding='utf-8-sig'))


def main(folder, prefix='fire'):
    manifests = ['manifest','holdout','blind','audit']
    qwen, fire, combined = [], [], []
    for i,name in enumerate(manifests,1):
        suffix = str(i) if i>1 else ''
        refs = read(folder/(name+'.json'))
        left = read(folder/(prefix+suffix+'.json'))
        right = read(folder/('qwen'+suffix+'.json'))
        for fire_row,qwen_row,ref in zip(left,right,refs,strict=True):
            assert fire_row['file'] == qwen_row['file'] == ref['file']
            merged = combine(fire_row['prediction'],qwen_row['prediction'])
            edits = distance(tokenize(ref['text']),tokenize(merged))
            fire.append(fire_row)
            qwen.append(qwen_row)
            combined.append({**qwen_row,'edits':edits,'prediction':merged,'seconds':None})
        print(name,'dual (scores only)')
        report(combined[-len(refs):])
    print('Qwen')
    report(qwen)
    print('FireRed')
    report(fire)
    print('Dual, timings require live inference')
    report(combined)
    (folder/'merged.json').write_text(json.dumps(combined,ensure_ascii=False,indent=2),encoding='utf-8')


if __name__ == '__main__':
    main(Path(sys.argv[1]), *sys.argv[2:])
