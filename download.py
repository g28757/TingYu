"""Fetch missing model artifacts and verify each download against a pinned manifest."""
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path
import hashlib
import json
import os
import shutil
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
TMP = ROOT / 'work' / 'chunks'
CHUNK = 8 * 1024 * 1024
SENSE_FILES = {'tokens.txt','LICENSE','model.onnx','test_wavs/en.wav','test_wavs/zh.wav'}


def verify(path, record):
    if not path.exists() or path.stat().st_size != record['size']:
        return False
    with path.open('rb') as stream:
        if 'lfs' in record:
            return hashlib.file_digest(stream, 'sha256').hexdigest() == record['lfs']['sha256']
        header = ('blob ' + str(record['size']) + '\0').encode()
        return hashlib.sha1(header + stream.read()).hexdigest() == record['blobId']


def fetch(part, url, start, end, size):
    if part.exists() and part.stat().st_size == end-start:
        return
    headers = {'User-Agent':'TingYu-model-installer/1.0'}
    if end-start < size:
        headers['Range'] = f'bytes={start}-{end-1}'
    for attempt in range(8):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=40) as response:
                if 'Range' in headers and not response.headers.get('Content-Range','').startswith(f'bytes {start}-'):
                    raise ValueError('Incorrect range')
                data = response.read(end-start+1)
                if len(data) != end-start:
                    raise ValueError('Incomplete download')
                part.write_bytes(data)
                return
        except Exception as error:
            if attempt == 7:
                raise
            print(part.name, type(error).__name__, flush=True)
            time.sleep(attempt+1)


def copy_vad():
    package = metadata.distribution('silero-vad')
    model = package.locate_file('silero_vad/data/silero_vad_16k_op15.onnx')
    expected = '59892301a48e373121ff29ef512598b4e5ff7ebba1a461e05d490fb3c21b354b'
    if hashlib.sha256(model.read_bytes()).hexdigest() != expected:
        raise ValueError('Use the pinned Silero VAD package.')
    folder = ROOT/'models'
    folder.mkdir(exist_ok=True)
    shutil.copy2(model, folder/model.name)
    license_path = next(p for p in package.files if p.as_posix().endswith('/licenses/LICENSE'))
    shutil.copy2(package.locate_file(license_path), folder/'silero-LICENSE.txt')


def download():
    copy_vad()
    TMP.mkdir(exist_ok=True, parents=True)
    mirror = os.environ.get('HF_ENDPOINT','https://hf-mirror.com').rstrip('/')
    with ThreadPoolExecutor(12) as pool:
        for key, folder in [('k','sense'), ('q','qwen'), ('f','fire')]:
            meta = json.loads((ROOT/f'manifest-{key}.json').read_text(encoding='utf-8-sig'))
            for record in meta['siblings']:
                name = record['rfilename']
                if name.startswith('.') or (key=='k' and name not in SENSE_FILES):
                    continue
                target = ROOT/'models'/folder/name
                target.parent.mkdir(exist_ok=True, parents=True)
                if verify(target,record):
                    print('Verified',name)
                    continue
                url = f"{mirror}/{meta['id']}/resolve/{meta['sha']}/{name}"
                size = record['size']
                jobs = {}
                for offset in range(0,size,CHUNK):
                    part = TMP/f'{key}-{target.name}-{offset}'
                    jobs[part] = pool.submit(fetch,part,url,offset,min(offset+CHUNK,size),size)
                pending = target.with_name(target.name+'.part')
                with pending.open('wb') as out:
                    for part, job in jobs.items():
                        job.result()
                        with part.open('rb') as stream:
                            shutil.copyfileobj(stream,out)
                if not verify(pending,record):
                    raise ValueError(f'Checksum mismatch for {name}. Check {TMP} before retrying.')
                pending.replace(target)
                for part in jobs:
                    part.unlink()
                print('Verified',name)


if __name__ == '__main__':
    download()
