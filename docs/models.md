# 模型来源与构建文件 · Models and build files

[中文安装步骤](../README.md) · [English installation](../README.en.md) · [中文指南](guide.zh-CN.md) · [English guide](guide.en.md)

听屿把模型保存在本地的 `models` 目录。首次构建需要联网。安装后的听写服务读取本地模型，语音识别不依赖云端 API。仓库只提供源码、模型清单及准备脚本。模型文件、个人语音、训练数据和本机日志不随仓库分发。

The first build fetches assets into `models`. After installation, the service reads the local files and transcribes audio without a cloud API. This source distribution excludes model weights, personal audio, training profiles and local logs.

## Windows 在线安装包 · Windows online installer

普通用户可下载 [GitHub 发行版](https://github.com/g28757/TingYu/releases/tag/v1.0.0) 或 [Gitee 发行版](https://gitee.com/g28757/TingYu/releases/tag/v1.0.0)。EXE 内含程序、Python 3.12.10 嵌入版、文本辅助程序、Silero VAD、Nearfield、CAM++、GTCRN、字音表、纠错词表及其许可说明。其余模型与运行库在安装时联网获取。语音识别模型的两个公开校准样例来自 SenseVoice 仓库，个人音频不进入安装包。

The [GitHub](https://github.com/g28757/TingYu/releases/tag/v1.0.0) and [Gitee](https://gitee.com/g28757/TingYu/releases/tag/v1.0.0) installers include the app, embedded Python 3.12.10, the native helper, Silero VAD, Nearfield, CAM++, GTCRN, pronunciation tables, the spelling vocabulary and their notices. Other models and dependencies are downloaded at install time. The two calibration clips are public samples from the SenseVoice repository. Personal audio is excluded.

1. 安装器核对固定版本的 PyPI 软件包和模型校验值。大模型按 2 MiB 分片下载，每个分片独立核验，完整文件再次验证。标点模型使用[相同哈希的 INT8 版本](https://huggingface.co/ranger810/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8/tree/5cccf43af83e4fc50d1d55b8410312e87709be70)。MacBERT 在本地量化并核对输出。
2. 管理员权限仅用于写入受保护的程序目录和维护服务。安装器对照内置 SHA-256 清单复制文件，并为发起安装的 Windows 账户创建快捷方式。

Setup checks pinned PyPI wheels and model files. Large models are verified in 2 MiB blocks and again as complete files. The [INT8 punctuation download](https://huggingface.co/ranger810/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8/tree/5cccf43af83e4fc50d1d55b8410312e87709be70) has the same hash as the source build. MacBERT is quantized and verified locally. Only the protected installation and service changes require administrator privileges. The elevated installer copies files against an embedded SHA-256 list. Shortcuts belong to the Windows account that started setup.

[安装包构建说明 · Setup build](https://github.com/g28757/TingYu/tree/v1.0.0/installer) · [第三方组件 · Third-party components](https://github.com/g28757/TingYu/blob/v1.0.0/installer/ThirdParty.txt)

## 识别与检测 · Recognition and detection

| 用途 / Role | 模型与来源 / Asset | 文件与执行设备 / Build input and preferred device |
| --- | --- | --- |
| 语音检测 / Speech detection | [Silero VAD](https://github.com/snakers4/silero-vad) 6.3 | [requirements.txt](../requirements.txt) · [download.py](../download.py) · NPU, CPU fallback |
| 实时草稿与字词时间 / Preview and timing | [SenseVoiceSmall ONNX](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17) | [manifest-k.json](../manifest-k.json) · NPU, CPU fallback |
| 上下文识别 / Contextual recognition | [Qwen3-ASR 1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) · [OpenVINO INT8](https://huggingface.co/paloik/Qwen3-ASR-1.7B-int8-ov) | [manifest-q.json](../manifest-q.json) · GPU, CPU fallback |
| 第二路识别 / Second decoder | [FireRedASR2-AED](https://huggingface.co/FireRedTeam/FireRedASR2-AED) · [ONNX INT8](https://huggingface.co/csukuangfj2/sherpa-onnx-fire-red-asr2-zh_en-int8-2026-02-26) | [manifest-f.json](../manifest-f.json) · CPU |

[download.py](../download.py) 从 Silero 安装包中复制 ONNX 文件并校验哈希。其他三个清单记录模型版本、文件大小和哈希。下载脚本按分片获取文件，合并后再次校验。可通过 `HF_ENDPOINT` 选择 Hugging Face 下载地址，默认使用 `https://hf-mirror.com`。

[download.py](../download.py) verifies the bundled Silero ONNX file. The three manifests pin the other revisions, sizes and hashes. Downloads are assembled from chunks and checked before being placed in the model directory. Set `HF_ENDPOINT` to choose a different Hugging Face host. The default is `https://hf-mirror.com`.

## 人声、降噪与纠错 · Speakers, enhancement and corrections

| 功能 / Feature | 模型或组件 / Source | 准备脚本 / Script |
| --- | --- | --- |
| 近讲优先 / Near-field extraction | [Nearfield v2.2](https://github.com/Ground-State-Foundry/nearfield/tree/63a68eb3b8ccbbf62c61b9fae59a8bc5544547eb) | [prepare_voice.py](../prepare_voice.py) |
| 目标人声分离 / Target-speaker extraction | [VoxLock v2](https://huggingface.co/arbazsiddiqui/voxlock) | [prepare_voice.py](../prepare_voice.py) |
| 声纹核验 / Speaker matching | [3D-Speaker CAM++](https://modelscope.cn/models/iic/speech_campplus_sv_zh_en_16k-common_advanced) · [sherpa-onnx export](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) | [prepare_voice.py](../prepare_voice.py) |
| 强降噪 / Strong noise reduction | [GTCRN](https://github.com/Xiaobin-Rong/gtcrn/tree/502ebfab64da7c4a9af78dcb9c6ceef1ebb01c73) | [prepare_learning.py](../prepare_learning.py) |
| 中文语境 / Chinese context | [MacBERT4CSC](https://huggingface.co/shibing624/macbert4csc-base-chinese) | [prepare_learning.py](../prepare_learning.py) · 本机 INT8 量化 / local INT8 quantization |
| 中英文标点 / Bilingual punctuation | [CT-Transformer](https://modelscope.cn/models/iic/punc_ct-transformer_zh-cn-common-vocab272727-pytorch/summary) · [sherpa-onnx export](https://github.com/k2-fsa/sherpa-onnx/releases/tag/punctuation-models) | [prepare_learning.py](../prepare_learning.py) |
| 拼音与字调 / Pinyin and lexical tones | [pypinyin](https://github.com/mozillazg/python-pinyin) 0.55.0 | [prepare_learning.py](../prepare_learning.py) · [prepare_voice.py](../prepare_voice.py) |

学习模块生成的资源校验值见 [manifest-learning.json](../manifest-learning.json)。声纹模块的固定版本和校验值在 [prepare_voice.py](../prepare_voice.py) 中。两套准备脚本会生成相应的来源说明。请按上游项目各自的许可使用模型、依赖和数据。

[manifest-learning.json](../manifest-learning.json) records the expected learning assets. [prepare_voice.py](../prepare_voice.py) pins the speaker assets and checksums. Both preparation scripts write attribution files for the downloaded components. Consult the respective upstream terms before reusing or distributing third-party models, dependencies or data.

## 构建与验证 · Packaging and verification

- [build_reader.py](../build_reader.py) 使用 Visual Studio 的 x64 C++ 工具链和 Windows SDK 构建两个组件。[InputWriter.cpp](../InputWriter.cpp) 负责定位输入框和写入本次听写，[RangeReader.cpp](../RangeReader.cpp) 负责定稿后的短时纠错观察。
- [stage.py](../stage.py) 在 `work\dist` 组装运行环境、应用代码及校验后的模型。请在支持硬链接的本地文件系统中构建。不要把整个输出目录或用户数据目录提交到 Git。
- [安装开机服务.cmd](../安装开机服务.cmd) 调用 [Install.ps1](../Install.ps1) 与 [Install-Service.ps1](../Install-Service.ps1)，创建 Windows 自动服务、桌面快捷方式和登录后运行的托盘入口。

The native writer and correction reader are built with the x64 MSVC toolchain and Windows SDK. The staging script collects the runtime, app and verified assets in `work\dist`. Build on a local volume that supports hard links. Keep generated packages and user data out of Git. The installer registers a Windows service, creates desktop shortcuts and starts the tray client after sign-in.

边说边写的测试使用独立 Windows 桌面、临时文本框和模拟麦克风。浏览器测试使用独立的临时配置和本机页面。它们验证真实控件的选区和最终文字，不向当前桌面发送模拟按键。最后两项分别需要本机装有 Chrome、Edge。

Live typing tests use temporary fields and a simulated microphone on an isolated Windows desktop. Browser tests use a temporary profile and a local page. They verify the actual selection and resulting text using test-only input delivery. They never inject global keystrokes into your session. The last two commands require Chrome and Edge respectively.

```powershell
python tests\check_input_writer.py
python tests\check_live_input.py --reuse
python tests\check_qt_input.py --reuse
python tests\check_web_input.py --reuse
python tests\check_web_input.py --reuse --edge
```

打包完成后，可在仓库根目录运行以下命令检查运行环境和资源。这个检查使用临时档案，不需要启动麦克风。加上 `--live` 可以在已安装的服务上复测本机推理。

After building, run this check from the repository root. It uses a temporary profile and a simulated microphone. Append `--live` to test against an installed, running inference service.

```powershell
$dist = (Resolve-Path .\work\dist).Path
& "$dist\runtime\python.exe" -I -B -X utf8 tests\check_package.py $dist .\manifest-learning.json
```
