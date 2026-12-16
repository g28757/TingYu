"""Build the Windows 11 x64 setup EXE from pinned artifacts, never from work/dist."""
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import build_reader
import download
import prepare_learning as learning
import prepare_voice as voice
import stage
from installer import payload

VERSION = '1.0.0'
SETUP = f'TingYu-{VERSION}-Setup-x64.exe'
WORK = ROOT / 'work' / 'release-v1'
PYTHON = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
PY_SHA = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'
PUNCT = ('ranger810/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8/'
         'resolve/5cccf43af83e4fc50d1d55b8410312e87709be70/model.int8.onnx')


def collect_models():
    """Return a closed list of local assets and pinned downloads, excluding personal files."""
    models = ROOT/'models'
    embedded, downloads, files = {}, [], {}

    def include(name, expected, uri=None, source=None):
        path = source or models / name
        if payload.digest(path) != expected:
            raise ValueError('Unexpected build input: ' + name)
        target = 'models/' + name
        files[target] = expected
        if uri:
            downloads.append(dict(file=target, source='hf', size=path.stat().st_size,
                                  path=uri, sha256=expected))
        else:
            embedded[target] = path

    for key, folder in [('k', 'sense'), ('q', 'qwen'), ('f', 'fire')]:
        meta = payload.read_json(ROOT / f'manifest-{key}.json')
        for rec in meta['siblings']:
            name = rec['rfilename']
            if name.startswith('.') or (key == 'k' and name not in download.SENSE_FILES):
                continue
            rel = folder + '/' + name
            if not download.verify(models / rel, rec):
                raise ValueError('Verify model: ' + rel)
            sha = rec['lfs']['sha256'] if 'lfs' in rec else payload.digest(models/rel)
            include(rel, sha, f"{meta['id']}/resolve/{meta['sha']}/{name}")

    include('silero_vad_16k_op15.onnx',
            '59892301a48e373121ff29ef512598b4e5ff7ebba1a461e05d490fb3c21b354b')
    include('silero-LICENSE.txt', '2e63e9a38b6e8fc0c7bc37ce174caca1862870856c6daf5697cfb785e925520b')
    voice.check(models/'voice')
    for name, (url, size, sha) in voice.FILES.items():
        uri = None
        if name.startswith('vox-'):
            uri = 'arbazsiddiqui/' + url.split('/arbazsiddiqui/')[-1]
        include('voice/' + name, sha, uri)
    include('voice/tones.bin', voice.TONE_SHA)
    include('voice/NOTICE.txt', payload.digest(models/'voice'/'NOTICE.txt'))

    for name, sha in payload.read_json(ROOT/'manifest-learning.json').items():
        if name == 'macbert.int8.onnx':
            files['models/learning/' + name] = sha
            raw = learning.FILES['model.onnx']
            downloads.append(dict(file='tools/model.onnx', size=raw['size'], source='hf',
                                  path=f'{learning.REPO}/resolve/{learning.REVISION}/onnx/model.onnx',
                                  sha256=raw['lfs']['sha256'], output=sha))
        else:
            include('learning/' + name, sha, PUNCT if name == 'punct.int8.onnx' else None)
    for row in downloads:
        if row['size'] > payload.BLOCK:
            original = (learning.BUILD/'model.onnx' if row['file'] == 'tools/model.onnx'
                        else ROOT/row['file'])
            if not payload.valid(original, row):
                raise ValueError("Missing verified original " + row['file'])
            with original.open('rb') as stream:
                row['blocks'] = [hashlib.sha256(b).hexdigest()
                                 for b in iter(lambda: stream.read(payload.BLOCK), b'')]
    return embedded, downloads, files



def make_boot(folder):
    archive = WORK/'py312.zip'
    if not archive.exists() or payload.digest(archive) != PY_SHA:
        with urlopen(PYTHON, timeout=90) as reply:
            data = reply.read(11133607)
        if hashlib.sha256(data).hexdigest() != PY_SHA:
            raise ValueError('Unexpected CPython package')
        archive.write_bytes(data)
    with zipfile.ZipFile(archive) as py:
        py.extractall(folder/'boot')
    for name in ('wheels.json', 'payload.py'):
        shutil.copyfile(HERE/name, folder/name)


def archive_files(path, entries):
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for name, file in sorted(entries.items()):
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            z.writestr(info, file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


def build_payload():
    WORK.mkdir(exist_ok=True, parents=True)
    files, downloads, hashes = collect_models()
    reader = build_reader.build()
    files.update({name: ROOT/name for name in stage.APP_FILES})
    files['TingYuRange.exe'] = reader
    files['TingYuInput.exe'] = build_reader.build(writer=True)
    files['ThirdParty.txt'] = HERE/'ThirdParty.txt'
    for doc in ['README.md', 'README.en.md', 'docs/models.md', 'docs/guide.zh-CN.md', 'docs/guide.en.md',
                'docs/images/dictation.png', 'docs/images/replay.png', 'docs/images/installer.png']:
        files[doc] = ROOT/doc
    with TemporaryDirectory(dir=WORK) as tmp:
        temp = Path(tmp)
        base = temp/'base'
        make_boot(base)
        archive_files(base/'app.zip', files)
        (base/'sources.json').write_text(json.dumps(downloads, indent=2), encoding='utf-8')
        wheels = payload.wheel_info(HERE)
        payload.get_wheels(wheels, WORK/'wheels',
                           payload.Fetcher(sum(r['size'] for r in wheels), temp/'stop'))
        runtime = payload.prepare_base(base, temp)
        payload.wheel_tree(wheels, WORK/'wheels', runtime, temp/'tools')
        for path in runtime.parent.rglob('*'):
            if path.is_file():
                name = path.relative_to(runtime.parent).as_posix()
                sha = payload.digest(path)
                if name in hashes and hashes[name] != sha:
                    raise ValueError('Input changed: ' + name)
                hashes[name] = sha
        if len(set(name.lower() for name in hashes)) != len(hashes):
            raise ValueError('Ambiguous file names')
        (WORK/'files.sha256').write_bytes(
            ''.join(f'{sha}  {key}\n' for key, sha in sorted(hashes.items())).encode('utf-8'))
        archive_files(WORK/'bundle.zip', {p.relative_to(base).as_posix(): p
                                         for p in base.rglob('*') if p.is_file()})
        print(len(hashes), 'pinned files,', sum(r['size'] for r in downloads+wheels), 'download bytes')


def compile_setup():
    net = Path(os.environ['WINDIR'])/'Microsoft.NET'/'Framework64'/'v4.0.30319'
    out = WORK/'publish'
    out.mkdir(parents=True, exist_ok=True)
    exe = out/SETUP
    args = [str(net/'csc.exe'), '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
            '/utf8output', '/codepage:65001', '/warnaserror+', '/out:'+str(exe),
            '/win32icon:'+str(ROOT/'tingyu.ico'), '/win32manifest:'+str(HERE/'app.manifest'),
            '/resource:'+str(WORK/'bundle.zip')+',bundle',
            '/resource:'+str(WORK/'files.sha256')+',files',
            '/resource:'+str(HERE/'Setup.xaml')+',window',
            '/resource:'+str(ROOT/'tingyu.ico')+',icon']
    for library in ('System', 'System.Core', 'Microsoft.CSharp', 'System.Xml', 'System.IO.Compression',
                    'System.IO.Compression.FileSystem', 'System.ServiceProcess', 'System.Xaml',
                    'WPF/PresentationCore', 'WPF/PresentationFramework', 'WPF/WindowsBase'):
        args.append('/reference:'+str(net/(library+'.dll')))
    subprocess.run([*args, *map(str, sorted(HERE.glob('*.cs')))], check=True)
    if exe.stat().st_size >= 100000000:
        raise ValueError('Gitee upload limit')
    check = payload.digest(exe)+'  '+exe.name+'\n'
    (out/'SHA256SUMS.txt').write_bytes(check.encode('ascii'))
    print(exe.stat().st_size, 'bytes', check)


if __name__ == '__main__':
    if '--compile-only' not in sys.argv:
        build_payload()
    if '--payload-only' not in sys.argv:
        compile_setup()
