# TingYu · 听屿

[简体中文](README.md) · **English** · [User guide](docs/guide.en.md) · [GitHub](https://github.com/g28757/TingYu) · [Gitee](https://gitee.com/g28757/TingYu)

TingYu is a local dictation app for Windows 11. It recognizes Mandarin, English and speech that switches between both languages. Focus a text field, hold **Ctrl + Win**, wait for the green waveform, speak and release. You can start another dictation while the previous one is still being processed.

**Current source builds support [live typing](docs/guide.en.md#live-typing)**. TingYu remembers the field selected at the start of each press. In supported editors it types a draft as you speak and revises the changed part as results arrive. If it cannot safely write back after a focus change, it keeps the complete result in **听写台** (Dictation) for you to copy. The v1.0.0 installer below still inserts completed phrases.

**Download for Windows 11 x64** · [GitHub installer](https://github.com/g28757/TingYu/releases/download/v1.0.0/TingYu-1.0.0-Setup-x64.exe) · [Gitee installer](https://gitee.com/g28757/TingYu/releases/download/v1.0.0/TingYu-1.0.0-Setup-x64.exe) · [Installation and removal guide](docs/guide.en.md)

### Install v1.0.0

1. Download `TingYu-1.0.0-Setup-x64.exe` from either site, about 42 MB. It includes Python. No developer tools are required. The installer and app use Simplified Chinese.
2. Double-click the file and choose **开始安装** (Install). Allow **14 GB** of free space. Setup downloads about **5.41 GB** of models and runtime packages. Reopen the installer to resume after a network interruption. It reuses verified files and model blocks.
3. Approve the Windows administrator prompt to install to `C:\Program Files\TingYu` and register the startup service. Select **打开听屿** (Open TingYu). The installed files use about 5.5 GB, plus model caches and any recordings you keep.

This installer is unsigned. Compare its SHA-256 digest with the one on the [GitHub release](https://github.com/g28757/TingYu/releases/tag/v1.0.0) or the [Gitee release](https://gitee.com/g28757/TingYu/releases/tag/v1.0.0). TingYu keeps up to 10 GB of recordings locally by default. You can turn this off in Settings.

![TingYu dictation window with an example mixing Mandarin and English](docs/images/dictation.png)

> Speech recognition and personalization work offline after installation. Screenshots use simulated text and a temporary test profile. The source build instructions below are for developers.

## Try your first dictation

1. Open **听屿** and wait for the engine status at the bottom left to show it is ready. Select a microphone under **设置** (Settings). The list refreshes when you connect or remove a device.
2. Click inside Notepad and hold **Ctrl + Win**. An orange ring means the microphone is starting. Begin speaking when the waveform turns green and **可以说话了** (Ready to speak) appears.
3. Try “请帮我检查 Python 项目里的 API 配置” or “Check the API settings in my Python project.” Release either key to stop recording. Let the text settle before editing or sending. TingYu never presses Enter to submit a message.
4. To correct a word, select it on **听写台** (Dictation), choose **标记纠错** (Mark an error) and confirm the intended spelling. Review or undo learned corrections under **个人学习** (Personal learning).

The microphone stays closed between presses. Words spoken before the device starts delivering audio cannot be recovered. With a slow Bluetooth microphone, hold the shortcut across several sentences and let natural pauses separate them. When using the v1.0.0 installer, keep the original input field focused.

> **Available in source builds only.** If your Bluetooth microphone starts slowly, enable [内置麦补开头](docs/guide.en.md#optional-built-in-microphone-for-the-first-words) under **设置 → 听写** (Settings → Dictation). The built-in array can capture the first words while Bluetooth starts, then hand over automatically. This can pick up more background sound. The option is off by default and is absent from the v1.0.0 installer.

## What it does

| Feature | How it works |
| --- | --- |
| Live preview | Silero VAD detects speech. SenseVoiceSmall displays a draft that can change as you speak. The floating indicator adapts to light and dark windows and has adjustable transparency. |
| Bilingual transcription | FireRedASR2 and Qwen3-ASR 1.7B decode in parallel. TingYu aligns their words and checks disagreements. A Qwen-only mode is also available. |
| Speech capture | Choose adaptive processing, strong noise reduction or the original signal. Foreground filtering offers a device-based default, near-field priority, an enrolled-speaker mode and an off switch. |
| Punctuation and vocabulary | A bilingual punctuation model uses pause information. An optional pitch-based check helps with Chinese questions. Application-specific vocabulary, fixed spellings and contextual corrections handle technical terms. |
| Dialects and pronunciation | Name your own dialect profile or try the built-in Bengbu examples. Teach preferred written Mandarin forms. Reading practice includes 170 targets in 10 groups, custom prompts and a second sentence for verification. |

Before using **只听我** (Only me), enroll your voice under **管理我的声音**. Try normal speech, quiet speech and short phrases in separate takes. Up to six takes are supported. **近讲优先** (Near-field priority) estimates which voice is closest to the microphone. Similar voices, overlapping speech and clipping can still cause omissions or interference. Speaker filtering is unsuitable for identity verification.

## Build and install

**Environment** · Windows 11 x64, 64-bit CPython 3.12.10, [uv](https://docs.astral.sh/uv/), Visual Studio 2022 Build Tools with the C++ x64 toolchain and a Windows 10 or 11 SDK. MSVC builds the native input and correction helpers. Allow roughly 20 GB of free space for model files, build caches and the installed app, plus space for any recordings you keep.

**Tested hardware** · Intel Core Ultra 7 155H, 32 GB of RAM, Intel Arc integrated graphics and Intel AI Boost. TingYu prefers the NPU for speech detection and live previews, the GPU for Qwen, and the CPU for FireRed. CPU fallback is available when an accelerator cannot be used. Other devices and drivers may behave differently.

### 1. Get the source

Run one clone command in PowerShell, then enter the project folder. You can also download and extract the source archive.

```powershell
git clone https://github.com/g28757/TingYu.git
# Alternatively, use Gitee
# git clone https://gitee.com/g28757/TingYu.git
Set-Location TingYu
```

### 2. Install dependencies and prepare the models

```powershell
uv venv --python 3.12.10 .venv
uv pip install --python .venv\Scripts\python.exe --no-deps -r requirements.txt
uv pip install --python .venv\Scripts\python.exe pypinyin==0.55.0 onnx==1.23.2

.\.venv\Scripts\python.exe download.py
.\.venv\Scripts\python.exe prepare_learning.py
.\.venv\Scripts\python.exe prepare_voice.py
```

If PyPI is slow from your location, you can append `--index-url https://pypi.tuna.tsinghua.edu.cn/simple` to both `uv pip install` commands to use the Tsinghua mirror.

Keep `--no-deps` in the first install command. The runtime only uses the ONNX file in the Silero package and can run without PyTorch. Model weights are downloaded separately. The scripts verify the files and create about 4.9 GB of model assets. The default Hugging Face endpoint is `hf-mirror.com`. To use the official host, run `$env:HF_ENDPOINT = 'https://huggingface.co'` before the Python scripts. GitHub Releases and raw GitHub files must also be reachable. If a download stops, resolve the connection issue and rerun that script.

### 3. Run tests, build and install

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe stage.py
.\安装开机服务.cmd
```

Check each step for errors before continuing. `stage.py` compiles both native helpers, assembles an isolated runtime in `work\dist` and checks the models. The installer requests administrator approval, copies the app to `C:\Program Files\TingYu`, creates shortcuts and registers the automatic `TingYuASR` service. Initial model loading can take about a minute.

Windows starts the inference service at boot. The service loads models without opening a microphone. After sign-in, a tray app handles the shortcut and microphone. Dictation is disabled on the sign-in and lock screens. Check the service with `Get-Service TingYuASR`. From the repository root, run `.\检查服务.ps1` to see the active inference devices and loading status.

## Recordings, corrections and privacy

![Playback with original audio, the audio submitted for transcription and an in-memory reprocessing preview](docs/images/replay.png)

- **Defaults.** TingYu keeps the latest 30 text entries. It also stores two audio tracks per dictation, with a combined limit of 10 GB. The oldest recordings are removed when space is needed. The original microphone track can contain other voices even in Only me mode. Disable recording storage in **设置 → 隐私与设备 → 保存听写录音**.
- **Diagnosing missing words.** Open **录音回放** (Playback) to compare the two tracks. Select **重新处理** (Reprocess) to hear how the current algorithm handles the original. This preview stays in memory and leaves both saved tracks intact.
- **Training requires confirmation.** In **核对并训练** (Review and train), select 0.2–12 seconds, verify the transcript, confirm that only your voice is present and choose **确认训练**. The personal classifier uses the latest 256 confirmed recording segments and confirmed reading samples. The underlying speech model weights stay unchanged.
- **Removing data.** Deleting a recording leaves its confirmed training features in place. Undo training for that recording or clear all recording-based training in Personal learning. Settings, history, speaker data and recordings are encrypted with Windows DPAPI for the current user under `%LOCALAPPDATA%\TingYu`.
- **Edits in other apps.** By default, the app can check the text it just inserted in supported fields for up to 45 seconds to learn short corrections. You can disable this globally or for specific apps. This feature learns text edits without adding recordings to training.

## Interpreting the benchmarks

On 180 public ASCEND clips, the combined character and word error rate changed from **8.71% to 8.15%**. The comparison counted Chinese characters, English words and runs of digits. Deletions decreased from 55 to 43 and insertions increased from 36 to 42. It evaluated fusion and reranking of candidate transcripts. It did not measure Bluetooth startup, speaker filtering or the accuracy of a specific person's accent.

[Usage and test details](docs/guide.en.md) · [中文指南](docs/guide.zh-CN.md) · [Model sources and build files](docs/models.md)

Models, datasets and dependencies have their own licenses. The repository includes preparation scripts and checksums. Third-party model weights, personal audio and training profiles are excluded.
