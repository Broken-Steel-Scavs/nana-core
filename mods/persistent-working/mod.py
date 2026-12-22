# -*- coding: utf-8 -*-
r"""持续工作 MOD 入口 —— 一句话目标，自动拆模块，逐模块循环深耕。

（这是主人定义的"持续工作"：persistent_engine_v2 规划驱动 + 逐模块深耕，
  不是自主意识流。之前做偏的版本已删除。）

流程：
  start_work(goal, project_path)
    → Planner：连拆 2 轮 + 第 3 轮校验 → modules.json
    → PersistentEngine：逐模块深耕，每轮做一处，报 READY/MORE
      ★ READY 只切下一模块，绝不全局结束；停止权在 stop()/预算/轮次上限
    → 双卡时自动挂 Watchdog（监工脑独立会话目检，结论回灌下一轮）

单卡 / 双卡：
  * 全部推理经网关一个地址（GatewayBrain），调度在骨架 Dispatcher。
  * 启动时读 /health 的 mode：single → 不挂监工；dual/multi → 挂监工。
  * 两脑各持独立 GatewayBrain 实例 + 独立 session_id（X-Nana-Session 透传网关）
    → 会话标识真正分开、不同会话指纹，网关空闲调度分到两张卡，KV 缓存独立。

模块间不互相 import：本 MOD 是独立服务，通过 gateway 与骨架交互。

挂载：
  from mod import PersistentThinkingMod
  pt = PersistentThinkingMod(gateway="http://127.0.0.1:8090")
  pt.start_work("把游戏渲染优化到 60fps", project_path="G:/proj")
  pt.status()
"""
import json
import os
import threading
import time
import uuid

from gateway_brain import GatewayBrain, gateway_status
from planner import Planner
from engine import PersistentEngine, load_resume_state, S_RUNNING, S_STOPPED
from watchdog import Watchdog
import trigger
import ctl as _ctl
import shot as _shot
import resolve as _resolve


class PersistentThinkingMod:
    def __init__(self, gateway=None, state_dir=None, log=None,
                 ask_fn=None, inspect_fn=None, watchdog_every=2,
                 max_rounds=320, budget_sec=28800, yield_wait=8, between=3,
                 respect_busy=True, force_watchdog=None,
                 verify_mode="auto", watchdog_replan=False, watchdog_timeout=420,
                 plan_fn=None, game_project="", output_root=None):
        self.log = log or (lambda m: None)
        self.state_dir = state_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), ".state")
        os.makedirs(self.state_dir, exist_ok=True)
        # 通用目标解析：没指定项目目录时的自动项目根目录（挂载方可覆盖）
        self.output_root = (output_root or os.environ.get("PERSISTENT_WORK_OUTPUT")
                            or os.path.join(os.getcwd(), "output"))
        self.gateway = gateway
        # ★ 治本（2026-12-22）：两脑会话标识真正分开——工作脑与监工脑各持独立
        # GatewayBrain 实例 + 独立 session_id（经 X-Nana-Session 透传网关），
        # 不共用会话历史/计数，网关调度与 on_session_start 都能识别两条独立会话。
        self._run_tag = uuid.uuid4().hex[:8]
        self.brain = GatewayBrain(gateway=gateway, log=self.log,
                                  session_id="persistent-work-" + self._run_tag)
        self.watchdog_brain = GatewayBrain(gateway=gateway, log=self.log,
                                           session_id="persistent-watchdog-" + self._run_tag)
        assert self.brain.session_id != self.watchdog_brain.session_id
        self.ask_fn = ask_fn                 # 自测注入（规划+工作共用的 ask）
        self.inspect_fn = inspect_fn         # 自测/挂载方注入的监工 inspect
        self.plan_fn = plan_fn               # 自测/挂载方注入的监工三轮规划 ask
        self.watchdog_every = watchdog_every
        self.max_rounds = max_rounds
        self.budget_sec = budget_sec
        self.force_watchdog = force_watchdog  # None=按网关 mode 自动；True/False 强制
        # 监工大更新（2026-12-21）：verify_mode 双证据 / replan 强制重规划 / 有限超时
        self.verify_mode = verify_mode or "auto"   # auto/screenshot/build
        self.watchdog_replan = bool(watchdog_replan)
        self.watchdog_timeout = int(watchdog_timeout) if watchdog_timeout else 420
        self.game_project = game_project or ""
        self._worker = None
        self._goal = ""
        self._goal_path = ""
        self._task_type = "code"
        self._project_auto = False
        self._modules = None

        self.planner = Planner(ask=self._plan_ask, log=self.log)
        self.engine = PersistentEngine(
            brain=self.brain, log=self.log, ask_fn=ask_fn,
            state_path=os.path.join(self.state_dir, "state.json"),
            watchdog_every=watchdog_every, yield_wait=yield_wait, between=between,
            respect_busy=respect_busy)

        # 对话内触发 + 审计确认（G 盘 v2 实战提炼）：一次性注入文件由 engine 下轮消费
        self.inject_path = os.path.join(self.state_dir, "inject.json")
        self.engine.inject_path = self.inject_path
        self._modules_path = os.path.join(self.state_dir, "modules.json")
        self._state_path = os.path.join(self.state_dir, "state.json")
        self._controller = _ctl.Controller(
            start_fn=lambda goal, **kw: self._ai_start(
                goal, kw.get("project_path", ""), resume=kw.get("resume", False)),
            start_audited_fn=lambda goal, **kw: self._ai_start_audited(
                goal, kw.get("project_path", ""), resume=kw.get("resume", False)),
            stop_fn=lambda reason="chat": self.stop(),
            status_fn=self._engine_state,
            is_dual_fn=self._decide_watchdog,
            inject_fn=self._inject,
            resume_info_fn=self.resume_info,
            log=self.log, max_rounds=self.max_rounds, budget_sec=self.budget_sec)

    def _plan_ask(self, prompt):
        if self.ask_fn is not None:
            return self.ask_fn(prompt)
        return self.brain.ask(
            "你是一个项目规划师，把总目标拆成可逐一细化的模块。",
            prompt, max_tokens=1024, temperature=0.6, fallback="")

    def _decide_watchdog(self):
        """单卡不挂监工（两脑挤一张卡抢带宽）；双卡/多卡挂。"""
        if self.force_watchdog is not None:
            return bool(self.force_watchdog)
        st = gateway_status(gateway=self.gateway)
        return st["mode"] in ("dual", "multi")

    def start_work(self, goal, project_path="", background=True, force_watchdog=None,
                   resume=False, max_rounds=None):
        """一句话目标 → 自动拆模块 → 逐模块深耕。返回线程（后台）或结果 dict。

        force_watchdog=True 即审计版（双卡监工）；None=按网关 mode 自动决定。
        resume=True 跳过规划、加载已有 modules.json + state 进度续跑；项目路径不匹配
        或模块清单缺失时安全退回全新规划。
        max_rounds: 本次轮次上限（None=用实例默认）。续跑已跑满旧上限时，传更大值才继续。
        """
        run_max = int(max_rounds) if max_rounds else self.max_rounds
        # 通用目标解析（2026-12-22）：展开 @引用、从 goal 提取项目路径（没有就确定性
        # 自动新建）、判定任务类型（仅状态展示兼容；规划与监工 prompt 全通用）。显式参数覆盖。
        r = _resolve.resolve_goal(goal, project_path=project_path or None,
                                  watchdog=force_watchdog, output_root=self.output_root)
        goal = r["goal"]
        project_path = r["project_path"]
        self._goal = goal
        self._goal_path = project_path
        self._task_type = r["task_type"]
        self._project_auto = r["project_auto"]
        if r["project_auto"]:
            self.log("[持续工作] 未指定项目目录，自动新建：%s" % project_path)

        # 续跑：启动前读一次历史（纯只读），无匹配则退回全新规划
        rd = None
        if resume:
            rd = load_resume_state(self._state_path, self._modules_path, project_path)
            if rd is None:
                self.log("[持续工作] 续跑请求但无匹配历史方案，安全退回全新规划")
                resume = False

        def worker():
            # 1) 规划 / 续跑
            if resume and rd:
                modules = rd["modules"]
                self._modules = modules
                self.log("[持续工作] 续跑：加载已有 %d 个模块 / %d 轮进度（跳过规划）" % (
                    len(modules), rd["rounds"]))
            else:
                # 兜底模块名交给 planner 安全生成（不截 @展开后的 goal，避免引用标记混入）
                modules = self.planner.plan(goal, project_path, task_type=self._task_type)
                self._modules = modules
                with open(self._modules_path, "w", encoding="utf-8") as f:
                    json.dump({"version": 2, "project_path": project_path,
                               "modules": modules, "current_module": modules[0]["id"]},
                              f, ensure_ascii=False, indent=1)
            # 2) 单卡/双卡：决定是否挂监工（通用机制、全题材同一套规划与验收维度）
            wd = None
            wd_on = (force_watchdog if force_watchdog is not None
                     else (self._decide_watchdog() and r["watchdog"]))
            if wd_on:
                wd = Watchdog(
                    goal, project_path, inspect=self.inspect_fn, plan_fn=self.plan_fn,
                    brain=self.watchdog_brain, log=self.log,
                    result_path=os.path.join(self.state_dir, "watchdog.json"),
                    modules_path=os.path.join(self.state_dir, "watchdog_modules.json"),
                    verify_mode=self.verify_mode, replan=self.watchdog_replan,
                    timeout=self.watchdog_timeout, task_type=self._task_type,
                    game_project=self.game_project or project_path)
                self.log("[持续工作] 双卡模式：已挂独立监工脑（一致性/规范→落盘真实性，三轮规划出验收清单，每 %d 轮按清单目检回灌）"
                         % self.watchdog_every)
            else:
                self.log("[持续工作] 不挂监工（单卡避免抢带宽，或显式关闭）")
            self.engine.watchdog = wd
            # 3) 逐模块深耕（续跑时带恢复数据，跳过轮次清零）
            self.engine.run(goal, project_path, modules,
                            max_rounds=run_max, budget_sec=self.budget_sec,
                            resume_data=rd if resume else None)

        if not background:
            worker()
            return self.engine.state
        self._worker = threading.Thread(target=worker, daemon=True, name="persistent-work")
        self._worker.start()
        return self._worker

    def resume_info(self, project_path=None):
        """只读检测是否有可续跑历史方案，返回给控制层问「是否续跑」。

        返回 None 或 {available,modules,rounds,current_module,goal,note,module_names}。
        判据与 engine.load_resume_state 一致；不写任何文件。
        """
        path = project_path if project_path is not None else getattr(self, "_goal_path", "")
        rd = load_resume_state(self._state_path, self._modules_path, path)
        if not rd:
            return None
        names = [str(m.get("name") or m.get("id") or "?") for m in rd["modules"]]
        return {
            "available": True,
            "modules": len(rd["modules"]),
            "rounds": rd["rounds"],
            "current_module": rd["current_module_id"],
            "goal": self._goal,
            "note": "%d 模块 / 已跑 %d 轮" % (len(rd["modules"]), rd["rounds"]),
            "module_names": names[:4],
        }

    def stop(self):
        self.engine.stop()

    def status(self):
        st = gateway_status(gateway=self.gateway)
        return {
            "gateway_mode": st["mode"],
            "gate": st["gate"],
            "goal": self._goal,
            "project_path": self._goal_path,
            "task_type": self._task_type,
            "project_auto": self._project_auto,
            "modules": self._modules,
            "engine": self.engine.status(),
            "watchdog": bool(self.engine.watchdog),
            "running": bool(self._worker and self._worker.is_alive()),
        }

    # ---- 对话内控制（G 盘 v2 实战）----
    def _engine_state(self):
        """给 Controller 的精简状态（只含它需要的字段）。"""
        st = self.engine.status() or {}
        return {
            "status": st.get("status", "idle"),
            "engine_alive": bool(self._worker and self._worker.is_alive()),
            "rounds": st.get("rounds", 0),
            "max_rounds": self.engine.state.get("max_rounds", self.max_rounds),
            "goal": self._goal,
            "progress": st.get("progress", []),
        }

    def _inject(self, text, kind="inject"):
        """主人对话里的话写入一次性注入文件，后台会话下一轮读到并消费。"""
        payload = {"kind": str(kind), "text": str(text or "").strip(),
                   "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        with open(self.inject_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        return {"ok": True, "kind": payload["kind"], "text": payload["text"]}

    def handle_chat(self, text, messages=None):
        """对话式控制入口。返回 (action, reply)；reply 非空就直接显示，不再走推理。"""
        return self._controller.handle(text, messages)

    def start_audited_work(self, goal, project_path="", background=True, resume=False,
                           max_rounds=None):
        """审计版：强制挂监工脑（双卡一张干活一张目检），其余同 start_work。"""
        return self.start_work(goal, project_path, background=background,
                               force_watchdog=True, resume=resume, max_rounds=max_rounds)

    # ---- AI control plane ----
    def _ai_start(self, goal, project_path="", resume=False, max_rounds=None):
        self.start_work(goal, project_path, resume=resume, max_rounds=max_rounds)
        return {"ok": True, "started": True, "goal": self._goal,
                "project_path": self._goal_path, "task_type": self._task_type,
                "project_auto": self._project_auto, "resume": bool(resume),
                "budget_sec": self.budget_sec}

    def _ai_start_audited(self, goal, project_path="", resume=False, max_rounds=None):
        self.start_audited_work(goal, project_path, resume=resume, max_rounds=max_rounds)
        return {"ok": True, "started": True, "audited": True,
                "goal": self._goal, "project_path": self._goal_path,
                "task_type": self._task_type, "project_auto": self._project_auto,
                "resume": bool(resume), "budget_sec": self.budget_sec}

    def _ai_stop(self):
        self.stop()
        return {"stopped": True}

    def _ai_chat(self, text, messages=None):
        action, reply = self.handle_chat(text, messages)
        return {"action": action, "reply": reply, "handled": bool(reply)}

    def _ai_inspect(self, dist_dir=None, url=None, goal="", project_path="",
                    module="", wait_sec=4, timeout=90, verify_mode="auto",
                    checklist=None, task_type=""):
        """监工目检：按项目类型采证据 → 干净会话判决。

        双证据（2026-12-21）：verify_mode=auto 按项目特征判 screenshot/build；
        代码/文件/目录证据无论哪类都采。checklist 非空时按验收清单逐项验收、
        只报失败项（FAILS）。dist_dir 省略时从 project_path/dist 推。
        ★ 2026-12-22 主人定：全通用、不分题材——task_type 仅保留参数兼容，
        不再按题材跳过截图/构建，证据类型只看项目实际有没有画面。
        """
        from watchdog import build_watchdog_prompt, parse_watchdog, _read_json
        _goal = goal or self._goal
        _proj = project_path or getattr(self, "_goal_path", "")
        if checklist is None:
            cl_path = os.path.join(self.state_dir, "watchdog_modules.json")
            cl_obj = _read_json(cl_path)
            checklist = cl_obj.get("modules") if cl_obj else None
        mode = _shot.detect_verify_mode(_proj, explicit=None if verify_mode == "auto"
                                        else verify_mode)
        b64, evidence_text, notes = None, "", []
        if dist_dir or url or mode == "screenshot":
            try:
                d = dist_dir or os.path.join(str(_proj).replace("\\", "/").rstrip("/"), "dist")
                if os.path.isdir(d):
                    b64 = _shot.shot_as_b64(d, url=url, wait_sec=wait_sec, timeout=timeout)
                elif url:
                    import tempfile
                    fd, tmp = tempfile.mkstemp(suffix=".png", prefix="persist-inspect-")
                    os.close(fd)
                    try:
                        _shot.shoot_url(url, tmp, wait_sec=wait_sec, timeout=timeout)
                        with open(tmp, "rb") as f:
                            import base64
                            b64 = base64.b64encode(f.read()).decode("ascii")
                    finally:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                notes.append("截图成功")
            except Exception as ex:  # noqa: BLE001
                notes.append("截图失败:%s" % ex)
        try:
            evidence_text, note = _shot.collect_code_evidence(_proj, checklist=checklist)
            notes.append(note)
            if mode == "build":
                bev, bnote = _shot.collect_build_evidence(_proj, timeout=min(timeout, 120))
                evidence_text += "\n\n" + bev
                notes.append(bnote)
        except Exception as ex:  # noqa: BLE001
            notes.append("证据采集失败:%s" % ex)
        prompt = build_watchdog_prompt(
            _goal, _proj, {"name": module} if module else None, [], url or "",
            verify_mode=mode, checklist=checklist, task_type=task_type)
        if evidence_text:
            prompt += "\n【本轮证据（代码/文件/目录/构建输出，请据此逐项验收）】\n" + evidence_text + "\n"
        reply = self.watchdog_brain.ask(
            "你是独立监工，只凭证据验收画面/文件/构建，头号抓假落盘，不要修改源码。严格输出判决四行。",
            prompt, max_tokens=256, temperature=0.3, fallback="", image_b64=b64)
        wd = parse_watchdog(reply, 0)
        wd["ok"] = True
        wd["reply"] = reply
        wd["verify_mode"] = mode
        wd["notes"] = notes
        return wd

    def ai_tools(self):
        return [
            {"name": "persistent_work.start",
             "description": "Start persistent work on a goal: the engine splits it into modules "
                            "and deepens each module round by round until stopped or budget "
                            "exhausted. Runs in background; poll with persistent_work.status. "
                            "@abs/file/path references in the goal are expanded to file contents; "
                            "project_path is extracted from the goal or auto-created under "
                            "output_root when omitted. Set resume=true to continue an existing "
                            "plan from saved progress. On dual-GPU a watchdog brain inspects "
                            "progress independently with task-specific criteria (visual/build "
                            "for code, consistency/landing checks for text writing).",
             "parameters": {"type": "object", "properties": {
                 "goal": {"type": "string", "description": "one-line goal, e.g. 'optimize render to 60fps'"},
                 "project_path": {"type": "string", "description": "project directory (optional)"},
                 "resume": {"type": "boolean", "description": "continue from saved progress instead "
                                                               "of re-planning (default false)"},
                 "max_rounds": {"type": "integer", "description": "round cap for this run "
                                                                  "(default instance setting)"}},
                 "required": ["goal"]},
             "handler": self._ai_start},
            {"name": "persistent_work.resume_info",
             "description": "Read-only check for a resumable prior plan (module count, rounds "
                            "done, last module, goal). Use before persistent_work.start(resume=true) "
                            "to ask the user whether to continue or start fresh. Writes nothing.",
             "parameters": {"type": "object", "properties": {
                 "project_path": {"type": "string", "description": "project directory to match "
                                                                   "(optional)"}},
                 "required": []},
             "handler": lambda project_path="": self.resume_info(project_path)},
            {"name": "persistent_work.stop",
             "description": "Stop the persistent-work engine. READY only switches modules; "
                            "this is the real stop authority.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self._ai_stop},
            {"name": "persistent_work.status",
             "description": "Inspect current goal, module list, round progress, engine status, "
                            "gateway mode (single/dual) and whether a watchdog is attached.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status},
            {"name": "persistent_work.chat",
             "description": "Chat-style control of persistent work: say 'start a goal' / 'stop' / "
                            "'progress' / an instruction while running. On dual-GPU it asks Y/N "
                            "first (Y=audited watchdog mode, N=plain). Returns the action taken "
                            "and a ready-to-show reply; no model call when it handles the message.",
             "parameters": {"type": "object", "properties": {
                 "text": {"type": "string", "description": "user message text"},
                 "messages": {"type": "array", "description": "optional full chat messages for "
                                                              "agent-wrapped prompts"}},
                 "required": ["text"]},
             "handler": self._ai_chat},
            {"name": "persistent_work.inspect",
             "description": "Watchdog inspection: gather evidence by project type (web screenshot "
                            "or non-web build output + code/file/dir evidence), feed it to a clean "
                            "reasoning session and return a four-line verdict. With a checklist it "
                            "verifies item by item and reports only failures (FAILS), with catching "
                            "fake landing as the top priority. verify_mode=auto picks screenshot/build "
                            "from the project; criteria are genre-independent (task_type is kept for "
                            "compatibility only). Screenshot needs a local headless browser and the "
                            "service starts/stops per call.",
             "parameters": {"type": "object", "properties": {
                 "dist_dir": {"type": "string", "description": "built dist directory with index.html "
                                                               "(optional; inferred from project_path/dist)"},
                 "url": {"type": "string", "description": "optional external page URL"},
                 "goal": {"type": "string", "description": "goal to verify"},
                 "project_path": {"type": "string", "description": "project directory"},
                 "module": {"type": "string", "description": "module name under inspection"},
                 "timeout": {"type": "integer", "description": "finite screenshot timeout seconds"},
                 "verify_mode": {"type": "string", "description": "auto/screenshot/build (default auto)"},
                 "checklist": {"type": "array", "description": "optional acceptance checklist from "
                                                               "watchdog_modules.json; when given, "
                                                               "verify item by item, report only failures"},
                 "task_type": {"type": "string", "description": "text/code (optional; kept for "
                                                                "compatibility, no genre-specific prompts)"}},
                 "required": []},
             "handler": self._ai_inspect},
        ]


def _selfcheck():
    import tempfile
    replies = [
        # 规划：拆解轮1
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影"}]}',
        # 拆解轮2
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
        # 验证轮
        '{"verdict":"ok","modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
    ]
    it = iter(replies)
    work_n = {"i": 0}
    def ask(prompt):
        if "规划轮" in prompt:
            return next(it)
        work_n["i"] += 1
        if work_n["i"] == 2:
            return "PROGRESS: 渲染做完\nSTATUS: READY\nNEXT: "
        return "PROGRESS: 第%d轮细化\nSTATUS: MORE\nNEXT: 继续" % work_n["i"]
    with tempfile.TemporaryDirectory() as td:
        pt = PersistentThinkingMod(gateway="http://127.0.0.1:1", state_dir=td,
                                   ask_fn=ask, force_watchdog=False,
                                   max_rounds=4, between=0, respect_busy=False)
        # 单卡：不挂监工
        assert pt._decide_watchdog() is False
        final = pt.start_work("优化游戏", "/proj", background=False)
        assert final["status"] in ("stopped", "running"), final
        assert final["modules_count"] == 2, final
        assert any(x["status"] == "READY" for x in final["progress"]), "应有 READY 切模块"
        # 双卡：强制挂监工（用假 inspect；独立 ask 避免耗尽规划 iterator）
        def ask2(prompt):
            if "规划轮" in prompt:
                return '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影"}]}'
            return "PROGRESS: 细化一处\nSTATUS: MORE\nNEXT: 继续"
        def plan2(prompt):
            if "第1" in prompt:
                return '{"modules":[{"id":"s1","name":"代码规范","category":"spec","check":"命名统一"}]}'
            if "第2" in prompt:
                return ('{"modules":[{"id":"s1","name":"代码规范","category":"spec","check":"命名统一"},'
                        '{"id":"a1","name":"画面","category":"art","check":"文字清晰"}]}')
            return ('{"verdict":"ok","modules":[{"id":"s1","name":"代码规范","category":"spec","check":"命名统一"},'
                    '{"id":"a1","name":"画面","category":"art","check":"文字清晰"}]}')
        pt2 = PersistentThinkingMod(
            gateway="http://127.0.0.1:1", state_dir=td, ask_fn=ask2,
            force_watchdog=True, watchdog_every=1, max_rounds=2, between=0,
            respect_busy=False, verify_mode="build", plan_fn=plan2,
            inspect_fn=lambda p: ("VERDICT: visible\nISSUES: none\nNEXT: 继续\nDETAIL: 画面正常"))
        assert pt2._decide_watchdog() is True
        assert pt2.verify_mode == "build"

        # ---- 通用目标解析（2026-12-22）：@引用 / 自动项目目录 / 监工全通用 ----
        with tempfile.TemporaryDirectory() as td3:
            brief = os.path.join(td3, "brief.md")
            with open(brief, "w", encoding="utf-8") as f:
                f.write("写小说，刀法：性格反噬。\n")
            def ask4(prompt):
                if "规划轮" in prompt:
                    return '{"modules":[{"id":"m1","name":"第一章","files":["a.md"],"plan":"开篇"}]}'
                return "PROGRESS: 写了一段\nSTATUS: MORE\nNEXT: 继续"
            pt4 = PersistentThinkingMod(
                gateway="http://127.0.0.1:1", state_dir=td3,
                ask_fn=ask4, output_root=td3, max_rounds=1, between=0,
                respect_busy=False)
            pt4.start_work("@%s 开始写小说" % brief.replace("\\", "/"),
                           background=False)
            assert "性格反噬" in pt4._goal, "@引用应展开成文件内容"
            assert pt4._task_type == "text" and pt4._project_auto is True
            assert os.path.isdir(pt4._goal_path), "自动项目目录应已创建"
            st4 = pt4.status()
            assert st4["task_type"] == "text" and st4["project_auto"] is True, st4
            assert st4["watchdog"] is False, "单卡不挂监工（与任务类型无关）"
            # 双卡下文本任务也挂监工，走同一套全通用验收（抓假落盘、不分题材）
            seen_text_wd = {"called": False}
            def text_inspect(prompt):
                assert "抓假落盘" in prompt and "按项目实际" in prompt, prompt
                assert "文本一致性审计" not in prompt, "不该有题材特化分支"
                seen_text_wd["called"] = True
                return "VERDICT: visible\nISSUES: none\nNEXT: 继续\nDETAIL: 已落盘"
            pt5 = PersistentThinkingMod(
                gateway="http://127.0.0.1:1", state_dir=td3,
                ask_fn=ask4, output_root=td3, force_watchdog=True,
                watchdog_every=1, max_rounds=1, between=0, respect_busy=False,
                verify_mode="screenshot", plan_fn=plan2, inspect_fn=text_inspect)
            pt5.start_work("@%s 开始写小说" % brief.replace("\\", "/"),
                           background=False)
            assert pt5.engine.watchdog and pt5.engine.watchdog.task_type == "text", \
                "文本任务双卡下应挂监工（状态字段保留 task_type）"
            assert seen_text_wd["called"], "监工应执行全通用验收（抓假落盘）"
            # ★ 治本回归：两脑独立实例 + 独立会话标识，绝不共用会话
            assert pt5.brain is not pt5.watchdog_brain, "两脑须各自独立 brain 实例"
            assert pt5.brain.session_id != pt5.watchdog_brain.session_id, \
                "两脑会话标识必须真正分开"
            assert pt5.engine.watchdog.brain is pt5.watchdog_brain, \
                "监工应使用独立会话 brain，不共用工作脑"

        # ---- 续跑：全新跑落盘后，resume_info 应检出，再续跑轮次接续 ----
        with tempfile.TemporaryDirectory() as td2:
            def ask3(prompt):
                if "规划轮" in prompt:
                    return ('{"modules":[{"id":"m1","name":"渲染","files":["a.js"],'
                            '"plan":"光影"}]}')
                work_n2["i"] += 1
                return "PROGRESS: 第%d轮细化\nSTATUS: MORE\nNEXT: 继续" % work_n2["i"]
            work_n2 = {"i": 0}
            pt3 = PersistentThinkingMod(gateway="http://127.0.0.1:1", state_dir=td2,
                                        ask_fn=ask3, force_watchdog=False,
                                        max_rounds=3, between=0, respect_busy=False)
            f1 = pt3.start_work("优化游戏", "/proj", background=False)
            assert f1["rounds"] == 3, f1
            info = pt3.resume_info("/proj")
            assert info and info["available"] and info["rounds"] == 3, info
            assert pt3.resume_info("/other") is None, "路径不匹配不该续跑"
            # 续跑：从3轮接起，提高上限跑到5轮
            f2 = pt3.start_work("优化游戏", "/proj", background=False, resume=True,
                                max_rounds=5)
            assert f2["rounds"] == 5 and f2["resumed"] is True, f2
            assert len(f2["progress"]) == 5, "续跑应保留历史3轮+新增2轮"
            print("PERSISTENT-THINKING MOD SELF-CHECK OK |",
                  final["status"], final["rounds"], "rounds, dual-watchdog, resume OK")
            return
        print("PERSISTENT-THINKING MOD SELF-CHECK OK |",
              final["status"], final["rounds"], "rounds, dual-watchdog OK")


if __name__ == "__main__":
    _selfcheck()
