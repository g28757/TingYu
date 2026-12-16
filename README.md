# 听屿 TingYu

**简体中文** · [English](README.en.md) · [详细使用指南](docs/guide.zh-CN.md) · [GitHub](https://github.com/g28757/TingYu) · [Gitee](https://gitee.com/g28757/TingYu)

听屿是一款运行在 Windows 11 上的本地语音输入工具。把光标放进文本框，按住 **Ctrl + Win**，等绿色声波亮起后说话，松开结束。支持普通话、英语和中英混说。上一段还在处理时，可以继续说下一段。

**当前源码支持[边说边写](docs/guide.zh-CN.md#边说边写)**。按下快捷键时锁定原输入框，在支持的编辑器中先写草稿，定稿后修正变化的部分。切走后无法安全写回时，完整结果留在「听写台」供手动复制。下方的 v1.0.0 安装包仍按已完成的片段输入。

**下载 Windows 11 x64 安装包**　[GitHub 直接下载](https://github.com/g28757/TingYu/releases/download/v1.0.0/TingYu-1.0.0-Setup-x64.exe) · [Gitee 直接下载](https://gitee.com/g28757/TingYu/releases/download/v1.0.0/TingYu-1.0.0-Setup-x64.exe) · [安装与卸载指南](docs/guide.zh-CN.md)

### 直接安装 v1.0.0

1. 从任一站点下载 `TingYu-1.0.0-Setup-x64.exe`，约 42 MB。内置 Python，无需安装开发工具。安装程序和应用的界面为简体中文。
2. 双击运行，点「开始安装」。首次需要联网下载约 **5.41 GB** 的模型与运行库，建议预留 **14 GB** 空间。网络中断后再次运行即可复用已校验的文件和模型分片。
3. Windows 请求管理员授权后，安装器会将文件写入 `C:\Program Files\TingYu` 并注册开机服务。完成后点「打开听屿」。安装目录约 5.5 GB，另需留出模型缓存和录音空间。

本版安装包未使用代码签名证书。可在 [GitHub 发行页](https://github.com/g28757/TingYu/releases/tag/v1.0.0) 或 [Gitee 发行页](https://gitee.com/g28757/TingYu/releases/tag/v1.0.0) 对照 SHA-256。默认在本机保留最多 10 GB 的听写录音，可在设置中关闭。

![听屿听写台，展示中英文混说和标记纠错入口](docs/images/dictation.png)

> 安装后可离线听写，个人学习在本机完成。截图来自临时测试档案，使用模拟内容。开发者可查看下方的源码构建流程。

## 第一次听写

1. 安装后打开「听屿」，等左下角的本地引擎就绪。在「设置」选择麦克风。插拔设备时列表会自动刷新。
2. 在记事本中单击输入位置，按住 **Ctrl + Win**。橙色圆环表示麦克风正在启动，看到绿色声波和「可以说话了」再开口。
3. 例如说“请帮我检查 Python 项目里的 API 配置”。松开任意一个按键结束收音。等文字定稿后再编辑或发送，听屿不会替你按回车。
4. 如果拼写有误，在听写台选中错词，点「标记纠错」并确认正确写法。也可以在「个人学习」里查看或撤销记忆。

待机时麦克风保持关闭，按键前和设备就绪前的声音无法补录。蓝牙麦克风启动较慢时，可以一直按住，利用自然停顿分段。使用 v1.0.0 安装包时，请保持原输入框的焦点。

> **源码版新增，v1.0.0 安装包尚未包含。** 如果蓝牙麦启动较慢，可在「设置 → 听写」开启[内置麦补开头](docs/guide.zh-CN.md#蓝牙麦克风和第一句话)。按住听写时，内置阵列可先收音，蓝牙麦就绪后自动接手。开头可能收进更多环境声，开关默认关闭。

## 主要功能

| 需求 | 听屿的处理方式 |
| --- | --- |
| 实时预览 | Silero VAD 检测语音，SenseVoiceSmall 显示可更新的草稿。悬浮窗根据前台页面明暗切换配色，透明度可调。 |
| 中英混说 | 默认并行运行 FireRedASR2 和 Qwen3-ASR 1.7B，按字词对齐并复核分歧。也可以单独使用 Qwen3-ASR。 |
| 改善收音 | 可选择智能增强、强降噪或原声。人声筛选支持「跟随麦克风」「近讲优先」「只听我」和「不筛选」。 |
| 句子与术语 | 结合标点模型和停顿断句，可选语气辅助问号。词库按程序切换，支持技术词、固定拼写和语境纠错。 |
| 方言与发音 | 可以自建和命名方言档案，内置蚌埠话示例，可学习对应的普通话书面表达。朗读练习含 10 组、170 个目标，支持自建题和换句验证。 |

「只听我」需要先录入声音，建议分别录入正常音量、轻声和短句，最多 6 份。近讲优先只能估计哪一路人声更突出。多人重叠、声音相近或设备削波时，仍可能漏字或串音。请勿用人声筛选验证身份。

## 从源码安装

**环境**　Windows 11 x64、64 位 CPython 3.12.10、[uv](https://docs.astral.sh/uv/)、Visual Studio 2022 C++ 生成工具和 Windows 10/11 SDK。构建辅助组件需要 MSVC x64。建议为模型、构建缓存和安装目录预留约 20 GB 可用空间，另为选择保留的录音留出空间。

**硬件参考**　测试机使用 Core Ultra 7 155H、32 GB 内存、Intel Arc 核显和 Intel AI Boost。优先使用 NPU 做检测和预览，核显运行 Qwen，CPU 运行 FireRed。部分加速设备不可用时可回退到 CPU，速度取决于设备和驱动。这是一套测试配置，其他硬件尚未全面验证。

### 1. 获取源码

任选一个地址，在 PowerShell 中执行。也可以从页面下载源码压缩包，解压后进入项目根目录。

```powershell
git clone https://github.com/g28757/TingYu.git
# 或使用 Gitee
# git clone https://gitee.com/g28757/TingYu.git
Set-Location TingYu
```

### 2. 安装依赖并准备模型

```powershell
uv venv --python 3.12.10 .venv
uv pip install --python .venv\Scripts\python.exe --no-deps -r requirements.txt
uv pip install --python .venv\Scripts\python.exe pypinyin==0.55.0 onnx==1.23.2

.\.venv\Scripts\python.exe download.py
.\.venv\Scripts\python.exe prepare_learning.py
.\.venv\Scripts\python.exe prepare_voice.py
```

如果访问 PyPI 较慢，可以给两条 `uv pip install` 命令加上 `--index-url https://pypi.tuna.tsinghua.edu.cn/simple`。

请保留 `--no-deps`。程序只使用 Silero 包中的 ONNX 文件，运行时无需安装 PyTorch。仓库不附带模型权重。下载脚本会校验文件，模型目录约 4.9 GB。Hugging Face 文件默认通过 `hf-mirror.com` 获取，也可在运行下载脚本前设置 `$env:HF_ENDPOINT = 'https://huggingface.co'`。另需能访问 GitHub 发布文件和原始文件。若下载中断，解决网络问题后重跑对应脚本。

### 3. 测试、构建和安装

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe stage.py
.\安装开机服务.cmd
```

上一步失败时先检查错误，再继续执行。`stage.py` 会编译输入和纠错组件，生成 `work\dist` 并校验模型。安装脚本需要管理员授权，将应用装到 `C:\Program Files\TingYu`，创建快捷方式并注册 `TingYuASR` 自动服务。首次加载模型可能需要约一分钟。

服务在 Windows 开机时加载模型，不采集声音。用户登录后托盘程序接管快捷键和麦克风。锁屏和登录界面不接收听写。可用 `Get-Service TingYuASR` 检查状态，或在项目根目录运行 `.\检查服务.ps1` 查看实际推理设备和加载结果。

## 录音、纠错与隐私

![录音回放，支持原声、识别用音频与新版试听](docs/images/replay.png)

- **默认保存**　最近 30 条听写文字和两版录音分别管理。麦克风原声与识别用音频合计最多 10 GB，达到上限时淘汰最早的录音。原声可能包含旁人，即使开启「只听我」也一样。可在「设置 → 隐私与设备」中关闭录音保存。
- **检查漏字**　在「录音回放」中切换两个音轨，或点「重新处理」试听当前算法的效果。试听使用内存，保留原来的两版文件。
- **确认后训练**　普通录音只有在「核对并训练」中选段、核对文字、确认仅有本人声音并点「确认训练」后，才加入训练。可选 0.2～12 秒，最多保留最近 256 个确认选段的特征。个人分类器同时使用已确认的朗读样本，基础语音模型权重保持原样。
- **分别撤销**　删除录音不会移除已确认的发音特征。需要移除时可先撤销该条训练，也可在个人学习里清除录音训练。设置、历史、录音与声纹保存在 `%LOCALAPPDATA%\TingYu`，由当前 Windows 账户的 DPAPI 加密保护。
- **其他软件中的纠错**　默认可在支持的输入框里短暂核对刚写入的文字，最长 45 秒，只学习符合条件的文字修改。可针对敏感应用关闭，也可全局停用。此功能不会把录音送入个人模型。

## 如何看待实测结果

在 180 段 ASCEND 公开语音的候选对照测试中，按汉字、英文单词和连续数字串计算，旧版到新版的总错误率为 **8.71% → 8.15%**。漏字词从 55 降到 43，多出的字词从 36 增到 42。该测试比较融合与复核策略，没有计入蓝牙启动、人声筛选或个人口音的影响。

[使用指南与测试细节](docs/guide.zh-CN.md) · [English guide](docs/guide.en.md) · [模型来源与构建文件](docs/models.md)

模型、语音素材和依赖各有自己的许可。仓库包含下载与校验脚本，未随源码分发第三方模型权重、个人语音或训练档案。
