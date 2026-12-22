# -*- coding: utf-8 -*-
"""通用目标解析：把所有"写死"收敛成一次解析，调用方直接用结果。

根治三个非通用性病灶（2026-12-22 实战提炼）：
  ① 项目路径写死具体项目 → 从 goal 文本自动提取（支持 Windows 盘符与 POSIX 绝对路径）；
     提取不到就在 output_root 下按确定性命名新建项目目录（同一目标每次同一目录，续跑不失效）。
  ② @文件引用没解析 → 展开 @路径 为文件内容拼进 goal；不存在/读取失败明确标注，不静默吞掉。
  ③ 监工不该按任务类型开关 → 监工是通用机制、全题材同一套验收维度
     （一致性/规范 + 落盘真实性，头号抓假落盘），默认一律开，显式 watchdog=False 可关。

纯 stdlib、零私有路径、跨平台。显式传入 project_path / watchdog 时覆盖自动判断。
task_type 仅保留状态展示兼容（2026-12-22 主人定：规划与监工 prompt 全通用、不分题材）。
"""
import hashlib
import os
import re

# 文本创作 vs 代码/通用任务的判据（中英双语，面向开源用户）
_TEXT_TASK_WORDS = (
    "小说", "写小说", "剧本", "写作", "文案", "创作", "长篇", "故事", "剧情", "散文", "诗歌",
    "novel", "story", "writing", "script", "essay", "poem", "fiction", "screenplay",
)
_CODE_TASK_WORDS = (
    "代码", "游戏", "优化", "重构", "bug", "前端", "后端", "build", "编译", "渲染",
    "code", "game", "optimize", "refactor", "frontend", "backend", "compile", "render",
)

# 绝对路径：Windows 盘符 或 POSIX 根路径
_ABS = r"(?:[A-Za-z]:[\\/]|/)[^\s，,。;；]+"
_AT_REF = re.compile(r"@(" + _ABS + r")")
_LABELED_PATH = re.compile(
    r"(?:项目|目录|路径|project)[^\n]{0,6}?[:：]?\s*(" + _ABS + r")", re.I)
_ANY_PATH = re.compile(r"(" + _ABS + r")")
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\s，,。;；、]')

MAX_REF_BYTES = 65536  # 单个 @引用最多拼进 64KB，防止把整本书塞进 prompt


def _expand_at_refs(goal, max_bytes=MAX_REF_BYTES):
    """展开 goal 里形如 @C:\\path\\file.md 或 @/abs/file.md 的文件引用。

    多个 @ 引用都展开；文件不存在/读取失败保留原文并标注，不静默吞掉。
    """
    s = str(goal or "")

    def repl(m):
        p = m.group(1)
        try:
            if not os.path.isfile(p):
                return "[引用文件不存在：%s]" % p
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(max_bytes + 1)
            truncated = len(content) > max_bytes
            if truncated:
                content = content[:max_bytes]
            note = "\n[引用文件已截断至 %d 字符：%s]\n" % (max_bytes, p) if truncated else ""
            return "\n\n===== 引用文件：%s =====\n%s%s\n===== 引用结束 =====\n" % (
                p, content.strip(), note)
        except Exception as ex:  # noqa: BLE001
            return "[引用文件读取失败：%s %s]" % (p, str(ex)[:80])

    return _AT_REF.sub(repl, s)


def extract_project_path(goal):
    """从 goal 文本提取项目目录（绝对路径）。提取不到返回空串。

    先找明确标注的项目/目录/路径（目标目录可能尚未创建，不存在也算——新建项目）；
    兜底取第一个已存在的目录，避免误抓文件名。
    """
    s = str(goal or "")
    m = _LABELED_PATH.search(s)
    if m:
        return m.group(1).rstrip("\\/")
    for m in _ANY_PATH.finditer(s):
        p = m.group(1)
        if os.path.isdir(p):
            return p.rstrip("\\/")
    return ""


def default_project_dir(goal, task_type="code", output_root=None, create_dir=True):
    """goal 没指定项目目录时，在 output_root 下按确定性命名新建项目目录。

    项目名 = goal 关键词（去掉 @引用、去标点、截短）+ 目标短 hash：
    - 确定性：同一 goal 每次解析得到同一目录，续跑判断才不会失效；
    - 隔离性：不同目标落到不同目录，互不污染。
    """
    root = output_root or os.path.join(os.getcwd(), "output")
    raw = str(goal or "")
    core = _AT_REF.sub("", raw).strip()
    fallback = "novel" if task_type == "text" else "project"
    name = _UNSAFE_NAME.sub("", core)[:12] or fallback
    h = hashlib.md5(raw.encode("utf-8")).hexdigest()[:6]
    d = os.path.join(root, "%s-%s" % (name, h))
    if create_dir:
        os.makedirs(d, exist_ok=True)
    return d


def detect_task_type(goal):
    """判断任务类型（仅状态展示/项目目录命名兼容，不影响规划与监工 prompt）。返回 'text' 或 'code'。"""
    s = str(goal or "").lower()
    text_hits = sum(1 for w in _TEXT_TASK_WORDS if w in s)
    code_hits = sum(1 for w in _CODE_TASK_WORDS if w in s)
    if text_hits and text_hits >= code_hits:
        return "text"
    return "code"


def resolve_goal(goal, project_path=None, watchdog=None, output_root=None,
                 create_dir=True):
    """通用目标解析：展开 @引用、提取项目路径、判定任务类型与监工开关。

    返回 dict：{goal, project_path, watchdog, task_type, project_auto}。
    project_path / watchdog 显式传入时覆盖自动判断。
    路径只认 goal 原文里的明确指定；@引用文件里写的"建议目录"不算用户指定，避免跑偏。
    create_dir=False 时只算确定性目录、不落盘（控制层预检用，避免副作用）。

    ★ 监工是通用机制、全题材同一套验收维度（不是按类型开关）：抓假落盘为
      头号任务，验收维度不随 task_type 切换；默认一律开。
    """
    raw = str(goal or "").strip()
    expanded = _expand_at_refs(raw)
    pp = (project_path or "").strip() or extract_project_path(raw)
    auto = False
    if not pp:
        pp = default_project_dir(raw, detect_task_type(raw),
                                 output_root=output_root, create_dir=create_dir)
        auto = True
    task = detect_task_type(expanded)
    wd = True if watchdog is None else bool(watchdog)
    return {
        "goal": expanded,
        "project_path": pp,
        "watchdog": wd,
        "task_type": task,
        "project_auto": auto,
    }


def _selftest():
    import shutil
    import tempfile

    td = tempfile.mkdtemp(prefix="resolve_goal_")
    try:
        ref = os.path.join(td, "brief.md")
        with open(ref, "w", encoding="utf-8") as f:
            f.write("# brief\n目标项目目录：/tmp/proj-novel\n这是写小说的任务。\n刀法：性格反噬。\n")
        rr = resolve_goal("@%s 开始写小说" % ref, output_root=td)
        assert "性格反噬" in rr["goal"], "@引用应展开成文件内容"
        assert rr["task_type"] == "text" and rr["watchdog"] is True, \
            "文本任务也应开监工（全通用验收维度，不关）"
        # ★ 引用文件里的"建议目录"不算用户指定 → 自动在 output 下建项目目录
        assert rr["project_auto"] is True, "没指定目录应自动建项目"
        assert rr["project_path"].replace("\\", "/").startswith(td.replace("\\", "/")), \
            "自动项目应在 output_root 下：%s" % rr["project_path"]
        assert os.path.isdir(rr["project_path"]), "自动项目目录应已创建"
        # 确定性：同一 goal 两次解析必须得到同一目录（续跑判断依赖）
        rr2 = resolve_goal("@%s 开始写小说" % ref, output_root=td)
        assert rr2["project_path"] == rr["project_path"], "自动项目目录必须确定性"
        # 英文文本任务
        assert detect_task_type("write a novel about autumn") == "text"
        # 代码任务从 goal 原文提取路径，并开监工
        rc = resolve_goal("项目 %s，优化游戏渲染" % os.path.join(td, "proj-game"), output_root=td)
        assert rc["task_type"] == "code" and rc["watchdog"] is True, "代码任务应开监工"
        assert rc["project_path"].replace("\\", "/").endswith("proj-game"), rc["project_path"]
        assert rc["project_auto"] is False, "显式指定路径不该标自动"
        # 显式 watchdog 覆盖默认
        ro = resolve_goal("写小说", watchdog=False, output_root=td)
        assert ro["watchdog"] is False, "显式 watchdog=False 应能关闭监工"
        ro2 = resolve_goal("写小说", watchdog=True, output_root=td)
        assert ro2["watchdog"] is True, "显式 watchdog=True 应开启监工"
        # 不存在的 @引用明确标注
        rn = resolve_goal("@%s 写小说" % os.path.join(td, "nope.md"), output_root=td)
        assert "[引用文件不存在" in rn["goal"], "缺失引用不该静默吞掉"
        # 邮箱/昵称不被误当 @引用
        re_ = resolve_goal("联系 me@example.com 写小说", output_root=td)
        assert "===== 引用文件" not in re_["goal"], "邮箱不该被当 @引用"
    finally:
        shutil.rmtree(td, ignore_errors=True)
    print("resolve: selftest OK (含 @引用 / 路径提取 / 确定性目录 / 任务类型)")


if __name__ == "__main__":
    _selftest()
