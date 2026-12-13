"""Executable-scoped vocabularies. No document titles, paths or browsing history."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata


# Correct spellings are ASR hints. A list is small enough to leave room for personal terms.
DOMAINS = {
    "general": ("通用", (), ()),
    "code": ("软件开发",
             ("code", "code - insiders", "cursor", "devenv", "pycharm64", "rider64",
              "idea64", "webstorm64", "studio64", "eclipse", "zed", "windsurf", "trae",
              "codex", "sublime_text", "notepad++", "windowsterminal", "powershell", "pwsh",
              "cmd", "goland64", "clion64", "datagrip64", "vscodium", "antiGravity"),
             ("API", "SDK", "GitHub", "Python", "JavaScript", "TypeScript", "SQL", "Docker",
              "Git", "JSON", "VS Code", "Redis", "React", "前端", "后端", "编译", "接口", "部署")),
    "office": ("文档写作",
               ("winword", "wps", "wpscloudsvr", "wpspdf", "onenote", "typora", "obsidian",
                "notion", "powerpnt", "wpp", "outlook", "olk", "wordpad", "winwps"),
               ("会议纪要", "修订", "审核", "附件", "批注", "页眉", "页脚", "目录", "参考文献",
                "工作汇报", "项目进度", "PDF", "PPT", "Word", "PowerPoint")),
    "sheet": ("表格与财务",
              ("excel", "et", "powerbi", "pbidesktop", "tableau"),
              ("Excel", "VLOOKUP", "XLOOKUP", "SUMIF", "数据透视表", "单元格", "工作簿", "同比",
               "环比", "现金流", "毛利率", "资产负债表", "应收账款", "摊销", "增值税")),
    "design": ("设计与影像",
               ("photoshop", "illustrator", "figma", "sketch", "blender", "indesign",
                "afterfx", "adobe premiere pro", "resolve", "jianyingpro", "capcut"),
               ("Figma", "Photoshop", "UI", "UX", "RGB", "图层", "蒙版", "矢量", "组件",
                "关键帧", "透明度", "渲染", "剪辑", "调色", "分辨率", "转场")),
    "cad": ("工程制图",
            ("acad", "acadlt", "sldworks", "revit", "inventor", "ugraf", "catia",
             "cnext", "proe", "zwcad", "rhino", "sketchup", "freecad"),
            ("AutoCAD", "SolidWorks", "Revit", "BIM", "三维建模", "标注", "公差", "装配体",
             "倒角", "剖面图", "轴测图", "拉伸", "圆角", "矩形", "螺纹")),
    "study": ("科研与数据",
              ("matlab", "rstudio", "origin64", "zotero", "endnote", "texstudio", "spss",
               "scalc", "mathcad", "wolframmathematica"),
              ("MATLAB", "LaTeX", "Python", "NumPy", "PyTorch", "回归分析", "置信区间",
               "标准差", "方差", "样本量", "显著性", "拟合", "参数", "矩阵", "向量")),
    "work": ("团队协作",
             ("feishu", "lark", "dingtalk", "wxwork", "teams", "ms-teams", "slack",
              "zoom", "wemeetapp", "wecom"),
             ("会议纪要", "待办事项", "需求评审", "负责人", "交付", "验收", "里程碑",
              "排期", "任务进度", "日程", "周报", "OKR", "KPI", "SOP")),
}
_AUTO = {app.casefold() + ".exe": key for key, (_, apps, _) in DOMAINS.items() for app in apps}
# These can still receive dictation, but never start an external correction observation.
PRIVATE_APPS = frozenset(x + ".exe" for x in (
    "keepass", "keepassxc", "bitwarden", "1password", "lastpass", "dashlane", "enpass",
    "credentialuibroker", "logonui", "consent", "mstsc", "msrdc", "vmconnect",
    "windowsterminal", "powershell", "powershell_ise", "pwsh", "cmd", "conhost", "wsl",
    "wezterm-gui", "mintty", "putty", "securecrt", "mobaxterm", "openssh", "ssh",
))


def executable(value: str) -> str:
    name = unicodedata.normalize("NFKC", value.strip()).casefold()
    if not name:
        return ""
    if not name.endswith(".exe"):
        name += ".exe"
    if len(name) > 100 or not re.fullmatch(r'[\w(][\w \-+().#]{0,94}\.exe', name):
        raise ValueError("请填写程序名，例如 Code.exe，无需填写路径")
    return name


def preferences(name, domain, words, allow=True):
    app = executable(name)
    if not app or domain not in (*DOMAINS, "auto"):
        raise ValueError("请选择应用和词库")
    terms = []
    for term in re.split(r"[\n,，、;；]+", words):
        term = " ".join(term.split())
        if term and term.casefold() not in {s.casefold() for s in terms}:
            if len(term) > 32 or len(terms) >= 60 or any(ord(c) < 32 for c in term):
                raise ValueError("每个术语最多 32 个字符，每个应用最多 60 个术语")
            terms.append(term)
    return app, {"domain": domain, "words": terms, "observe": bool(allow)}


@dataclass(frozen=True)
class Profile:
    app: str = ""
    domain: str = "general"
    custom: tuple = ()
    observe: bool = False

    @property
    def label(self):
        return DOMAINS[self.domain][0]

    @property
    def terms(self):
        return (*self.custom, *DOMAINS[self.domain][2])


def resolve(name: str, overrides: dict, enabled=True) -> Profile:
    try:
        app = executable(name)
    except ValueError:
        return Profile()
    if not app:
        return Profile()
    option = overrides.get(app, {})
    allow = app not in PRIVATE_APPS and option.get("observe", True)
    domain = option.get("domain", "auto")
    if domain not in DOMAINS:
        domain = _AUTO.get(app, "general")
    return Profile(app, domain if enabled else "general",
                   tuple(option.get("words", ())) if enabled else (), allow)
