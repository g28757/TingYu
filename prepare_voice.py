"""Fetch the pinned client-side voice models. Installation and runtime are offline."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import os
import shutil
import tempfile

from download import ROOT, TMP, CHUNK, fetch

DEST = ROOT / "models" / "voice"
_NEAR = "https://raw.githubusercontent.com/Ground-State-Foundry/nearfield/63a68eb3b8ccbbf62c61b9fae59a8bc5544547eb"
_VOX = os.environ.get("HF_ENDPOINT", "https://hf-mirror.com").rstrip("/") + (
    "/arbazsiddiqui/voxlock/resolve/1df3074af3359070ec1c08d9627f3a28d711b9b9/onnx/v2")
_CAMP = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
         "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")

FILES = {
    "n22b.onnx": (_NEAR + "/src/nearfield/nearfield-v2.2-best.onnx", 2554312,
                  "3a64ed4d3be788644b40dcf441152cbc2d66076f88220c66e837ae425cfbc0d4"),
    "vox-c.onnx": (_VOX + "/chunk_int8.onnx", 56560589,
                   "c50ffdc8d723fd4f91cb08889f3d0143491f95967b705f35c444a0b4afe88172"),
    "vox-e.onnx": (_VOX + "/enroll.onnx", 21023799,
                   "81f305c9b7a32f13d1401f53bb4c6301826a607c9e807e60912f36ef1b9fae29"),
    "camp.onnx": (_CAMP, 28281165, "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b"),
    "near-license.txt": (_NEAR + "/LICENSE", 11358,
                         "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    "near-notice.txt": (_NEAR + "/NOTICE", 394,
                        "d07d1a84955525391e6f85d0ccc48d5a380bc1944e9ae59874f1e9837e79f080"),
}
TONE_SHA = "8a9b10891c4bf573f0a642a398c646d948610a558b07c6dfb9a4a8de9adaf4a0"
NOTICE = """Local voice isolation assets, Apache License 2.0 (see near-license.txt).
Nearfield v2.2-best by Ground State Foundry. See near-notice.txt.
https://github.com/Ground-State-Foundry/nearfield
VoxLock v2, ONNX int8 streaming model and FP32 reference encoder by Arbaz Siddiqui.
https://huggingface.co/arbazsiddiqui/voxlock
3D-Speaker CAM++ Chinese-English verification model by Alibaba iic, ONNX export by sherpa-onnx.
https://www.modelscope.cn/models/iic/speech_campplus_sv_zh_en_16k-common_advanced
https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models
Model files are unmodified. The TingYu streaming and selection logic is local to the client.
tones.bin uses the first dictionary reading from pypinyin 0.55.0, see ../learning/pypinyin-LICENSE.txt.
"""


def valid(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def check(folder):
    for name, (_, size, digest) in FILES.items():
        if not valid(folder / name, size, digest):
            raise ValueError(f"Missing or corrupt voice model asset: {name}")
    if (folder / "NOTICE.txt").read_text(encoding="utf8") != NOTICE:
        raise ValueError("Missing voice asset notice")
    if not valid(folder / "tones.bin", 27648, TONE_SHA):
        raise ValueError("Invalid lexical tone table")


def prepare(cache=None):
    from pypinyin.constants import PINYIN_DICT
    from pypinyin.contrib.tone_convert import to_tone3
    DEST.mkdir(exist_ok=True, parents=True)
    TMP.mkdir(exist_ok=True, parents=True)
    for name, (url, size, digest) in FILES.items():
        target = DEST / name
        if valid(target, size, digest):
            continue
        pending = target.with_name(name + ".part")
        if cache and valid(Path(cache) / name, size, digest):
            shutil.copyfile(Path(cache) / name, pending)
        else:
            with tempfile.TemporaryDirectory(dir=TMP) as tmp, ThreadPoolExecutor(5) as pool:
                jobs = {}
                for start in range(0, size, CHUNK):
                    piece = Path(tmp) / str(start)
                    jobs[piece] = pool.submit(fetch, piece, url, start, min(size, start + CHUNK), size)
                with pending.open("wb") as out:
                    for part, task in jobs.items():
                        task.result()
                        with part.open("rb") as inp:
                            shutil.copyfileobj(inp, out)
        if not valid(pending, size, digest):
            raise ValueError(f"Invalid download: {name}")
        pending.replace(target)
    tones = bytearray(0xa000 - 0x3400)
    for i in range(0x3400, 0xa000):
        if i in PINYIN_DICT:
            final = to_tone3(PINYIN_DICT[i].split(",")[0], neutral_tone_with_five=True)[-1:]
            if final in ("1", "2", "3", "4", "5"):
                tones[i - 0x3400] = int(final)
    if hashlib.sha256(tones).hexdigest() != TONE_SHA:
        raise ValueError("Build the tone table with pypinyin 0.55.0")
    (DEST / "tones.bin").write_bytes(tones)
    (DEST / "NOTICE.txt").write_text(NOTICE, encoding="utf8")
    check(DEST)


if __name__ == "__main__":
    prepare()
