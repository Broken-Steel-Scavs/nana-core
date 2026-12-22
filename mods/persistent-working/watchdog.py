# -*- coding: utf-8 -*-
r"""双卡监工 —— 工作脑深耕，监工脑独立目检，结论回灌下一轮。

从 persistent_engine_v2.py 移植的核心（主人 2026-12-20 定方向，2026-12-21 大更新）：
  * 工作脑主线程逐模块细化；监工脑独立线程独立会话。
  * ★ 治本（2026-12-22）：两脑各持独立 GatewayBrain 实例 + 独立 session_id
    （X-Nana-Session 透传网关），会话标识真正分开，不共用会话历史/计数；
    不同会话指纹 → 网关 Dispatcher 空闲调度自然分到两张卡，
    KV 缓存各自独立，监工的大 prefill 不冲掉工作脑上下文。
  * ★ 监工三轮规划（2026-12-21 大更新）：规范(spec) → 美术(art) → 验证合并，
    产出验收清单 watchdog_modules.json。验收轮对着清单逐项检查，只报失败项
    (FAILS)，通过的略过不写 —— 回灌更精简、省 token。
  * ★ 双证据 verify_mode（2026-12-21 大更新）：web 项目截图(screenshot) /
    非 web 项目构建输出(build) / auto 自判。代码/文件/目录证据无论哪类都采
    —— 绝不假装看图编画面（那是幻觉）。
  * ★ 全面通用、不分题材（2026-12-22 主人定）：去掉一切按小说/游戏分的 prompt
    特化。三轮规划固定「一致性/规范类 → 落盘真实性类 → 验证合并」；验收头号
    任务是抓假落盘，有画面看画面、没画面读文件/构建证据，只查可客观核对的硬指标，
    不评主观好坏。task_type 仅保留参数兼容。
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

    ★ 2026-12-22 主人定：验收维度全套通用、不分题材，从项目实际内容出发。
    第1轮拆【一致性/规范类】、第2轮补【落盘真实性类】、第3轮验证合并。
    题材细节（评画面还是查设定）都在总目标里，由模型按项目实际自行取舍。
    三轮同骨架，前缀稳定复用 KV 缓存。每轮只读、不改任何文件。
    """
    head = [
        "【持续模式 · 监工规划轮 第%d/3 轮】" % pass_no,
        "总目标：" + goal,
        "项目地址：" + project_path,
        "",
        "你是独立验收官，负责给干活的人定「验收清单」。你只拆标准、不干活、不改文件。",
    ]
    if pass_no == 1:
        body = [
            "第1轮：先读一遍这个项目的结构、现有内容和总目标，拆出【一致性/规范类】验收模块。",
            "拆哪些维度完全按项目实际和总目标定——只挑那些能被客观核对的硬指标"
            "（比如前后叫法/设定是否自洽、是否符合总目标里定的规矩、文件摆放是否有章法等）。",
            "每个模块写清楚「具体检查哪份文件、怎样算达标」，能逐项核对，别写空话。",
            "注意：你不评主观好坏，只列能查证的硬标准。",
        ]
    else:
        body = [
            "这是你上一轮拆出的验收模块：",
            json.dumps({"modules": prev_modules or []}, ensure_ascii=False),
            "",
            "第2轮：在第1轮基础上，补【落盘真实性类】验收模块——",
            "最关键是：干活卡声称做了某处改动，文件是否真的存在、内容是否真的落盘。"
            "（报了'已完成'但文件根本不存在，就是头号问题，必须能抓出来。）",
            "再补：进度日志记的和实际文件对不对得上、声称的成果有没有真做、"
            "有没有在同一处绕圈不推进。第1轮模块保留，落盘真实性类补进来。",
            "每条写清「检查什么、怎样算达标」。",
        ]
    tail = [
        "",
        "严格按下面 JSON 输出，不要多余的话（系统要读它当验收清单）：",
        '{"modules":[{"id":"s1","name":"模块名","category":"spec或check",'
        '"files":["相对项目根的路径或通配符"],"check":"具体检查什么、怎样算达标"}]}',
        "category：spec=一致性/规范类，check=落盘真实性类（要额外核对的实证项）。",
        "",
    ]
    return "\n".join(head + body + tail)


def build_watchdog_verify_prompt(goal, project_path, modules, task_type=""):
    """监工规划第3轮：验证合并验收清单，骨架与前两轮一致保 KV 缓存。"""
    rule = ("确认每条都能被逐项验收（有明确检查项和达标标准）、"
            "一致性类+落盘真实性类都覆盖到（尤其要能抓出'报了完成但文件不存在'）、"
            "没有重复或空泛条目。注意你不评主观好坏，只查可客观核对的硬指标。")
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
        '"category":"spec或check","files":["路径"],"check":"检查什么、怎样算达标"}]}',
        "",
    ])


def norm_watchdog_modules(data):
    """规范化监工验收清单；category 缺省按 spec（兼容 art/check）。"""
    if not isinstance(data, dict):
        return None
    mods = data.get("modules")
    if not isinstance(mods, list) or not mods:
        return None
    out = []
    for i, m in enumerate(mods):
        if not isinstance(m, dict):
            continue
        cat = str(m.get("category", "")).strip().lower()
        out.append({
            "id": str(m.get("id") or ("s%d" % (i + 1))),
            "name": str(m.get("name") or ("模块%d" % (i + 1))),
            "category": cat if cat in ("art", "check") else "spec",
            "files": [str(x) for x in (m.get("files") or [])][:20],
            "check": str(m.get("check") or m.get("plan") or "")[:400],
        })
    return out or None


# ---------------- 监工轮 prompt（清单模式 / 双证据）----------------
def build_watchdog_prompt(goal, project_path, module, work_history, target_url="",
                          verify_mode="screenshot", checklist=None, task_type=""):
    """监工轮：独立审视干活卡的成果，判决本轮改动是否真的落地。

    ★ 2026-12-22 主人定：验收机制全套通用、不分题材。手段从项目实际和总目标
    出发——有画面就看画面、没画面就读文件/构建证据；头号任务永远是抓假落盘。
    checklist 非空（第4轮起）：按清单逐项验收，只报失败项，回灌更精简省 token。
    task_type / verify_mode 仅保留参数兼容，不再决定题材。
    """
    recent = ["  第%s轮：%s" % (p["round"], p["progress"])
              for p in (work_history or [])[-3:]]
    base = [
        "【持续模式 · 监工轮】",
        "总目标：" + goal,
        "项目地址：" + project_path,
        "",
        "干活卡最近声称做了这些：",
        "\n".join(recent) if recent else "  （暂无）",
        "当前正在细化的模块：" + (module.get("name") if module else "整体"),
        "",
        "★ 你的职责边界（务必遵守）：",
        "  - 你有截图/读文件/查目录/跑构建的工具，按项目实际情况主动调用去核实——别只吃现成证据；",
        "    有可视化画面就看画面，纯文本/代码项目就读真实文件、看构建证据。",
        "  - ★头号任务：抓假落盘★。干活卡声称做了某处改动，就去确认文件真在、内容真写了——"
        "报了完成但文件不存在/内容没写，是最严重失败项。",
        "  - 只查可客观核对的硬指标（前后一致性、是否符合总目标要求、落盘真实性），"
        "不评主观好坏。",
        "  - ★绝不修改项目文件★：发现问题写进判决、让干活卡下一轮修，你不动手改。",
        "  - 验证要快：一次只做必要的几项检查，别通读全书、别跑长任务、别久占带宽拖慢干活卡。",
        "",
    ]
    if checklist:
        lines = [
            "你是独立验收官，手里有一份验收清单。对照本轮证据（干活卡声称 + 项目真实文件/画面）",
            "逐项检查下面每一条；★ 只报没达标的失败项，通过的略过不写，别刷屏。",
            "需要更硬的证据时可用工具主动查（read/grep/glob 读文件、截图看画面、pwsh 跑构建），"
            "但记住上面的职责边界。",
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

    # 无清单：通用验收（verify_mode 只提示默认证据类型，不决定题材）
    head = [
        "你是独立验收官，不负责干活，只负责核对本轮成果是否真的落地。",
        "按项目实际选证据：有画面就截图看画面，纯文本/代码就读文件、看构建输出。"
        "★先抓假落盘：干活卡声称的改动，文件真在、内容真写了吗？",
    ]
    questions = [
        "核对后回答三个问题：",
        "① 干活卡声称的改动，真的落地了吗（文件存在/内容写入/画面可见）？（落实 / 没落盘 / 部分）",
        "② 有没有硬伤：前后不一致、不符合总目标要求、假落盘、在同一处绕圈不推进、"
        "或总目标里明令禁止的问题？",
        "③ 下一轮最该盯哪个点修？（一句话，给干活卡的具体指令）",
    ]
    return "\n".join(base + head + [""] + questions + [
        "",
        "严格按下面格式输出（系统要读它回灌给干活卡）：",
        "VERDICT: visible 或 invisible 或 partial（visible=全部落实, invisible=假落盘/全崩, partial=部分）",
        "ISSUES: <看到的具体问题；没有问题写 none>",
        "NEXT: <给干活卡下一轮的具体指令，一句话>",
        "DETAIL: <你看到的客观描述，短>",
        "",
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
    """按项目实际采证据，返回 (evidence_text, image_b64, note)。

    - 代码/文件/目录证据：无论 web 还是非 web 都采（验收代码、文件样式、目录结构）。
    - verify_mode=build / auto 自判为非 web：叠加构建输出（纯文本，不假装看图）。
    - 否则走 Edge 截图（一次性 HTTP 服务，不碰浏览器 MCP）→ base64 喂图。
    - task_type 仅保留参数兼容，不再按题材跳过截图/构建。
    采集失败不抛异常，记进 note 交给监工自己判断。
    """
    try:
        import shot as _shot
    except ImportError:
        return "", None, "shot 模块不可用"
    notes = []
    evidence_text = ""
    mode = verify_mode
    if mode == "auto":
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
    if mode == "build":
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
        self.task_type = str(task_type or "")   # 仅保留参数兼容，2026-12-22 起 prompt 全通用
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
        """监工三轮规划（启动后、正式验收前）：一致性/规范 → 落盘真实性 → 验证 → 落盘清单。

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
        self.log("监工规划开始（3轮：一致性/规范→落盘真实性→验证）")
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
        check_n = sum(1 for m in modules if m["category"] in ("check", "art"))
        self.log("监工验收清单定稿：%d 项（一致性/规范%d / 落盘真实性%d）" %
                 (len(modules), spec_n, check_n))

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
        mode = self.verify_mode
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
        # 先落盘再更新内存：避免外部读到 latest 时结论文件还没写完的竞态
        if self.result_path:
            _atomic_write(self.result_path, wd)
        self._latest = wd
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
        # ★ 2026-12-22 主人定：监工 prompt 全通用、不分题材——不含题材专属词
        tp = build_watchdog_plan_prompt("写小说", "/novel", 1, task_type="text")
        tp2 = build_watchdog_plan_prompt("写小说", "/novel", 2, [], task_type="text")
        tv = build_watchdog_verify_prompt("写小说", "/novel", [], task_type="text")
        for t in (tp, tp2, tv):
            assert "美术效果" not in t and "伏笔" not in t and "OOC" not in t \
                and "STORY-BIBLE" not in t and "不评文笔" not in t, t
        assert "一致性/规范类" in tp and "落盘真实性类" in tp2, (tp, tp2)
        assert "报了完成但文件不存在" in tv, tv
        for task in ("text", "code"):
            ti = build_watchdog_prompt("写小说", "/novel", None, [], checklist=None,
                                       verify_mode="screenshot", task_type=task)
            assert "抓假落盘" in ti and "按项目实际" in ti and "VERDICT:" in ti, ti
            assert "文本一致性审计" not in ti and "不评文笔" not in ti, ti
            ti2 = build_watchdog_prompt("写小说", "/novel", None, [],
                                        checklist=[{"id": "s1", "name": "设定自洽",
                                                    "category": "spec", "check": "不违反硬规则"}],
                                        task_type=task)
            assert "FAILS:" in ti2 and "抓假落盘" in ti2, ti2
        print("WATCHDOG SELF-CHECK OK |", fb)
