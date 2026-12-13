"""Non-elevated setup worker. Only pinned, verified files can reach the installed tree."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import chdir
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile

BLOCK = 2 * 1024 * 1024
SOURCES = {
    'wheel': ('https://mirrors.tuna.tsinghua.edu.cn/pypi/web/packages/',
              'https://files.pythonhosted.org/packages/'),
    'hf': ('https://hf-mirror.com/', 'https://huggingface.co/'),
}
CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class Cancelled(Exception):
    pass


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def valid(path, info):
    return path.is_file() and path.stat().st_size == info['size'] and digest(path) == info['sha256']


def emit(kind, *fields):
    print('\t'.join([kind, *(str(x).replace('\t', ' ').replace('\r', ' ').replace('\n', ' ')
                            for x in fields)]), flush=True)


def safe(root, name):
    parts = PurePosixPath(name)
    if (not name or '\\' in name or ':' in name or parts.is_absolute()
            or '..' in parts.parts or parts.as_posix() != name):
        raise ValueError('Bad package path')
    path = root.joinpath(*parts.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Invalid package location')
    return path


class Fetcher:
    """Reuse verified blocks and validate whole files before use."""
    def __init__(self, total, stop_file, first='auto'):
        self.total, self.stop_file = total, stop_file
        self.first = first
        self.lock = threading.Lock()
        self.done = 0
        self.last = 0
        self.count = {}
        self.halted = threading.Event()

    def check(self):
        if self.halted.is_set() or self.stop_file.is_file():
            raise Cancelled()

    def update(self, key, position, label, force=False):
        with self.lock:
            self.done += position - self.count.get(key, 0)
            self.count[key] = position
            now = time.monotonic()
            if force or now - self.last >= 0.35:
                emit('PROGRESS', self.done, self.total, label)
                self.last = now

    def fetch(self, target, info, split=False):
        self.check()
        label, size = target.name, info['size']
        if valid(target, info):
            self.update(target, size, label, True)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(label + '.part')
        urls = [host + info['path'] for host in SOURCES[info['source']]]
        if self.first == 'origin':
            urls.reverse()
        if split and size > BLOCK:
            self.ranges(partial, info, urls, label)
        else:
            data = self.read(urls, 0, size, size, label, target, info['sha256'])
            partial.write_bytes(data)
        if not valid(partial, info):
            raise ValueError('SHA-256 校验未通过，请重新下载 ' + label)
        partial.replace(target)
        self.update(target, self.count.get(target, 0), label, True)

    def ranges(self, partial, info, urls, label):
        # Blocks can arrive in any order. Recheck bytes on disk, not a separate resume counter.
        size = info['size']
        if not partial.exists():
            partial.touch()
        workers = 10 if self.first == 'origin' else 6
        with partial.open('r+b') as output, ThreadPoolExecutor(max_workers=workers) as pool:
            if output.seek(0, 2) > size:
                output.truncate(size)
            writing = threading.Lock()

            def piece(pos):
                self.check()
                end = min(size, pos + BLOCK)
                sha = info['blocks'][pos // BLOCK]
                key = (partial, pos)
                with writing:
                    output.seek(pos)
                    old = output.read(end - pos)
                if len(old) == end - pos and hashlib.sha256(old).hexdigest() == sha:
                    self.update(key, end - pos, label)
                    return
                data = self.read(urls, pos, end, size, label, key, sha)
                with writing:
                    output.seek(pos)
                    output.write(data)
                    output.flush()

            jobs = [pool.submit(piece, start) for start in range(0, size, BLOCK)]
            for job in as_completed(jobs):
                try:
                    job.result()
                except Exception:
                    self.halted.set()
                    raise

    def read(self, urls, start, end, size, label, key, expected):
        data = bytearray()
        error = ''
        for attempt in range(10):
            self.check()
            url = urls[attempt % len(urls)]
            offset = start + len(data)
            headers = {'User-Agent': 'TingYu-Setup/1.0', 'Accept-Encoding': 'identity'}
            if (offset, end) != (0, size):
                headers['Range'] = f'bytes={offset}-{end-1}'
            try:
                with urlopen(Request(url, headers=headers), timeout=35) as reply:
                    if not reply.geturl().lower().startswith('https://'):
                        raise ValueError('HTTPS required')
                    if 'Range' in headers and (reply.status != 206 or reply.headers.get(
                            'Content-Range', '') != f'bytes {offset}-{end-1}/{size}'):
                        data.clear()
                        raise ValueError('Content-Range')
                    if int(reply.headers.get('Content-Length', end-offset)) != end-offset:
                        raise ValueError('Invalid size')
                    while len(data) < end-start:
                        self.check()
                        chunk = reply.read(min(128*1024, end-start-len(data)))
                        if not chunk:
                            raise OSError('Incomplete response')
                        data.extend(chunk)
                        self.update(key, len(data), label)
                    if hashlib.sha256(data).hexdigest() != expected:
                        data.clear()
                        raise ValueError('SHA-256')
                    return data
            except (OSError, ValueError, EOFError, http.client.HTTPException) as exc:
                error = str(getattr(exc, 'code', None) or type(exc).__name__)
                if attempt == 9:
                    break
                # Keep successfully received bytes across timeouts, even when changing hosts.
                self.update(key, len(data), label)
                delay = min(32, 2 ** attempt)
                if getattr(exc, 'code', None) == 429:
                    seconds = exc.headers.get('Retry-After', '15')
                    delay = min(800, int(seconds) * 7) if seconds.isdecimal() else 100
                for _ in range(delay):
                    self.check()
                    time.sleep(.15)
        raise OSError(f'无法下载 {label} ({error})。检查网络或切换下载源后重试。')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def wheel_info(base):
    return [dict(row, source='wheel') for row in read_json(base/'wheels.json')]


def wheel_tree(wheels, downloads, runtime, tools):
    """Stage the runtime without invoking pip or executing wheel install scripts."""
    packages = runtime / 'Lib' / 'site-packages'
    for row in wheels:
        src = downloads / row['file']
        if not valid(src, row):
            raise ValueError('Invalid wheel ' + src.name)
        package = row['file'].split('-')[0]
        dest = tools if package in ('onnx', 'ml_dtypes') else packages
        with zipfile.ZipFile(src) as wheel:
            for member in wheel.infolist():
                name = member.filename
                if member.is_dir() or name.endswith('.pyc'):
                    continue
                names = name.split('/')
                if names[0].endswith('.data'):
                    if names[1] not in ('purelib', 'platlib'):
                        continue
                    name = '/'.join(names[2:])
                if set(names) & {'test', 'tests', '__pycache__'}:
                    continue
                target = safe(dest, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with wheel.open(member) as stream, target.open('wb') as output:
                    shutil.copyfileobj(stream, output)
    # The installed service may start before Qt on a clean Windows PC.
    for dll in (packages / 'PySide6').glob('*140*.dll'):
        shutil.copy2(dll, runtime/dll.name)
    (runtime/'python312._pth').write_bytes(
        b'python312.zip\r\n.\r\nLib\\site-packages\r\nimport site\r\n')


def get_wheels(wheels, cache, fetcher):
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(fetcher.fetch, cache/row['file'], row, False) for row in wheels]
        for job in as_completed(jobs):
            try:
                job.result()
            except Exception:
                fetcher.halted.set()
                raise


def prepare_base(base, work):
    """Re-extract the known program and runtime on every retry."""
    stage = work/'stage'
    runtime = stage/'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    for src in (base/'boot').iterdir():
        if src.is_file():
            shutil.copyfile(src, runtime/src.name)
    with zipfile.ZipFile(base/'app.zip') as files:
        for member in files.infolist():
            target = safe(stage, member.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            with files.open(member) as src, target.open('wb') as out:
                shutil.copyfileobj(src, out)
    return runtime


def quantize(work, expected):
    """Generate MacBERT using the exact same recipe as prepare_learning.py."""
    tools = work/'tools'
    runtime = work/'stage'/'runtime'
    target = work/'stage'/'models'/'learning'/'macbert.int8.onnx'
    emit('STATUS', '正在准备中文纠错模型', '在本机完成 INT8 量化，可能需要几分钟。')
    if target.is_file() and digest(target) == expected:
        return
    # Import directly from the two verified wheel trees, including in Chinese user profiles.
    sys.path[:0] = [str(tools), str(runtime/'Lib'/'site-packages')]
    with os.add_dll_directory(str(runtime)), chdir(tools):
        from onnxruntime.quantization import quantize_dynamic, QuantType
        tmp = Path('macbert.tmp.onnx')
        tmp.unlink(missing_ok=True)
        quantize_dynamic('model.onnx', str(tmp), weight_type=QuantType.QInt8,
                         op_types_to_quantize=['MatMul', 'Gather'], per_channel=True)
        if digest(tmp) != expected:
            raise ValueError('中文纠错模型校验未通过，请检查运行环境。')
        tmp.replace(target)


def prepare(base, work, first):
    models, wheels = read_json(base/'sources.json'), wheel_info(base)
    fetcher = Fetcher(sum(x['size'] for x in models + wheels), work/'cancel', first)
    emit('STATUS', '正在检查运行环境', '准备程序文件与本地音频组件。')
    runtime = prepare_base(base, work)
    fetcher.check()
    get_wheels(wheels, work/'wheels', fetcher)
    emit('STATUS', '正在安装运行库', '准备语音识别引擎与桌面组件。')
    wheel_tree(wheels, work/'wheels', runtime, work/'tools')
    fetcher.check()

    def model(row):
        folder = work if row['file'].startswith('tools/') else work/'stage'
        target = safe(folder, row['file'])
        fetcher.fetch(target, row, split=True)

    # Fetch small tokenizer/config files concurrently, then one large model at a time.
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(model, rec) for rec in models if rec['size'] < BLOCK]
        for job in as_completed(jobs):
            try:
                job.result()
            except Exception:
                fetcher.halted.set()
                raise
    for row in sorted(models, key=lambda r: r['size']):
        if row['size'] >= BLOCK:
            model(row)
    fetcher.check()
    quantize(work, next(x['output'] for x in models if 'output' in x))
    fetcher.check()
    emit('STATUS', '正在检查安装文件', '验证桌面应用与识别引擎能否载入。')
    check = "import sys;sys.path.insert(0,sys.argv[1]);import app,service,engine," \
            "openvino,openvino_genai,onnxruntime,kaldi_native_fbank"
    result = subprocess.run([str(runtime/'python.exe'), '-I', '-B', '-X', 'utf8', '-c',
                             check, str(runtime.parent)], cwd=runtime.parent,
                            capture_output=True, timeout=120, creationflags=CREATE_NO_WINDOW)
    if result.returncode:
        sys.stderr.buffer.write(result.stderr[-2000:])
        raise RuntimeError('运行库加载失败，请检查系统版本与可用内存。')
    fetcher.check()
    emit('READY')


if __name__ == '__main__':
    try:
        prepare(Path(__file__).resolve().parent, Path(sys.argv[1]).resolve(), sys.argv[2])
    except Cancelled:
        sys.exit(2)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        emit('ERROR', str(exc)[:220])
        sys.exit(1)
