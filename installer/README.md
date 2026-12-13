# 构建听屿在线安装包 · Build the TingYu online installer

[中文使用说明](../docs/guide.zh-CN.md) · [English user guide](../docs/guide.en.md) · [第三方组件 · Third-party notices](ThirdParty.txt)

## 发布维护者

普通用户可以从 [GitHub](https://github.com/g28757/TingYu/releases) 或 [Gitee](https://gitee.com/g28757/TingYu/releases) 直接下载 EXE。下列步骤用于在 Windows 11 x64 上构建安装器。

1. 按[源码构建说明](../README.md)准备 64 位 Python 3.12.10、依赖、MSVC、Windows SDK 和模型。保留 `prepare_learning.py` 下载的原始 MacBERT 文件，打包时用它生成分片校验值。
2. 在仓库根目录，以普通用户身份运行下方命令。使用 Windows 内置的 .NET Framework 4.x 编译器和 WPF。构建脚本下载并校验 [CPython 嵌入版](https://www.python.org/downloads/release/python-31210/)和[固定版本的运行库](wheels.json)。
3. 输出在 `work\release-v1\publish`。发布时只上传安装器和 `SHA256SUMS.txt`。构建脚本不会签名、注册服务或直接发布。清单与压缩包位于工作目录，用户档案、录音和旧的 `work\dist` 不作为打包输入。
4. 更新依赖或版本后要做全量构建，核对文件清单、下载链接、第三方声明和下方隔离验证。重新编译会改变可执行文件哈希，始终使用对应构建的校验文件。

## Release maintainers

End users can get the EXE directly from [GitHub](https://github.com/g28757/TingYu/releases) or [Gitee](https://gitee.com/g28757/TingYu/releases). To produce a Windows 11 x64 build, follow the [source instructions](../README.en.md) to install CPython 3.12.10, dependencies, MSVC and the Windows SDK, then prepare the models. Keep the original MacBERT weights downloaded by `prepare_learning.py` for computing block hashes.

Use a regular account at the repository root. The build uses the Windows .NET Framework 4.x compiler and WPF. It fetches and verifies [embedded CPython](https://www.python.org/downloads/release/python-31210/) and the [pinned wheels](wheels.json). It reads a file allowlist, excludes profiles and recordings, and does not use `work\dist`. It does not sign, install or publish automatically.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B installer\build.py
Get-FileHash -Algorithm SHA256 .\work\release-v1\publish\TingYu-1.0.0-Setup-x64.exe
```

Upload only the EXE and its matching `SHA256SUMS.txt` from `work\release-v1\publish`. Rebuild fully after any dependency or version change. Check the links, notices, manifest, hashes and isolated test before release. The executable digest can change between builds.

## 隔离验证 · Isolated check

在 64 位 Windows PowerShell 5.1 中运行。以下命令创建全新目录并下载约 5.41 GB，使用临时应用档案和模拟麦克风。可复用同一个 `$cache` 目录重试。此测试不注册服务、不创建快捷方式、不写入用户设置。Windows 管理员授权和真实服务注册需在专用测试系统验证。

Run the following in 64-bit Windows PowerShell 5.1. It uses a dedicated folder, downloads about 5.41 GB and exercises a temporary app profile with a simulated microphone. Reuse the same cache directory to retry. It checks both UI themes, copy verification, the packaged app, rejection of altered content and removal of managed files. It does not register a service or touch real shortcuts or personal settings. Test elevation and Windows service registration separately on a dedicated system.

```powershell
$cache = (New-Item -ItemType Directory -Path ("work\release-v1\qa-" + [guid]::NewGuid().ToString("N"))).FullName
[IO.File]::WriteAllText((Join-Path $cache 'cache.id'), '1.0.0', [Text.Encoding]::ASCII)
.\tests\check_setup.ps1 -Setup .\work\release-v1\publish\TingYu-1.0.0-Setup-x64.exe -Cache $cache
```
