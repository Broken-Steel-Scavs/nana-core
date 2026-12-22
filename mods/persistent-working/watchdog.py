# -*- coding: utf-8 -*-
r"""双卡监工 —— 工作脑深耕，监工脑独立目检，结论回灌下一轮。

从 persistent_engine_v2.py 移植的核心（主人 2026-12-20 定方向，2026-12-21 大更新）：
  * 工作脑主线程逐模块细化；监工脑独立线程独立会话。
  * 两脑不同会话指纹 → 网关 Dispatcher 空闲调度自然分到两张卡，
    KV 缓存各自独立，监工的大 prefill 不冲掉工作脑上下文。
  * ★ 监工三轮规划（2026-12-21 大更新）：规范(spec) → 美术(art) → 验证合并，
    产出验收清单 watchdog_modules.json。验收轮对着清单逐项检查，只报失败项
    (FAILS)，通过的略过不写 —— 回灌更精简、省 token。
  * ★ 双证据 verify_mode（2026-12-21 大更新）：web 项目截图(screenshot) /
    非 web 项目构建输出(build) / auto 自判。代码/文件/目录证据无论哪类都采
    —— 绝不假装看图编画面（那是幻觉）。
  * ★ 通用机制 + 按任务特化（2026-12-22 大更新）：监工不按任务类型开关，
    而是按 task_type 切换验收维度——代码/游戏看画面与构建，文本/小说读文件
    核对一致性（设定/OOC/时间线/伏笔/大纲/去AI味）并抓「假落盘」，不截图不评文笔。
  * 监工只凭证据验收，结论写文件，工作脑下一轮读它回灌 prompt —— 线程安全，重启不丢。
  * 单轮有限超时（默认 420s），空回复标 verdict=timeout 落盘，绝不静默卡死。

★ 单卡时不应启用监工（两脑挤一张卡反而抢带宽）——由 mod.py 按网关 mode 决定。

纯 stdlib，零角色数据。inspect(...) / plan_fn(...) 由挂载方注入
（通用框架不绑具体浏览器工具 / ACP 会话）。
"""
import json
import os
import queue
import threading
import time

from gateway_brain import GatewayBrain
from planner import extract_json

TAG_MAP = {"visible": "看得见", "invisible": "看不见", "partial": "部分可见",
           "timeout": "超时"}


# ---------------- 三轮规划：产出验收清单（2026-12-21 大更新）----------------
def build_watchdog_plan_prompt(goal, project_path, pass_no, prev_modules=None,
                               task_type=""):
    """监工规划轮：连着拆三轮，产出「验收清单」watchdog_modules.json。

    与工作脑的规划不同——监工拆的是「验收标准」不是「要做的事」。
    ★ 通用机制 + 按任务特化：
      - 代码/游戏：第1轮规范类、第2轮美术效果类、第3轮验证合并；
      - 文本/小说：第1轮一致性类（设定/OOC/时间线/伏笔/大纲/去AI味）、
        第2轮落盘真实性类（抓「报了写了但文件不存在」）、第3轮验证合并。
    三轮同骨架，前缀稳定复用 KV 缓存。每轮只读、不改任何文件。
    """
    is_text = str(task_type).lower() == "text"
    head = [
        "【持续模式 · 监工规划轮 第%d/3 轮】" % pass_no,
        "总目标：" + goal,
        "项目地址：" + project_path,
        "",
        "你是独立验收官，负责给干活的人定「验收清单」。你只拆标准、不干活、不改文件。",
    ]
    if is_text:
        if pass_no == 1:
            body = [
                "第1轮：这是长篇文本创作项目。先读项目里的设定圣经/大纲/伏笔表/正文目录"
                "（如 STORY-BIBLE.md / OUTLINE.md / FORESHADOW.md / chapters/），"
                "拆出【一致性类】验收模块。",
                "覆盖这些维度：设定自洽（世界硬规则有没有被违反）、人物 OOC（言行和"
                "小传冲不冲突）、时间线（季节/年龄/事件先后）、伏笔（埋了没收/收了没标）、"
                "大纲漂移（正文走向和 OUTLINE 对不上）、去 AI 味（排比/比喻泛滥/情绪宣告/"
                "升华结尾/万能填充词/人人一个腔调）。",
                "每个模块写清楚「具体检查哪份文件、怎样算达标」，能逐项核对，别写空话。",
                "注意：你不评文笔好坏，只查这些可客观核对的硬指标。",
            ]
        else:
            body = [
                "这是你上一轮拆出的验收模块：",
                json.dumps({"modules": prev_modules or []}, ensure_ascii=False),
                "",
                "第2轮：在第1轮一致性模块基础上，补【落盘真实性类】验收模块——",
                "最关键是：干活卡声称写了某章/改了某个设定，文件是否真的存在、内容是否真的落盘。"
                "（报了'ch016 落盘'但文件根本不存在，就是头号问题，必须能抓出来。）",
                "再补：PROGRESS.md 记的进度和正文目录实际文件对不对得上、"
                "伏笔表登记的伏笔正文里有没有真埋、剧情有没有在同一场景绕圈不推进。",
                "一致性类模块保留，落盘真实性类补进来。每条写清「检查什么、怎样算达标」。",
            ]
        tail = [
            "",
            "严格按下面 JSON 输出，不要多余的话（系统要读它当验收清单）：",
            '{"modules":[{"id":"s1","name":"模块名","category":"spec或art",'
            '"files":["相对项目根的路径或通配符"],"check":"具体检查什么、怎样算达标"}]}',
            "category：spec=一致性/规范类，art=落盘真实性类（文本里 art 不是美术，是'要额外核对的实证项'）。",
            "",
        ]
    else:
        if pass_no == 1:
            body = [
                "第1轮：先读一遍项目结构和现有代码，拆出【规范类】验收模块。",
                "覆盖这些维度（按项目实际取舍）：代码规范（命名/注释/类型/重复）、项目规范"
                "（构建配置/依赖/脚本）、目录规范（文件摆放/模块划分）、可维护性"
                "（单文件体积/耦合/魔法数）、运行时健康（报错/404/资源加载）。",
                "每个模块写清楚「具体检查什么、怎样算达标」，要能被逐项验收，别写空话。",
            ]
        else:
            body = [
                "这是你上一轮拆出的验收模块：",
                json.dumps({"modules": prev_modules or []}, ensure_ascii=False),
                "",
                "第2轮：在第1轮规范模块基础上，按这个项目背景补【美术效果类】验收模块——",
                "画面质量、UI 一致性、3D 资源与建模、动画、光影、文字可读性等，"
                "具体看这项目是什么类型（游戏/网页/库/工具）。规范类模块保留，美术类补进来。",
                "每条同样写清楚「检查什么、怎样算达标」，可逐项验收。",
            ]
        tail = [
            "",
            "严格按下面 JSON 输出，不要多余的话（系统要读它当验收清单）：",
            '{"modules":[{"id":"s1","name":"模块名","category":"spec或art",'
            '"files":["相对项目根的路径或通配符"],"check":"具体检查什么、怎样算达标"}]}',
            "category：spec=规范类，art=美术效果类。",
            "",
        ]
    return "\n".join(head + body + tail)


def build_watchdog_verify_prompt(goal, project_path, modules, task_type=""):
    """监工规划第3轮：验证合并验收清单，骨架与前两轮一致保 KV 缓存。"""
    is_text = str(task_type).lower() == "text"
    rule = ("确认每条都能被逐项核对（有明确文件和达标标准）、一致性类+落盘真实性类"
            "都覆盖到（尤其要能抓出'报了落盘但文件不存在'）、没有重复或空泛条目。"
            "注意你不评文笔，只查可客观核对的硬指标。") if is_text else \
           ("确认每条都能被逐项验收（有明确检查项和达标标准）、"
            "规范+美术两类都覆盖到、没有重复或空泛条目。")
    return "\n".join([
        "【持续模式 · 监工规划轮 第3轮】",
        "总目标：" + goal,
        "项目地址：" + project_path,
        "",
        "这是你连着两轮拆出的验收清单：",
        json.dumps({"modules": modules}, ensure_ascii=False),
        "",
        "现在做验证：" + rule + "不对的改掉、不够的补上、重叠的合并。",
        "这就是定稿验收清单，之后每轮照它逐项验收干活的人。",
        "",
        "严格按下面 JSON 输出（含最终清单），不要多余的话：",
        '{"verdict":"ok或revise","modules":[{"id":"s1","name":"模块名",'
        '"category":"spec或art","files":["路径"],"check":"检查什么、怎样算达标"}]}',
        "",
    ])


def norm_watchdog_modules(data):
    """规范化监工验收清单；category 缺省按 spec。"""
    if not isinstance(data, dict):
        return None
    mods = data.get("modules")
    if not isinstance(mods, list) or not mods:
        return None
    out = []
    for i, m in enumerate(mods):
        if not isinstance(m, dict):
            continue
        out.append({
            "id": str(m.get("id") or ("s%d" % (i + 1))),
            "name": str(m.get("name") or ("模块%d" % (i + 1))),
            "category": "art" if str(m.get("category", "")).lower() == "art" else "spec",
            "files": [str(x) for x in (m.get("files") or [])][:20],
            "check": str(m.get("check") or m.get("plan") or "")[:400],
        })
    return out or None


# ---------------- 监工轮 prompt（清单模式 / 双证据）----------------
def build_watchdog_prompt(goal, project_path, module, work_history, target_url="",
                          verify_mode="screenshot", checklist=None, task_type=""):
    """监工轮：独立审视干活卡的成果，判决本轮改动是否真的落地。

    ★ 通用机制 + 按任务特化（2026-12-22）：
      - 代码/游戏：看截图 + 代码/构建证据；
      - 文本/小说：读文件核对（抓假落盘/OOC/伏笔/绕圈/AI味），不截图、不评文笔。
    checklist 非空：按验收清单逐项验收，只报失败项（FAILS），回灌更精简省 token。
    checklist 为空：按 task_type / verify_mode 走对应判决分支。
    """
    is_text = str(task_type).lower() == "text"
    recent = ["  第%s轮：%s" % (p["round"], p["progress"])
              for p in (work_history or [])[-3:]]
    if is_text:
        base = [
            "【持续模式 · 监工轮 · 文本一致性审计】",
            "总目标：" + goal, "项目地址：" + project_path, "",
            "干活卡最近声称做了这些：",
            "\n".join(recent) if recent else "  （暂无）",
            "当前正在细化的模块：" + (module.get("name") if module else "整体"),
            "",
            "★ 你的职责（文本监工，跟代码/游戏监工不同）：",
            "  - 你不用截图、不看画面。你的工具是 read/grep/glob——去读项目里的真实文件核对。",
            "  - ★头号任务：抓假落盘★。干活卡说'写了某章/改了某份设定'——"
            "你就去 glob 那个文件在不在、read 内容是不是真写了。报了没写=最严重失败项。",
            "  - 查这些硬指标：人物言行和设定圣经小传冲不冲突；时间线/季节/年龄对不对；"
            "伏笔表登记该收的伏笔收了没；正文和 OUTLINE 走向对不对；"
            "有没有在同一场景绕圈不推进（连续几章剧情原地踏步）。",
            "  - 去 AI 味可查：命中排比三连/比喻泛滥/情绪宣告/升华结尾/万能填充词/人人一个腔调"
            "就按'AI味'报具体句子——这不是评文笔，是可查的硬指标。除此之外一律不评文字好坏。",
            "  - ★绝不修改项目文件★：发现问题写进判决、让干活卡下一轮修，你不动手改。",
            "  - 验证要快：只读必要的几份文件（PROGRESS + 本轮声称的那几章），别通读全书、别久占带宽。",
            "",
        ]
    else:
        base = [
            "【持续模式 · 监工轮】", "总目标：" + goal, "项目地址：" + project_path, "",
            "干活卡最近声称做了这些：",
            "\n".join(recent) if recent else "  （暂无）",
            "当前正在细化的模块：" + (module.get("name") if module else "整体"),
            "",
            # 主人 2026-12-21 定：监工有工具、主动验收，但只反馈不改源码、别久占带宽
            "★ 你的职责边界（务必遵守）：",
            "  - 你有截图/读文件/查目录/跑构建的工具，需要时可主动调用去核实——别只吃现成证据。",
            "  - 但★绝不修改干活卡的项目源码★：发现问题写进判决、让干活卡下一轮修，你不动手改。",
            "  - 验证要快：一次只做必要的几项检查，别跑长任务、别反复试，避免长时间占用带宽拖慢干活卡。",
            "",
        ]
    if checklist:
        if is_text:
            lines = [
                "你是文本一致性验收官，手里有一份验收清单。对照本轮证据（干活卡声称 + 项目真实文件）",
                "逐项检查下面每一条；★ 只报没达标的失败项，通过的略过不写，别刷屏。",
                "用 read/grep/glob 读真实文件核对——尤其'声称写了但文件不存在'必须抓出来。",
                "不看画面、不评文笔，记住上面的职责边界。",
                "",
                "【验收清单】",
            ]
        else:
            lines = [
                "你是独立验收官，手里有一份验收清单。对照本轮证据（画面截图 + 代码/文件/目录/构建输出）",
                "逐项检查下面每一条；★ 只报没达标的失败项，通过的略过不写，别刷屏。",
                "需要更硬的证据时可用工具主动查（截图看画面、read/grep 看代码、pwsh 跑构建），但记住上面三条边界。",
                "",
                "【验收清单】",
            ]
        for m in checklist:
            files = ", ".join(m.get("files") or [])[:90]
            lines.append("  - [%s] %s：%s%s" % (
                m.get("category", "spec"), m.get("name"), m.get("check", ""),
                "（看：%s）" % files if files else ""))
        lines.extend([
            "",
            "本轮证据里如果某条找不到对应改动、或明显不达标，就算失败项报出来；",
            "证据不足以下结论的，标 unknown 别硬判。",
            "",
            "严格按下面格式输出（系统读它回灌给干活卡）：",
            "VERDICT: visible 或 invisible 或 partial（全过=visible，有失败=partial，全崩=invisible）",
            "FAILS: <只列失败项，格式 `模块名: 具体问题`；多项用 ` | ` 分隔；全过写 none>",
            "NEXT: <给干活卡下一轮的具体指令，一句话，针对最关键失败项>",
            "DETAIL: <你对着证据看到的客观描述，短>",
            "",
        ])
        return "\n".join(base + lines)

    # 文本任务无清单时也走文本专用验收，绝不落到截图/build 分支
    if is_text:
        head = [
            "你是文本一致性验收官。不看画面、不评文笔——用 read/grep/glob 读项目真实文件核对。",
            "★先抓假落盘：干活卡声称写了哪章/改了哪份设定，就去确认文件真在、内容真写了。",
        ]
        questions = [
            "读文件核对后回答三个问题：",
            "① 干活卡声称的章节/设定改动，文件真的存在、内容真的写了吗？（落实 / 假落盘 / 部分）",
            "② 有没有硬伤：人物 OOC、时间线矛盾、伏笔该收没收、剧情在同一场景绕圈、AI 味命中必杀清单？",
            "③ 下一轮最该盯哪个点修？（一句话，给干活卡的具体指令）",
        ]
        verdict_line = "VERDICT: visible 或 invisible 或 partial（visible=全部落实, invisible=假落盘/全崩, partial=部分）"
        detail_line = "DETAIL: <你读文件看到的客观描述，短>"
        return "\n".join(base + head + [""] + questions + [
            "",
            "严格按下面格式输出（系统读它回灌给干活卡）：",
            verdict_line,
            "ISSUES: <看到的具体问题；没有问题写 none>",
            "NEXT: <给干活卡下一轮的具体指令，一句话>",
            detail_line, "",
        ])

    # 兼容旧行为（无清单）
    if verify_mode == "build":
        head = [
            "你是独立监工，不负责干活，只负责看证据验收。构建/测试输出已附在本条消息里（文本）。",
            "这个项目没有可视化画面，别假装看图；需要核实可用工具（read/grep 看代码、pwsh 跑构建），",
            "但只查不改、验证要快，发现问题写判决让干活卡修。",
        ]
        questions = [
            "认真看构建/测试证据后回答三个问题：",
            "① 干活卡声称的改动，构建/测试真的通过了吗？（通过 / 失败 / 部分）",
            "② 有没有明显问题：编译错误、测试失败、改动文件与声称不符、没有实际改动？",
            "③ 下一轮最该盯哪个点修？（一句话，给干活卡的具体指令）",
        ]
        verdict_line = "VERDICT: visible 或 invisible 或 partial（visible=构建通过, invisible=失败, partial=部分通过）"
        detail_line = "DETAIL: <你对着证据看到的客观描述，短>"
    else:
        head = [
            "你是独立监工，不负责干活，只负责验收画面。",
            "本条消息附了一张系统截好的画面；需要看别的画面/角度可用截图工具主动截（screenshot_url/window/file），",
            "但只截图不改源码、验证要快，发现问题写判决让干活卡修。",
        ]
        questions = [
            "认真看画面后回答三个问题：",
            "① 干活卡声称的改动，画面上真的看得见吗？（看得见 / 看不见 / 部分可见）",
            "② 有没有明显问题：空白、错位、遮挡、报错、资源没加载、UI 挤压？",
            "③ 下一轮最该盯哪个点修？（一句话，给干活卡的具体指令）",
        ]
        verdict_line = "VERDICT: visible 或 invisible 或 partial"
        detail_line = "DETAIL: <你对着画面看到的客观描述，短>"
    return "\n".join(base + head + [""] + questions + [
        "", "严格按下面格式输出（系统要读它回灌给干活卡）：",
        verdict_line,
        "ISSUES: <看到的具体问题；没有问题写 none>",
        "NEXT: <给干活卡下一轮的具体指令，一句话>",
        detail_line, "",
    ])


def parse_watchdog(reply, round_no):
    """解析监工结论。取四个标签行；容错模型不严格按格式。FAILS 单列失败项数组。"""
    text = (reply or "").strip()
    out = {"round": round_no, "ts": time.time(), "verdict": "unknown",
           "issues": "", "next": "", "detail": "", "fails": [], "excerpt": text[-400:]}
    for line in text.splitlines():
        s = line.strip(); su = s.upper()
        if su.startswith("VERDICT:"):
            v = su.split(":", 1)[-1].strip().lower()
            out["verdict"] = ("invisible" if "invisible" in v else
                              "partial" if "partial" in v else
                              "visible" if "visible" in v else "unknown")
        elif su.startswith("ISSUES:"):
            out["issues"] = s.split(":", 1)[-1].strip()
        elif su.startswith("FAILS:"):
            # 清单模式：只报失败项，统一进 issues（回灌用），并单列 fails 数组
            raw = s.split(":", 1)[-1].strip()
            out["issues"] = raw
            if raw and raw.lower() != "none":
                out["fails"] = [x.strip() for x in raw.split("|") if x.strip()][:12]
        elif su.startswith("NEXT:"):
            out["next"] = s.split(":", 1)[-1].strip()
        elif su.startswith("DETAIL:"):
            out["detail"] = s.split(":", 1)[-1].strip()
    if not out["detail"]:
        out["detail"] = text.replace("\n", " ")[:160]
    return out


def watchdog_feedback_line(wd):
    """把监工结论压成一行，注入工作脑下一轮 prompt。"""
    if not wd:
        return ""
    label = TAG_MAP.get(wd.get("verdict", ""), wd.get("verdict", "unknown"))
    bits = ["监工上轮目检：%s" % label]
    if wd.get("issues") and wd["issues"].lower() != "none":
        bits.append("问题：" + wd["issues"])
    if wd.get("next"):
        bits.append("本轮优先指令：" + wd["next"])
    return "；".join(bits)


# ---------------- 证据采集（web 截图 / 非 web 构建，通用）----------------
def collect_evidence(project_path, checklist=None, verify_mode="auto",
                     game_project="", target_url="", timeout=420,
                     viewport="1280x720", wait_sec=4, task_type=""):
    """按项目类型采证据，返回 (evidence_text, image_b64, note)。

    - task_type='text'：只采文件/目录证据，不截图、不跑构建（文本验收靠读文件）。
    - 代码/文件/目录证据：无论 web 还是非 web 都采（验收代码、文件样式、目录结构）。
    - verify_mode=build / auto 自判为非 web：叠加构建输出（纯文本，不假装看图）。
    - 否则走 Edge 截图（一次性 HTTP 服务，不碰浏览器 MCP）→ base64 喂图。
    采集失败不抛异常，记进 note 交给监工自己判断。
    """
    try:
        import shot as _shot
    except ImportError:
        return "", None, "shot 模块不可用"
    notes = []
    evidence_text = ""
    mode = verify_mode
    if str(task_type).lower() == "text":
        mode = "text"
    elif mode == "auto":
        try:
            mode = _shot.detect_verify_mode(game_project or project_path)
        except Exception:  # noqa: BLE001
            mode = "screenshot"
    try:
        ev, note = _shot.collect_code_evidence(
            project_path, checklist=checklist, max_chars=5000)
        evidence_text = ev
        notes.append(note)
    except Exception as ex:  # noqa: BLE001
        notes.append("代码证据失败:%s" % str(ex)[:80])
    image_b64 = None
    if mode == "text":
        notes.append("文本任务跳过截图/构建，仅文件证据")
    elif mode == "build":
        try:
            ev, note = _shot.collect_build_evidence(project_path, timeout=min(timeout, 120))
            evidence_text += "\n\n" + ev
            notes.append(note)
        except Exception as ex:  # noqa: BLE001
            notes.append("构建证据失败:%s" % str(ex)[:80])
    else:
        try:
            dist = os.path.join(
                str(game_project or project_path).replace("\\", "/").rstrip("/"), "dist")
            image_b64 = _shot.shot_as_b64(
                dist, url=None if os.path.isdir(dist) else (target_url or None),
                wait_sec=wait_sec, viewport=viewport, timeout=timeout)
            notes.append("Edge截图成功（%d字符base64）" % len(image_b64))
        except Exception as ex:  # noqa: BLE001
            notes.append("截图失败:%s" % str(ex)[:80])
    return evidence_text, image_b64, "；".join(notes)


class Watchdog:
    """监工线程：独立会话 + 证据采集，接收目检任务，判决后写回 result_path。

    与工作脑并行——两条会话不同 user 文本序列 → 不同会话指纹 → 网关空闲调度
    分到两张卡；各自 KV 缓存独立，监工的大 prefill 不冲掉工作脑的上下文。

    注入点（都不绑具体后端/浏览器）：
      plan_fn(prompt) -> str        三轮规划问答；None 时用 brain.ask
      inspect(prompt, evidence_text, image_b64, verify_mode) -> str
                                    监工判决；None 时用 brain.ask(image_b64=...)
      brain                         GatewayBrain（纯 stdlib，经网关推理）
    """
    def __init__(self, goal, project_path, target_url="", inspect=None,
                 brain=None, log=None, result_path=None, modules_path=None,
                 plan_fn=None, verify_mode="auto", replan=False, timeout=420,
                 game_project="", auto_evidence=True, task_type=""):
        self.goal = goal
        self.project_path = project_path
        self.target_url = target_url
        self.inspect = inspect
        self.brain = brain or GatewayBrain(log=log)
        self.log = log or (lambda m: None)
        self.result_path = result_path
        self.modules_path = modules_path
        self.plan_fn = plan_fn
        self.verify_mode = verify_mode or "auto"
        self.task_type = str(task_type or "")   # text=一致性/假落盘审计；code/空=画面/构建验收
        self.replan = bool(replan)
        self.timeout = int(timeout) if timeout and int(timeout) > 0 else 420
        self.game_project = game_project or project_path
        self.auto_evidence = bool(auto_evidence)
        self._q = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        self._latest = None
        self.checklist = None
        self.planned = False
        self.busy = False

    def submit(self, ctx):
        self._q.put(ctx)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="watchdog")
        self._thread.start()

    def _ask_plan(self, prompt):
        if self.plan_fn is not None:
            return self.plan_fn(prompt)
        return self.brain.ask(
            "你是独立验收官，只拆验收标准、不干活、不改文件。",
            prompt, max_tokens=1024, temperature=0.4, fallback="")

    def _planning(self):
        """监工三轮规划（启动后、正式验收前）：规范 → 美术 → 验证合并 → 落盘清单。

        有清单且未 replan 时复用（续跑场景）；项目路径不匹配时也重规划。
        """
        if not self.replan and self.modules_path:
            old = _read_json(self.modules_path)
            if old and old.get("modules") and self._plan_matches(old):
                self.checklist = norm_watchdog_modules({"modules": old["modules"]})
                self.planned = True
                self.log("监工验收清单已存在（%d项），跳过规划，直接验收" %
                         len(self.checklist or []))
                return
        self.log("监工规划开始（3轮：%s）" % (
            "一致性→落盘真实性→验证" if self.task_type == "text"
            else "规范→美术→验证"))
        modules = None
        for p in (1, 2):
            pp = build_watchdog_plan_prompt(self.goal, self.project_path, p, modules,
                                            task_type=self.task_type)
            got = norm_watchdog_modules(extract_json(self._ask_plan(pp)))
            if got:
                modules = got
                self.log("  监工规划第%d轮：拆出 %d 项" % (p, len(got)))
        if not modules:
            modules = [{"id": "s1", "name": "基础可运行", "category": "spec",
                        "files": [], "check": "项目能构建、无运行时报错"}]
            self.log("  监工规划无结果，用兜底清单继续")
        vp = build_watchdog_verify_prompt(self.goal, self.project_path, modules,
                                          task_type=self.task_type)
        vdata = extract_json(self._ask_plan(vp))
        if isinstance(vdata, dict):
            vmods = norm_watchdog_modules(vdata)
            if vmods:
                modules = vmods
                self.log("  监工规划第3轮：验证后定稿 %d 项" % len(modules))
        self.checklist = modules
        self.planned = True
        if self.modules_path:
            _atomic_write(self.modules_path, {
                "version": 1, "project_path": self.project_path,
                "modules": modules, "verified": True, "created_at": time.time(),
            })
        spec_n = sum(1 for m in modules if m["category"] == "spec")
        art_n = sum(1 for m in modules if m["category"] == "art")
        label_a, label_b = (("一致性/规范", "落盘真实性") if self.task_type == "text"
                            else ("规范", "美术"))
        self.log("监工验收清单定稿：%d 项（%s%d / %s%d）" %
                 (len(modules), label_a, spec_n, label_b, art_n))

    def _plan_matches(self, old):
        """已有清单是否匹配当前项目（项目路径一致才算可续用）。"""
        op = str(old.get("project_path") or "").replace("/", "\\").rstrip("\\").lower()
        np = str(self.project_path or "").replace("/", "\\").rstrip("\\").lower()
        return not (op and np and op != np)

    def _loop(self):
        # 启动先规划三轮（约10分钟），产出验收清单；期间工作脑照常干活
        try:
            self._planning()
        except Exception as ex:  # noqa: BLE001
            self.log("监工规划异常：%s" % str(ex)[:200])
            self.planned = True   # 不卡死，降级为无清单验收
        while not self._stop.is_set():
            try:
                ctx = self._q.get(timeout=1)
            except queue.Empty:
                continue
            if ctx is None:
                break
            self.busy = True
            try:
                self._inspect(ctx)
            except Exception as ex:  # noqa: BLE001
                self.log("监工异常已隔离: %s" % ex)
            finally:
                self.busy = False

    def _inspect(self, ctx):
        round_no = ctx["round"]
        mode = "text" if self.task_type == "text" else self.verify_mode
        if mode == "auto":
            try:
                import shot as _shot
                mode = _shot.detect_verify_mode(self.game_project or self.project_path)
            except Exception:  # noqa: BLE001
                mode = "screenshot"
        self.log("监工开始目检（触发于第 %d 轮，证据=%s）" % (round_no, mode))
        evidence_text, image_b64, evidence_note = "", None, ""
        if self.auto_evidence:
            evidence_text, image_b64, evidence_note = collect_evidence(
                self.project_path, checklist=self.checklist, verify_mode=mode,
                game_project=self.game_project, target_url=self.target_url,
                timeout=self.timeout, task_type=self.task_type)
            self.log("监工眼睛：%s" % evidence_note)
        prompt = build_watchdog_prompt(
            self.goal, self.project_path, ctx.get("module"), ctx.get("history"),
            self.target_url, verify_mode=mode, checklist=self.checklist,
            task_type=self.task_type)
        if evidence_text:
            prompt += "\n【本轮证据（代码/文件/目录/构建输出，请据此逐项验收）】\n" + evidence_text + "\n"
        reply = ""
        try:
            if self.inspect is not None:
                # 兼容旧式单参数 inspect(prompt)；新式收 (prompt, text, b64, mode)
                try:
                    import inspect as _inspect_mod
                    nargs = len(_inspect_mod.signature(self.inspect).parameters)
                except Exception:  # noqa: BLE001
                    nargs = 4
                if nargs <= 1:
                    reply = self.inspect(prompt)
                else:
                    reply = self.inspect(prompt, evidence_text, image_b64, mode)
            elif image_b64:
                reply = self.brain.ask("你是独立监工，只凭证据验收。", prompt,
                                       max_tokens=256, temperature=0.3, fallback="",
                                       image_b64=image_b64, image_mime="image/png")
            else:
                reply = self.brain.ask("你是独立监工，只凭证据验收。", prompt,
                                       max_tokens=256, temperature=0.3, fallback="")
        except Exception as ex:  # noqa: BLE001
            self.log("监工判决调用失败：%s" % str(ex)[:200])
        wd = parse_watchdog(reply, round_no)
        wd["trigger_round"] = round_no
        wd["verify_mode"] = mode
        wd["shot"] = evidence_note
        wd["checklist_count"] = len(self.checklist) if self.checklist else 0
        if not (reply or "").strip():
            wd["verdict"] = "timeout"
            wd["issues"] = evidence_note or "监工脑无回复"
        self._latest = wd
        if self.result_path:
            _atomic_write(self.result_path, wd)
        self.log("监工结论：%s | 问题：%s | 下一轮：%s" % (
            wd["verdict"], wd["issues"][:60], wd["next"][:60]))

    def latest(self):
        return self._latest

    @staticmethod
    def feedback_line(wd):
        """把监工结论压成一行，注入工作脑下一轮 prompt。"""
        return watchdog_feedback_line(wd)

    def stop(self):
        self._stop.set()
        try:
            self._q.put(None)
        except Exception:  # noqa: BLE001
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=30)


# ---------------- 文件工具（原子写，容错）----------------
def _read_json(p):
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def _atomic_write(p, obj):
    try:
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        # 假 inspect：返回四行结论（新签名收 4 参数）
        def fake_inspect(prompt, evidence_text, image_b64, mode):
            return ("VERDICT: partial\nFAILS: HUD 被遮挡 | 飞鸟过小\n"
                    "NEXT: 把血条挪到左上角\nDETAIL: 中央有半透明遮罩")
        mods = [{"id": "s1", "name": "代码规范", "category": "spec",
                 "files": ["src/**/*.ts"], "check": "命名统一"},
                {"id": "a1", "name": "画面可读性", "category": "art",
                 "files": ["src/style.css"], "check": "文字清晰"}]
        def fake_plan(prompt):
            if "第1" in prompt:
                return json.dumps({"modules": [mods[0]]}, ensure_ascii=False)
            if "第2" in prompt:
                return json.dumps({"modules": mods}, ensure_ascii=False)
            return json.dumps({"verdict": "ok", "modules": mods}, ensure_ascii=False)
        wd = Watchdog("优化游戏", "/proj", target_url="http://x",
                      inspect=fake_inspect, plan_fn=fake_plan,
                      auto_evidence=False,
                      result_path=os.path.join(td, "wd.json"),
                      modules_path=os.path.join(td, "wd_modules.json"))
        wd.start()
        wd.submit({"round": 2, "module": {"name": "UI"}, "history": []})
        end = time.time() + 5
        while wd.latest() is None and time.time() < end:
            time.sleep(0.05)
        assert wd.latest() and wd.latest()["verdict"] == "partial"
        assert len(wd.latest()["fails"]) == 2, wd.latest()
        assert os.path.exists(os.path.join(td, "wd.json")), "结论应落盘"
        cl = _read_json(os.path.join(td, "wd_modules.json"))
        assert cl and len(cl["modules"]) == 2, cl
        assert {m["category"] for m in cl["modules"]} == {"spec", "art"}
        fb = wd.feedback_line(wd.latest())
        assert "部分可见" in fb and "血条挪到左上角" in fb, fb
        wd.stop()
        # 结论解析容错
        p = parse_watchdog("随便写没有格式", 1)
        assert p["detail"]
        # timeout 落盘
        wd2 = Watchdog("g", "/p", inspect=lambda *a: "", auto_evidence=False,
                       plan_fn=fake_plan)
        wd2._inspect({"round": 1, "module": None, "history": []})
        assert wd2.latest()["verdict"] == "timeout"
        # 文本任务特化：规划按一致性→落盘真实性，验收读文件不截图、不评文笔
        tp = build_watchdog_plan_prompt("写小说", "/novel", 1, task_type="text")
        assert "一致性类" in tp and "假落盘" not in tp and "美术效果" not in tp, tp
        tp2 = build_watchdog_plan_prompt("写小说", "/novel", 2, [], task_type="text")
        assert "落盘真实性类" in tp2, tp2
        tv = build_watchdog_verify_prompt("写小说", "/novel", [], task_type="text")
        assert "报了落盘但文件不存在" in tv, tv
        ti = build_watchdog_prompt("写小说", "/novel", None, [], checklist=None,
                                   verify_mode="screenshot", task_type="text")
        assert "文本一致性审计" in ti and "抓假落盘" in ti and "不评文笔" in ti, ti
        ti2 = build_watchdog_prompt("写小说", "/novel", None, [],
                                    checklist=[{"id": "s1", "name": "设定自洽",
                                                "category": "spec", "check": "不违反硬规则"}],
                                    task_type="text")
        assert "文本一致性验收官" in ti2 and "FAILS:" in ti2, ti2
        print("WATCHDOG SELF-CHECK OK |", fb)
