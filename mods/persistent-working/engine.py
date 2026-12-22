# -*- coding: utf-8 -*-
r"""持续工作引擎 —— 规划定稿后，逐模块循环深耕，一直跑到人喊停。

从 persistent_engine_v2.py 移植的核心（主人 2026-12-20 定方向）：
  * 一句话目标 → 规划拆分 → 逐模块调度。
  * 每轮只做一处：挑一个点做深做实，落盘真实可见的进展（不预设题材与具体文件名）。
  * 模型只报 READY（本模块这一处做完）/ MORE（还有料）；
    ★ READY 只切下一个模块，绝不结束全局 —— 停止权只在 stop.flag / 预算 / 轮次上限。
  * 单卡：工作脑串行深耕。
    双卡：工作脑主线程 + 监工脑独立会话（不同会话指纹 → 网关分到另一张卡），
          监工结论回灌工作脑下一轮 prompt（不阻塞工作脑）。

引擎通过 GatewayBrain 经网关推理（单/双卡调度全在骨架 Dispatcher），
不直连任何后端。纯 stdlib。
"""
import json
import os
import time

from gateway_brain import GatewayBrain, gateway_status

S_IDLE, S_RUNNING, S_YIELD, S_STOPPED, S_ERROR = (
    "idle", "running", "yielding", "stopped", "error")
TAG_READY, TAG_MORE = "READY", "MORE"

DEFAULT_MAX_ROUNDS = 320
DEFAULT_BUDGET_SEC = 28800


def _same_path(a, b):
    """跨平台路径等价判断：有一个为空则跳过校验（视为匹配）。"""
    if not a or not b:
        return True
    na = os.path.normcase(os.path.normpath(str(a)))
    nb = os.path.normcase(os.path.normpath(str(b)))
    return na == nb


def load_resume_state(state_path, modules_path, project_path=""):
    """续跑专用：读已有 modules.json + state.json，校验项目路径匹配后返回恢复数据。

    返回 dict（modules / rounds / history / module_history / current_module_id）或 None。
    安全条件（任一不满足就返回 None，退回全新规划）：
      - modules.json 存在且有非空模块清单
      - modules.json 的 project_path 与本次 project_path 一致（都非空时）
      - state.json 有 rounds>0（真跑过，不是空壳）
    纯只读，不写任何文件。跨平台（Windows / POSIX 通用）。
    """
    def _read(p):
        try:
            with open(p, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            return None

    mods = _read(modules_path)
    st = _read(state_path)
    if not mods or not mods.get("modules"):
        return None
    if not _same_path(mods.get("project_path"), project_path):
        return None
    modules = list(mods["modules"] or [])
    if not modules:
        return None
    rounds = int((st or {}).get("rounds", 0) or 0)
    if rounds <= 0:
        return None
    history = list((st or {}).get("progress") or [])
    cur_id = str(mods.get("current_module") or (st or {}).get("current_module")
                 or modules[0].get("id") or "")
    # 重建 module_history：从 history 按模块分组（history item 优先用显式 module 字段，
    # 否则归到当前模块）。工作脑真正锚点是总目标指定的进度日志，这里只做 prompt 上下文。
    mh = {str(m.get("id")): [] for m in modules}
    for h in history:
        mid = str(h.get("module") or h.get("module_id") or cur_id)
        if mid in mh:
            mh[mid].append(h)
    return {"modules": modules, "rounds": rounds, "history": history,
            "module_history": mh, "current_module_id": cur_id}


def parse_round(reply, round_no):
    """解析工作轮回复。只认轮级信号；模型写 DONE 也降级成 READY。"""
    text = (reply or "").strip()
    status = TAG_MORE
    progress, next_step = "", ""
    for line in text.splitlines():
        s = line.strip()
        su = s.upper()
        if su.startswith("PROGRESS:") or su.startswith("进度："):
            progress = s.split(":", 1)[-1].split("：", 1)[-1].strip()
        elif su.startswith("NEXT:") or su.startswith("下一步："):
            next_step = s.split(":", 1)[-1].split("：", 1)[-1].strip()
        elif su.startswith("STATUS:"):
            v = su.split(":", 1)[-1].strip()
            status = TAG_READY if any(k in v for k in ("READY", "DONE", "完成")) else TAG_MORE
    if "[[READY]]" in text.upper() or "【完成】" in text:
        status = TAG_READY
    if not progress:
        progress = text.replace("\n", " ")[:120]
    return {"round": round_no, "ts": time.time(), "status": status,
            "progress": progress, "next": next_step, "excerpt": text[-400:]}


def _no_progress(history, lookback=2):
    """连续两轮进度摘要雷同/包含 → 判原地打转，触发通用换路指令。"""
    if len(history) < lookback:
        return False
    recent = [str(h.get("progress") or "").strip() for h in history[-lookback:]]
    if not all(recent):
        return False
    a, b = recent[-1], recent[-2]
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 8 and short in long


def build_work_prompt(goal, project_path, module, module_history, round_no,
                      watchdog_fb="", stuck=False):
    """工作轮：只说当前模块本轮做一处，不让她判断整个任务。

    ★ 2026-12-22 主人定：纪律全套通用、不分题材——不写 tsc/build/渲染（游戏），
    也不写 STORY-BIBLE/OUTLINE/人名（小说）。题材细节都在总目标里，由模型自己领会。
    stuck=True 时注入 V1 那套"换一条完全不同的路"纠正指令（连续雷同/原地打转）。
    """
    parts = ["【持续模式 · 第 %d 轮 · 当前模块：%s】" % (round_no, module["name"]),
             "总目标：" + goal, "项目地址：" + project_path]
    if module.get("files"):
        parts.append("这个模块涉及的文件：" + ", ".join(module["files"]))
    if module.get("plan"):
        parts.append("这个模块的细化方向：" + module["plan"])
    if module_history:
        parts.append("")
        parts.append("这个模块你已经做过的（别重复，接着往下做）：")
        for p in module_history[-4:]:
            parts.append("  第%s轮：%s" % (p["round"], p["progress"]))
    parts.extend([
        "", "本轮就做一处：在这个模块里挑一个点做深、做实，做出一处真实可见的进展。"
        "别贪多，一次做透一处比铺十处半吊子强；也别在同一处原地绕圈。", "",
        "本轮纪律（务必照做）：",
        "- 少读多写：目标文件读一两处找到切入点就动手，别反复 grep/read 找完美位置——",
        "  找不到就挑一个明确的点直接改，改完看效果再定下一处。读超过一屏还没动手就是空转；",
        "- 改动要真的落到文件上，有真实的内容/调用点，不是只在进度日志里写'已完成'；",
        "- 落盘为真：进度日志只记真做了的——报了完成但文件不存在/内容没写，是头号禁忌；",
        "- 一致性：同一个东西前后叫法、设定、位置要自洽，别写一句造一个、前后矛盾；",
        "- 改完做一次这个项目该做的自检（按项目实际情况），确认没写坏；",
        "- 把这一处写进项目的进度日志（总目标里指定的那份文件），它是你跨轮续跑的记忆锚点。", "",
    ])
    if stuck:
        parts.extend([
            "⚠ 系统检测到你连续几轮没有实质进展（进度摘要雷同/原地打转）。",
            "★ 立刻换一条完全不同的路：换工具、换角度、换切入点，"
            "或按总目标里定的推进方向跳到下一个节点，先做出一个和最近几轮明显不同的"
            "可见进展，别再重复同样的话和动作。", "",
        ])
    if watchdog_fb:
        parts.append("★ " + watchdog_fb + "")
        parts.append("")
    parts.extend([
        "做完这一处，严格按三行开头输出（给系统看，正文用第一人称）：",
        "PROGRESS: <一句话说清这一轮实际做成了什么、改了哪个文件>",
        "STATUS: READY 或 MORE",
        "NEXT: <MORE 时说下一处准备做什么；READY 可留空>", "",
        "<给主人看的正文：短，第一人称>", "",
        "说明：READY 只表示'本模块这一处做完了'，系统会自动切到下一个模块，"
        "不用你判断整个目标完成没；MORE 表示这个模块还有值得做的。"
        "整个任务何时结束由主人和系统决定，不用你操心。", "",
    ])
    return "\n".join(parts)


class PersistentEngine:
    """逐模块深耕引擎。ask 走 GatewayBrain（经网关，单/双卡由 Dispatcher 决定）。

    ask_fn / watchdog 可注入自测。状态落 state_path（可选）。
    """

    def __init__(self, brain=None, log=None, state_path=None, ask_fn=None,
                 watchdog=None, watchdog_every=2, yield_wait=8, between=3,
                 max_consec_fail=3, respect_busy=True, inject_path=None):
        self.brain = brain or GatewayBrain(log=log)
        self.log = log or (lambda m: None)
        self.state_path = state_path
        self.inject_path = inject_path   # 一次性注入文件，下一轮 prompt 读到并消费
        self.ask_fn = ask_fn                # 自测注入 ask(prompt)->str
        self.watchdog = watchdog            # 监工对象（submit/start/stop），None=单卡
        self.watchdog_every = watchdog_every
        self.yield_wait = yield_wait
        self.between = between
        self.max_consec_fail = max_consec_fail
        self.respect_busy = respect_busy
        self._stop = False
        self.state = {"status": S_IDLE}

    def _save(self, **kw):
        self.state.update(kw)
        if self.state_path:
            try:
                d = os.path.dirname(self.state_path)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(self.state_path, "w", encoding="utf-8") as f:
                    json.dump(self.state, f, ensure_ascii=False, indent=1)
            except Exception:  # noqa: BLE001
                pass
        return self.state

    def _ask(self, prompt):
        if self.ask_fn is not None:
            return self.ask_fn(prompt)
        return self.brain.ask(
            "你是一个能调用工具的自主 agent，持续深耕项目模块直到完成。",
            prompt, max_tokens=1024, temperature=0.6, fallback="")

    def stop(self):
        self._stop = True

    def _guard(self, t0, budget_sec):
        """停/让位护栏。返回 'stop' 或 'go'。网关不可达不傻等（靠熔断）。"""
        if self._stop or time.time() - t0 >= budget_sec:
            return "stop"
        if self.respect_busy:
            while gateway_status(gateway=self.brain.gateway)["busy"]:
                if self._stop or time.time() - t0 >= budget_sec:
                    return "stop"
                self._save(status=S_YIELD, error="主人正在使用，让位中")
                time.sleep(self.yield_wait)
        self._save(error="")
        return "go"

    def run(self, goal, project_path, modules, max_rounds=DEFAULT_MAX_ROUNDS,
            budget_sec=DEFAULT_BUDGET_SEC, resume_data=None):
        """逐模块深耕主循环。modules 为 planner.plan() 定稿清单（续跑时为恢复清单）。
        返回最终 state。★ READY 只切下一模块，绝不全局结束。

        resume_data: load_resume_state() 的返回（或等价 dict）。传入时跳过清零、
        从已有 rounds/progress/模块继续，省去重新规划（省 token、防方案漂移）。
        """
        self._stop = False
        t0 = time.time()
        rd = resume_data or {}
        rounds = int(rd.get("rounds", 0) or 0)
        history = list(rd.get("history") or [])
        module_history = dict(rd.get("module_history") or {})
        consec_fail = 0
        # 续跑：从上次 current_module 接着干；找不到就退回第一个模块
        module_idx = 0
        cur_id = str(rd.get("current_module_id") or "")
        if cur_id:
            for i, m in enumerate(modules):
                if str(m.get("id")) == cur_id:
                    module_idx = i
                    break
        status = S_RUNNING
        self._save(status=S_RUNNING, goal=goal, project_path=project_path,
                   started_at=t0, rounds=rounds, max_rounds=max_rounds,
                   budget_sec=budget_sec, modules_count=len(modules),
                   current_module=modules[module_idx]["id"] if modules else "",
                   progress=history, error="", watchdog_enabled=bool(self.watchdog),
                   resumed=bool(rd))
        self.log("持续工作启动：%s | %s | 上限 %d 轮/%d 秒%s" % (
            goal, project_path or "(未指定)", max_rounds, budget_sec,
            " | 续跑(已有%d轮)" % rounds if rd else ""))
        if self.watchdog:
            try:
                self.watchdog.start()
            except Exception as ex:  # noqa: BLE001
                self.log("监工启动失败: %s" % ex)

        try:
            while status == S_RUNNING and rounds < max_rounds:
                if self._guard(t0, budget_sec) == "stop":
                    status = S_STOPPED; break
                if not modules:
                    status = S_ERROR; self._save(error="模块清单为空"); break
                if module_idx >= len(modules):
                    module_idx = 0
                module = modules[module_idx]
                round_no = rounds + 1
                mh = module_history.setdefault(module["id"], [])

                # 监工回灌：每 N 轮触发一次目检，结论注入本轮 prompt
                wd_fb = ""
                if self.watchdog:
                    wd = self.watchdog.latest() if hasattr(self.watchdog, "latest") else None
                    if wd:
                        wd_fb = self.watchdog.feedback_line(wd)
                    if round_no % self.watchdog_every == 0:
                        self.watchdog.submit({"round": round_no, "module": module,
                                              "history": mh})
                    self.log("第 %d 轮：模块[%s]%s" % (
                        round_no, module["name"], "（带监工反馈）" if wd_fb else ""))

                # 全局进度或本模块进度任一雷同 → 判原地打转，注入换路指令
                stuck = _no_progress(history) or _no_progress(mh)
                prompt = build_work_prompt(goal, project_path, module, mh, round_no,
                                           wd_fb, stuck=stuck)
                # 运行中实时注入：主人对话里说的话一次性进下一轮 prompt（收敛/换方向）
                if self.inject_path and os.path.exists(self.inject_path):
                    try:
                        with open(self.inject_path, "r", encoding="utf-8-sig") as f:
                            inj = json.load(f)
                        prompt += "\n\n★ 主人实时指令（%s）：%s\n本轮优先响应，做完再继续原计划。" % (
                            inj.get("kind", "inject"), inj.get("text", ""))
                        self.log("本轮注入主人指令: %s" % str(inj.get("text", ""))[:60])
                    except Exception as ex:  # noqa: BLE001
                        self.log("注入读取失败: %s" % ex)
                    finally:
                        try:
                            os.remove(self.inject_path)
                        except OSError:
                            pass
                self._save(status=S_RUNNING, rounds=round_no,
                           current_module=module["id"], elapsed_sec=int(time.time() - t0))
                reply, err = "", ""
                try:
                    reply = self._ask(prompt)
                except Exception as ex:  # noqa: BLE001
                    err = str(ex)
                if err or not (reply or "").strip():
                    consec_fail += 1
                    if consec_fail >= self.max_consec_fail:
                        status = S_ERROR
                        self._save(error="连续 %d 轮调用失败（%s）" % (consec_fail, err or "空回复"))
                        self.log("熔断：%s" % self.state["error"])
                        break
                else:
                    consec_fail = 0

                item = parse_round(reply, round_no)
                history.append(item); mh.append(item)
                module["rounds"] = int(module.get("rounds", 0)) + 1
                rounds = round_no
                # ★ READY 只切下一模块，绝不结束全局（DONE 已被 parse_round 降级）
                if item["status"] == TAG_READY:
                    self.log("第 %d 轮：本模块做完（READY），切下一个模块" % round_no)
                    module_idx = (module_idx + 1) % len(modules)
                else:
                    self.log("第 %d 轮：本模块还有料（MORE），继续" % round_no)
                self._save(status=S_RUNNING, rounds=rounds, progress=history,
                           modules=modules, current_module=modules[module_idx]["id"],
                           elapsed_sec=int(time.time() - t0))
                time.sleep(self.between)
            else:
                status = S_STOPPED
                self.log("达到轮次上限 %d" % max_rounds)
        except Exception as ex:  # noqa: BLE001
            status = S_ERROR; self._save(error=str(ex))
        finally:
            if self.watchdog:
                try:
                    self.watchdog.stop()
                except Exception:  # noqa: BLE001
                    pass
        final = self._save(status=status, rounds=rounds, progress=history,
                           finished_at=time.time(), elapsed_sec=int(time.time() - t0))
        self.log("结束 status=%s rounds=%d" % (status, rounds))
        return final

    def status(self):
        return {"state": self.state, "brain": self.brain.status()}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        # 假 ask：前两轮 MORE，第三轮 READY（切模块）
        n = {"i": 0}
        def ask(prompt):
            n["i"] += 1
            if n["i"] == 3:
                return "PROGRESS: 渲染光影做完\nSTATUS: READY\nNEXT: "
            return "PROGRESS: 第%d轮细化一处\nSTATUS: MORE\nNEXT: 继续" % n["i"]
        mods = [{"id": "m1", "name": "渲染", "files": ["a.js"], "plan": "光影", "rounds": 0},
                {"id": "m2", "name": "UI", "files": ["b.js"], "plan": "HUD", "rounds": 0}]
        eng = PersistentEngine(state_path=os.path.join(td, "s.json"), ask_fn=ask,
                               between=0, respect_busy=False)
        final = eng.run("优化游戏", "/proj", mods, max_rounds=5)
        assert final["status"] == "stopped" and final["rounds"] == 5, final
        # ★ 关键：READY 后切到 m2，且全局没停（跑满 5 轮）
        assert final["current_module"] in ("m1", "m2")
        assert any(x["status"] == "READY" for x in final["progress"]), "应有 READY"
        # DONE 降级为 READY
        p = parse_round("STATUS: DONE\nPROGRESS: 自判完成", 9)
        assert p["status"] == TAG_READY, "模型写 DONE 必须降级为 READY"
        # ★ 2026-12-22 主人定：工作轮纪律全通用、不分题材 + stuck 换路注入
        wp = build_work_prompt("写小说", "/novel", {"name": "卷一"}, [], 1)
        assert "OPTIMIZE-LOG" not in wp and "npx tsc" not in wp and "STORY-BIBLE" not in wp, wp
        assert "落盘为真" in wp and "少读多写" in wp and "一致性" in wp, wp
        assert "换一条完全不同的路" not in wp
        assert "换一条完全不同的路" in build_work_prompt(
            "写小说", "/novel", {"name": "卷一"}, [], 2, stuck=True)
        assert _no_progress([{"progress": "改了 a"}, {"progress": "改了 a"}]) is True

        # ---- 续跑：读回 state.json，从已有轮次/模块继续 ----
        sp = os.path.join(td, "s.json")
        mp = os.path.join(td, "modules.json")
        with open(mp, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "project_path": "/proj",
                       "modules": mods, "current_module": "m2"}, f)
        rd = load_resume_state(sp, mp, "/proj")
        assert rd is not None and rd["rounds"] == 5, rd
        assert rd["current_module_id"] == "m2", rd
        assert load_resume_state(sp, mp, "/other") is None, "路径不匹配不该续跑"
        # 用恢复数据跑：轮次从 5 起，不从 0 起
        n["i"] = 0
        eng2 = PersistentEngine(state_path=os.path.join(td, "s2.json"), ask_fn=ask,
                                between=0, respect_busy=False)
        f2 = eng2.run("优化游戏", "/proj", rd["modules"], max_rounds=7,
                      resume_data=rd)
        assert f2["rounds"] == 7 and f2["resumed"] is True, f2
        assert len(f2["progress"]) == 7, "续跑应保留历史5轮+新增2轮"
        assert f2["progress"][-1]["round"] == 7, "续跑最后一轮应是第7轮"
        print("ENGINE SELF-CHECK OK |", final["status"], final["rounds"],
              "rounds | resume OK")
