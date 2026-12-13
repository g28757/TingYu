"""Rebuild the offline language assets with pypinyin==0.55.0 and onnx==1.23.2."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from importlib import metadata
import hashlib
import io
import tarfile
import json
import os
from pathlib import Path
import shutil
import urllib.request
import zlib

from download import ROOT, TMP, CHUNK, fetch, verify

REPO = "shibing624/macbert4csc-base-chinese"
REVISION = "615e6e09ef9a69ec487bc7c641ec3a311e2c11b9"
FILES = {
    "model.onnx": {"size": 474336933, "lfs": {
        "sha256": "a4d9d6807c0c8bc9d014462a728e7212315630c669a6bd670b653154391a73f3"}},
    "vocab.txt": {"size": 109540, "blobId": "ca4f9781030019ab9b253c6dcb8c7878b6dc87a5"},
}
DEST = ROOT / "models" / "learning"
BUILD = ROOT / "work" / "macbert4csc-base-chinese" / "onnx"
GT_REV = "502ebfab64da7c4a9af78dcb9c6ceef1ebb01c73"
PUNCT = "sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8"


def punctuation():
    path = DEST / 'punct.int8.onnx'
    expected = '65a3fb9f5ad7bfb96bf69e0dc4481df97f6ee60513c1d94ce981ba6effd524b1'
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest()==expected:
        return
    url = f'https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/{PUNCT}.tar.bz2'
    with urllib.request.urlopen(url,timeout=120) as res:
        payload = res.read(64717757)
    if hashlib.sha256(payload).hexdigest()!='c0d5aa5f8eeb686032345e180bedf39319dc2e0556781c6264bcadba8328a6e1':
        raise ValueError("Unexpected punctuation archive")
    with tarfile.open(fileobj=io.BytesIO(payload),mode='r:bz2') as archive:
        data = archive.extractfile(PUNCT+'/model.int8.onnx').read()
    if hashlib.sha256(data).hexdigest()!=expected:
        raise ValueError("Unexpected CT-Transformer model")
    path.write_bytes(data)


def denoiser():
    for path, name, expected in (
        ("stream/onnx_models/gtcrn_simple.onnx", "gtcrn.onnx",
         "b4718df6228e7bdf1a8a435cf98f838636eb2fd331acabf86ba87c5192ebcb87"),
        ("LICENSE", "gtcrn-license.txt", "c467165e5860b4a7494ef4a6e2788e4115d95b5b8989bb5f86287089adddf794"),
    ):
        target = DEST / name
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
            continue
        with urllib.request.urlopen(f"https://raw.githubusercontent.com/Xiaobin-Rong/gtcrn/{GT_REV}/{path}",
                                    timeout=55) as reply:
            data = reply.read(800000)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Invalid GTCRN artifact")
        target.write_bytes(data)


def sources():
    TMP.mkdir(parents=True, exist_ok=True)
    BUILD.mkdir(parents=True, exist_ok=True)
    mirror = os.environ.get('HF_ENDPOINT', 'https://hf-mirror.com').rstrip("/")
    for name, rec in FILES.items():
        output = BUILD / name
        if verify(output, rec):
            continue
        size = rec["size"]
        url = f"{mirror}/{REPO}/resolve/{REVISION}/onnx/{name}"
        with ThreadPoolExecutor(8) as pool:
            parts = {}
            for start in range(0, size, CHUNK):
                part = TMP / f"macbert-{name}-{start}"
                parts[part] = pool.submit(fetch, part, url, start, min(start + CHUNK, size), size)
            with output.open("wb") as out:
                for part, task in parts.items():
                    task.result()
                    with part.open("rb") as chunk:
                        shutil.copyfileobj(chunk, out)
            if not verify(output, rec):
                raise ValueError("Hash mismatch " + name)
            for part in parts:
                part.unlink()


def license_file(package, name):
    dist = metadata.distribution(package)
    return dist.locate_file(next(p for p in dist.files if p.as_posix().endswith("/licenses/" + name)))


def build():
    from pypinyin.constants import PINYIN_DICT
    from pypinyin.contrib.tone_convert import to_normal
    from onnxruntime.quantization import quantize_dynamic, QuantType
    sources()
    DEST.mkdir(exist_ok=True, parents=True)
    denoiser()
    sounds = {chr(i): list(dict.fromkeys(to_normal(v).split(",")))[:2]
              for i, v in PINYIN_DICT.items() if 0x3400 <= i <= 0x9fff}
    raw = json.dumps(sounds, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    (DEST / "sounds.z").write_bytes(zlib.compress(raw, 9))
    shutil.copy2(license_file("pypinyin", "LICENSE.txt"), DEST / "pypinyin-LICENSE.txt")
    shutil.copy2(license_file("openvino", "LICENSE"), DEST / "Apache-2.0.txt")
    shutil.copy2(BUILD / "vocab.txt", DEST / "vocab.txt")
    tmp = BUILD / "int8.onnx"
    known = "abbf7cc723acdacc1e7f3fa65a8fa4b7792e233e5585fcbc13486ae1b9275fae"
    if not tmp.exists() or hashlib.sha256(tmp.read_bytes()).hexdigest() != known:
        # ONNX shape inference uses native filenames and may silently skip the
        # intermediate file on Windows when the absolute path includes Chinese.
        # Downloads have finished, so the build can switch directories safely.
        with chdir(BUILD):
            quantize_dynamic("model.onnx", tmp.name, weight_type=QuantType.QInt8,
                             op_types_to_quantize=["MatMul", "Gather"], per_channel=True)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != known:
            raise ValueError("Unexpected MacBERT INT8 output. Check the pinned build dependencies.")
    shutil.copy2(tmp, DEST / "macbert.int8.onnx")
    punctuation()
    (DEST / "NOTICE.txt").write_text(
        f"MacBERT4CSC by shibing624, Apache-2.0\nhttps://huggingface.co/{REPO}/tree/{REVISION}\n"
        "TingYu applies local per-channel INT8 quantization to the ONNX export.\n"
        "Syllable table derived from pypinyin 0.55.0 (MIT), https://github.com/mozillazg/python-pinyin\n"
        f"GTCRN by Rong Xiaobin (MIT), https://github.com/Xiaobin-Rong/gtcrn/tree/{GT_REV}\n"
        "Bilingual CT-Transformer, DAMO Academy / FunASR, INT8 export by sherpa-onnx.\n"
        "https://modelscope.cn/models/iic/punc_ct-transformer_zh-cn-common-vocab272727-pytorch/summary\n"
        f"https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/{PUNCT}.tar.bz2\n",
        encoding="utf-8")
    print("Local text model and", len(sounds), "syllables ready")


if __name__ == "__main__":
    build()
