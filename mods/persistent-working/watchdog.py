# -*- coding: utf-8 -*-
r"""双卡监工 —— 工作脑深耕，监工脑独立目检，结论回灌下一轮。

从 persistent_engine_v2.py 移植的核心：
  * 工作脑主线程逐模块细化；监工脑独立线程独立会话。
  * 两脑不同会话指纹 → 网关 Dispatcher 空闲调度自然分到两张卡，
    KV 缓存各自独立，监工的大 prefill 不冲掉工作脑上下文。
  * 监工只凭"眼睛"验收（可注入 inspect 回调接 browser 截图），结论写文件，
    工作脑下一轮读它回灌 prompt —— 线程安全，重启不丢。

★ 单卡时不应启用监工（两脑挤一张卡反而抢带宽）——由 mod.py 按网关 mode 决定。

纯 stdlib，零角色数据。inspect 回调由挂载方注入（通用框架不绑具体浏览器工具）。
"""
import json
import os
import queue
import threading
import time

from gateway_brain import GatewayBrain

TAG_MAP = {"visible": "看得见", "invisible": "看不见", "partial": "部分可见"}


def build_watchdog_prompt(goal, project_path, module, work_history, target_url=""):
    """监工轮 prompt：独立审视当前作品，只凭画面说话。"""
    recent = ["  第%s轮：%s" % (p["round"], p["progress"])
              for p in (work_history or [])[-3:]]
    parts = ["【持续模式 · 监工轮】", "总目标：" + goal, "项目地址：" + project_path, "",
             "你是独立监工，不负责干活，只负责用眼睛验收。干活卡最近声称做了这些：",
             "\n".join(recent) if recent else "  （暂无）",
             "当前正在细化的模块：" + (module.get("name") if module else "整体"), ""]
    if target_url:
        parts.append("★ 验收目标：" + target_url)
    parts.extend([
        "★ 你的验收方式（截图已作为图片附在本条消息里，直接看图，不要调用任何工具）：",
        "1) 认真看附图的画面；2) 必要时看页面结构辅助确认。", "",
        "然后回答三个问题：",
        "① 干活卡声称的改动，画面上真的看得见吗？（看得见/看不见/部分可见）",
        "② 有没有明显问题：空白、错位、遮挡、报错、资源没加载？",
        "③ 下一轮最该盯哪个点修？（一句话，给干活卡的具体指令）", "",
        "严格按下面格式输出（系统要读它回灌给干活卡）：",
        "VERDICT: visible 或 invisible 或 partial",
        "ISSUES: <看到的具体问题；没问题写 none>",
        "NEXT: <给干活卡下一轮的具体指令，一句话>",
        "DETAIL: <你对着画面看到的客观描述，短>", "",
    ])
    return "\n".join(parts)


def parse_watchdog(reply, round_no):
    """解析监工结论。取四个标签行，容错。"""
    text = (reply or "").strip()
    out = {"round": round_no, "ts": time.time(), "verdict": "unknown",
           "issues": "", "next": "", "detail": "", "excerpt": text[-400:]}
    for line in text.splitlines():
        s = line.strip(); su = s.upper()
        if su.startswith("VERDICT:"):
            v = su.split(":", 1)[-1].strip().lower()
            out["verdict"] = ("invisible" if "invisible" in v else
                              "partial" if "partial" in v else
                              "visible" if "visible" in v else "unknown")
        elif su.startswith("ISSUES:"):
            out["issues"] = s.split(":", 1)[-1].strip()
        elif su.startswith("NEXT:"):
            out["next"] = s.split(":", 1)[-1].strip()
        elif su.startswith("DETAIL:"):
            out["detail"] = s.split(":", 1)[-1].strip()
    if not out["detail"]:
        out["detail"] = text.replace("\n", " ")[:160]
    return out


class Watchdog:
    """监工线程。inspect(prompt) -> reply 由挂载方注入（接 browser 截图工具）。"""

    def __init__(self, goal, project_path, target_url="", inspect=None,
                 brain=None, log=None, result_path=None):
        self.goal = goal
        self.project_path = project_path
        self.target_url = target_url
        self.inspect = inspect             # (prompt)->reply；None 则用 brain 纯文本（自测）
        self.brain = brain or GatewayBrain(log=log)
        self.log = log or (lambda m: None)
        self.result_path = result_path
        self._q = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        self._latest = None

    def submit(self, ctx):
        self._q.put(ctx)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="watchdog")
        self._thread.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                ctx = self._q.get(timeout=1)
            except queue.Empty:
                continue
            if ctx is None:
                break
            try:
                self._inspect(ctx)
            except Exception as ex:  # noqa: BLE001
                self.log("监工异常已隔离: %s" % ex)

    def _inspect(self, ctx):
        round_no = ctx["round"]
        prompt = build_watchdog_prompt(self.goal, self.project_path,
                                       ctx.get("module"), ctx.get("history"),
                                       self.target_url)
        if self.inspect is not None:
            reply = self.inspect(prompt)
        else:
            reply = self.brain.ask("你是独立视觉监工。", prompt, max_tokens=256, fallback="")
        wd = parse_watchdog(reply, round_no)
        wd["trigger_round"] = round_no
        self._latest = wd
        if self.result_path:
            try:
                d = os.path.dirname(self.result_path)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(self.result_path, "w", encoding="utf-8") as f:
                    json.dump(wd, f, ensure_ascii=False, indent=1)
            except Exception:  # noqa: BLE001
                pass
        self.log("监工结论：%s | 问题：%s | 下一轮：%s" % (
            wd["verdict"], wd["issues"][:60], wd["next"][:60]))

    def latest(self):
        return self._latest

    @staticmethod
    def feedback_line(wd):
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

    def stop(self):
        self._stop.set()
        try:
            self._q.put(None)
        except Exception:  # noqa: BLE001
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        # 假 inspect：返回四行结论
        wd = Watchdog("优化游戏", "/proj", target_url="http://x",
                      inspect=lambda p: ("VERDICT: partial\nISSUES: HUD 被遮挡\n"
                                         "NEXT: 把血条挪到左上角\nDETAIL: 中央有半透明遮罩"),
                      result_path=os.path.join(td, "wd.json"))
        wd.start()
        wd.submit({"round": 2, "module": {"name": "UI"}, "history": []})
        # 等结果落盘
        end = time.time() + 3
        while wd.latest() is None and time.time() < end:
            time.sleep(0.05)
        assert wd.latest() and wd.latest()["verdict"] == "partial"
        assert os.path.exists(os.path.join(td, "wd.json")), "结论应落盘"
        fb = wd.feedback_line(wd.latest())
        assert "部分可见" in fb and "血条挪到左上角" in fb, fb
        wd.stop()
        # DONE 降级相关：结论解析容错
        p = parse_watchdog("随便写没有格式", 1)
        assert p["detail"]
        print("WATCHDOG SELF-CHECK OK |", fb)
