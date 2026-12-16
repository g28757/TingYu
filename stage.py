"""Copy an isolated, relocatable Python distribution, without unrelated user packages."""
from pathlib import Path
import os
import shutil
import sys
import json
import hashlib

root = Path(__file__).resolve().parent
out = root/'work'/'dist'
runtime = out/'runtime'
base = Path(sys.base_prefix)
packages = Path(sys.prefix)/'Lib'/'site-packages'
skip = shutil.ignore_patterns('__pycache__', '*.pyc', 'test', 'tests', 'site-packages',
                             'idlelib', 'turtledemo', 'ensurepip', 'tkinter', 'venv', 'tcl*', 'tk8*')


def copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, ignore=skip, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)


def build_runtime():
    for filename in ['python.exe','pythonw.exe','python312.dll','python3.dll','vcruntime140.dll',
                     'vcruntime140_1.dll','LICENSE.txt','DLLs','Lib']:
        copy(base/filename, runtime/filename)
    for pattern in ('numpy*','openvino*','opencc*','kaldi_native*','win32','win32com','win32comext',
                    'pythoncom.py','pythonwin','pywin32*','typing_extensions*',
                    'onnxruntime*','sounddevice*','_sounddevice*','cffi*','_cffi*','pycparser*',
                    'shiboken6*','PySide6*','pyside6_essentials*', 'packaging*', 'flatbuffers*'):
        for src in packages.glob(pattern):
            copy(src, runtime/'Lib'/'site-packages'/src.name)
    (runtime/'python312._pth').write_text('DLLs\nLib\n.\nLib\\site-packages\nimport site\n',encoding='ascii')


APP_FILES = ['app.py','engine.py','ipc.py','service.py','memory.py','stream.py','live_input.py',
                 'sense.py','desktop.py','endpoints.py','ui.py','tingyu.ico','benchmark.py','vad_npu.py',
                 'learning.py','language.py','phonetics.py','pronunciation.py','personal.py',
                 'vocabulary.py','observer.py','learning_ui.py','frontend.py',
                 'dialect.py','dialect_ui.py','practice.py',
                 'reading_material.py','reading.py','reading_ui.py',
                 'isolation.py','voiceprint.py','voice_ui.py','prosody.py',
                 'recordings.py','playback.py','replay_ui.py','review_ui.py',
                 'acoustics.py','wasapi.py','accent.py','punctuation.py',
                 'firered.py','fusion.py']


def build_app():
    from build_reader import build as build_reader
    copy(build_reader(), out / 'TingYuRange.exe')
    copy(build_reader(writer=True), out / 'TingYuInput.exe')
    for file in APP_FILES:
        copy(root/file, out/file)
    for src in (root/'models').rglob('*'):
        if src.is_file() and not src.name.endswith('.part'):
            dst = out/src.relative_to(root)
            dst.parent.mkdir(exist_ok=True, parents=True)
            if src.parent.name in ('learning', 'voice'):
                if not dst.exists() or not src.samefile(dst):
                    copy(src, dst)
                continue
            if not dst.exists():
                os.link(src, dst)
    import prepare_voice
    prepare_voice.check(out / 'models' / 'voice')
    for name, expected in json.loads((root/'manifest-learning.json').read_text(encoding='utf8')).items():
        with (out/'models'/'learning'/name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'Bad learning asset: {name}')
    for key, folder in [('k','sense'),('q','qwen'),('f','fire')]:
        meta = json.loads((root/f'manifest-{key}.json').read_text(encoding='utf-8-sig'))
        for rec in meta['siblings']:
            name = rec['rfilename']
            if name == '.gitattributes' or (key=='k' and name not in ['tokens.txt','model.onnx','test_wavs/en.wav','test_wavs/zh.wav']):
                continue
            f = out/'models'/folder/name
            if f.stat().st_size != rec['size']:
                raise ValueError(f'Bad size: {f}')
            if 'lfs' in rec:
                with f.open('rb') as stream:
                    if hashlib.file_digest(stream,'sha256').hexdigest() != rec['lfs']['sha256']:
                        raise ValueError(f'Bad checksum: {f}')


if __name__ == '__main__':
    if '--app' not in sys.argv:
        build_runtime()
    if '--runtime' not in sys.argv:
        build_app()
