"""Build the Windows UI Automation helpers for dictation and correction."""
from pathlib import Path
import os
import subprocess

ROOT = Path(__file__).resolve().parent
WPF = Path(os.environ["SystemRoot"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "WPF"


def build(test=False, *, writer=False):
    name = "Input" if writer else "Range"
    source = ROOT / ("InputWriter.cpp" if writer else "RangeReader.cpp")
    dest = ROOT / "work" / (("Test" if test else "TingYu") + name + ".exe")
    dest.parent.mkdir(exist_ok=True, parents=True)
    programs = Path(os.environ["ProgramFiles(x86)"])
    locator = programs / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    vs = subprocess.check_output([str(locator), "-latest", "-products", "*", "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath",
        "-utf8"]).decode("utf-8-sig").strip()
    tools = max((Path(vs) / "VC" / "Tools" / "MSVC").glob("14.*"))
    kits = programs / "Windows Kits" / "10"
    sdk = max((kits / "Include").glob("10.*"), key=lambda v: list(map(int, v.name.split("."))))
    includes = [tools/"include", *(sdk / d for d in ("ucrt", "shared", "um", "winrt"))]
    libs = [tools/"lib"/"x64", *(kits/"Lib"/sdk.name/d/"x64" for d in ("um", "ucrt"))]
    args = [str(tools/"bin"/"Hostx64"/"x64"/"cl.exe"), "/nologo", "/std:c++17", "/EHsc", "/MT",
            "/O2", "/W3", "/GS", "/guard:cf", "/utf-8", "/DUNICODE", "/D_UNICODE"]
    if test:
        args.append("/DTINGYU_INPUT_FIXTURE" if writer else "/DTINGYU_RANGE_FIXTURE")
    subprocess.run([*args, *["/I" + str(d) for d in includes], str(source),
                    "/Fo:" + str(dest.with_suffix(".obj")), "/Fe:" + str(dest),
                    "/link", "/SUBSYSTEM:WINDOWS", "/DYNAMICBASE", "/NXCOMPAT", "/guard:cf",
                    *["/LIBPATH:" + str(d) for d in libs],
                    "kernel32.lib", "user32.lib", "ole32.lib", "oleaut32.lib", "crypt32.lib",
                    "uiautomationcore.lib"], check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return dest


if __name__ == "__main__":
    print(build())
    print(build(writer=True))
