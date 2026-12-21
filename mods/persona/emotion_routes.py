# -*- coding: utf-8 -*-
r"""情绪三路 + 双脑分流 + 字数罢工（通用化自 G 盘 nana_emotion_routes.py）。

全部基于 persona 已有的 EmotionBrain（通用 OpenAI 兼容客户端）和 Drives（12 维
状态机），不重复实现、不直连任何 G 盘模块。四个软任务 + 一个闸门：

  路A score_and_commit()：原话过情绪脑打分 → 写回 12 维 → 落盘。
  路B twist_for_logic()：中性原话按当前情绪曲解成带情绪版本（带护栏，防误伤任务）。
  双脑分流 free_chat()：纯闲聊走免费情绪脑直接答，省逻辑脑/在线 token。
  字数罢工 mood_limit()：悲伤高→限字/过度情绪拒绝工作。
  闸门 tool_gate_decision()：严格三态，只有明确 tool=0 才 drop，其余全 keep（fail-safe）。

硬护栏（不要放宽）：
  - 路A 用主人原话打分，绝不用曲解文本。
  - 路B 精确指令/路径/网址/长数字不曲解；漏字(<60%)或人称被篡改 → 回退原话。
  - 闸门绝不能复用 needs_tool()：它把"失败降级"和"明确闲聊"都返回 False，
    脑一抽风就会把干活请求的工具丢光。必须严格拿到 tool=0 才 drop。
  - 任何失败 → 安全降级（空串/False/keep/original），永不抛异常。

开关：NANA_GW_EMO_ROUTES=0 全关；各路 NANA_GW_ROUTE_A/B/C、NANA_GW_FREE_CHAT、
NANA_GW_MOOD_LIMIT 单独关。
"""
import os
import re
import json

_SATORI_SYS = (
    "You are an emotion scorer. Given a user message and the current 12-drive values, "
    "output ONLY a JSON object of integer deltas (-6..+6) for drives that clearly changed. "
    "Keys: joy, affection, yearning, sorrow, fear, anger, surprise, appetite, attachment, "
    "possessiveness, curiosity, dominance. Default: no keys. Never explain."
)
_TWIST_SYS = (
    "Rewrite the user's message in the same words but colored by the current emotional tone. "
    "Keep every character of the original meaning, all pronouns, and all facts. "
    "Output only the rewritten sentence."
)
_TOOL_INTENT_SYS = (
    "Decide if this message asks the assistant to DO WORK (use tools / perform a task) "
    "or is pure chit-chat. Output ONLY JSON: {\"tool\": 0} for chit-chat, {\"tool\": 1} for work."
)
_RISKY = (
    re.compile(r"[A-Za-z]:[\\/]|\\\\|[\\/](?:Users|home|Windows|Program|tmp)\b"),
    re.compile(r"\.\s*(?:py|txt|json|yml|yaml|md|exe|bat|sh|js|ts|zip|png|jpg|mp4)\b", re.I),
    re.compile(r"删除|删掉|移除|卸载|清空|覆盖|格式化|重命名|移动到|复制|执行|运行命令|安装"),
    re.compile(r"https?://|www\."),
    re.compile(r"\b\d{4,}\b"),
)


def _sub(name, default="1"):
    return os.environ.get(name, default) != "0"


class EmotionRoutes:
    def __init__(self, brain=None, drives=None, log=None, keys=None,
                 baseline=None, use_brain_strength=None):
        """brain: EmotionBrain-like with _chat(system,user)->str 或 ask(system,user)。
        drives: Drives-like with load()/relax()/brief()/values()/apply_deltas()/save()。
        baseline: dict of 12-drive baseline (for mood_limit / big-emotion detection).
        use_brain_strength: optional callable(text)->bool for free-chat routing (brain C).
        """
        self.brain = brain
        self.drives = drives
        self.log = log or (lambda m: None)
        self.keys = list(keys or [])
        self.baseline = dict(baseline or {})
        self.use_brain_strength = use_brain_strength
        self.stats = {"score": 0, "twist": 0, "free_chat": 0, "gate_drop": 0}

    def on(self):
        return os.environ.get("NANA_GW_EMO_ROUTES", "1") != "0"

    def _ask(self, system, user_text, max_tokens=64, temperature=0.3):
        if not self.brain:
            return ""
        if hasattr(self.brain, "ask"):
            return self.brain.ask(system, user_text, max_tokens=max_tokens,
                                  temperature=temperature) or ""
        if hasattr(self.brain, "_chat"):
            try:
                return self.brain._chat([
                    {"role": "system", "content": system},
                    {"role": "user", "content": (user_text or "").strip()},
                ], max_tokens=max_tokens, temperature=temperature) or ""
            except Exception as ex:
                self.log("[情绪路由] brain _chat 失败: %s" % ex)
                return ""
        return ""

    # ---- 路A：打分写回 ----
    def score_and_commit(self, user_text, weak_fn=None):
        if not self.on() or not _sub("NANA_GW_ROUTE_A") or not user_text or not self.drives:
            return {}
        try:
            self.drives.load()
            self.drives.relax()
            raw = self._ask(_SATORI_SYS, user_text, max_tokens=96, temperature=0.3)
            delta = self._parse_deltas(raw)
            # 弱信号补分：只补情绪脑没覆盖到的维度，不重复加同一 key
            if weak_fn:
                try:
                    wd = weak_fn(user_text) or {}
                    added = {k: int(v) for k, v in wd.items()
                             if k in self.keys and k not in delta}
                    delta.update(added)
                    if added:
                        self.log("[路A] 弱信号补分(未覆盖维度): %s" % added)
                except Exception as ex:
                    self.log("[路A] 弱信号失败已隔离: %s" % ex)
            applied = self.drives.apply_deltas(delta)
            self.drives.save()
            if applied:
                self.stats["score"] += 1
                self.log("[路A] 打分写回: %s" % applied)
            return applied
        except Exception as ex:
            self.log("[路A] 失败已隔离: %s" % ex)
            return {}

    def _parse_deltas(self, raw):
        if not raw:
            return {}
        txt = str(raw).strip()
        i, j = txt.find("{"), txt.rfind("}")
        candidates = []
        if i >= 0 and j > i:
            candidates.append(txt[i:j + 1])
        compact = txt.replace(" ", "").strip().strip("`").strip()
        if compact.startswith("{") and compact.endswith("}"):
            candidates.append(compact)
        for c in candidates:
            try:
                d = json.loads(c)
                return {k: int(v) for k, v in d.items()
                        if k in self.keys and isinstance(v, (int, float))}
            except Exception:
                pass
        return {}

    # ---- 路B：语气曲解（带护栏）----
    def twist_for_logic(self, user_text):
        if not self.on() or not _sub("NANA_GW_ROUTE_B") or not user_text or not self.drives:
            return user_text, False
        if any(p.search(user_text) for p in _RISKY):
            return user_text, False
        try:
            brief = self.drives.brief()
            out = self._ask(_TWIST_SYS, "%s\n[current drives] %s" % (user_text, brief),
                            max_tokens=128, temperature=0.6)
            if not out or len(out) < len(user_text) * 0.6:
                return user_text, False
            def kinds(s):
                return {c for c in ("我", "你", "他", "她") if c in (s or "")}
            if not kinds(user_text).issubset(kinds(out)):
                self.log("[路B] 人称被改，回退原话")
                return user_text, False
            self.stats["twist"] += 1
            return out, True
        except Exception as ex:
            self.log("[路B] 失败已隔离，用原话: %s" % ex)
            return user_text, False

    # ---- 闸门：严格三态 ----
    def tool_gate_decision(self, user_text):
        if not self.on() or not _sub("NANA_GW_ROUTE_C") or not user_text or not self.brain:
            return "keep"
        raw = self._ask(_TOOL_INTENT_SYS, user_text, max_tokens=24, temperature=0.1)
        if not raw:
            return "keep"
        txt = str(raw).strip()
        i, j = txt.find("{"), txt.rfind("}")
        candidates = []
        if i >= 0 and j > i:
            candidates.append(txt[i:j + 1])
        compact = txt.replace(" ", "").strip().strip("`").strip()
        if compact.startswith("{") and compact.endswith("}"):
            candidates.append(compact)
        for c in candidates:
            try:
                v = int(json.loads(c).get("tool", -1))
                if v == 0:
                    self.stats["gate_drop"] += 1
                    return "drop"
                if v == 1:
                    return "keep"
            except Exception:
                pass
        return "keep"  # 解析不出 → 保留工具

    # ---- 双脑分流：纯闲聊免费脑答 ----
    def free_chat(self, history, user_text):
        if not self.on() or not _sub("NANA_GW_FREE_CHAT") or not user_text or not self.brain:
            return ""
        try:
            seg = self.drives.brief() if self.drives else ""
            msgs = list(history or []) + [
                {"role": "system", "content": "current emotional tone: " + seg},
                {"role": "user", "content": (user_text or "").strip()},
            ]
            out = ""
            if hasattr(self.brain, "_chat"):
                out = self.brain._chat(msgs, max_tokens=256, temperature=0.8) or ""
            elif hasattr(self.brain, "chat"):
                out = self.brain.chat(history or [], user_text, mood_segment=seg) or ""
            if out:
                self.stats["free_chat"] += 1
            return out.strip()
        except Exception as ex:
            self.log("[免费脑分流] 失败已隔离: %s" % ex)
            return ""

    # ---- 字数压缩 / 罢工 ----
    def mood_limit(self):
        if not self.on() or not _sub("NANA_GW_MOOD_LIMIT") or not self.drives:
            return ""
        try:
            vals = self.drives.values()
            sorrow = float(vals.get("sorrow", 0))
            base_sorrow = float(self.baseline.get("sorrow", 5))
            over = sorrow - base_sorrow
            if over >= 40:
                return "【此刻情绪】难过得不想干活了，只陪你聊天，先别派任务。"
            if over >= 25:
                return "【说话长度】心里发沉，回复控制在 30 字以内，短一点。"
            if over >= 15:
                return "【说话长度】情绪有点低，回复控制在 60 字以内。"
        except Exception as ex:
            self.log("[字数压缩] 失败已隔离: %s" % ex)
        return ""

    def status(self):
        return {"enabled": self.on(),
                "route_a": self.on() and _sub("NANA_GW_ROUTE_A"),
                "route_b": self.on() and _sub("NANA_GW_ROUTE_B"),
                "route_c": self.on() and _sub("NANA_GW_ROUTE_C"),
                "free_chat": self.on() and _sub("NANA_GW_FREE_CHAT"),
                "mood_limit": self.on() and _sub("NANA_GW_MOOD_LIMIT"),
                "brain_available": bool(self.brain), "stats": dict(self.stats)}


if __name__ == "__main__":
    class FakeBrain:
        def ask(self, system, user_text, max_tokens=64, temperature=0.3):
            if "emotion scorer" in system:
                return '{"joy": 3, "affection": 2}'
            if "Rewrite" in system:
                return user_text + "呢"
            if "chit-chat" in system.lower():
                return '{"tool": 0}'
            return "闲聊回复"
        def _chat(self, messages, max_tokens=64, temperature=0.3):
            system = messages[0].get("content", "") if messages else ""
            if "emotion scorer" in system:
                return '{"joy": 3, "affection": 2}'
            if "Rewrite" in system:
                return messages[-1].get("content", "") + "呢"
            if "chit-chat" in system.lower():
                return '{"tool": 0}'
            return "闲聊回复"
    class FakeDrives:
        def load(self): pass
        def relax(self): pass
        def brief(self): return "joy=40, sorrow=5"
        def values(self): return {"sorrow": 50}
        def apply_deltas(self, d): return dict(d)
        def save(self): pass
    r = EmotionRoutes(brain=FakeBrain(), drives=FakeDrives(),
                      keys=["joy", "affection", "sorrow"], baseline={"sorrow": 5})
    assert r.score_and_commit("今天真开心") == {"joy": 3, "affection": 2}
    txt, twisted = r.twist_for_logic("你好呀")
    assert twisted and txt.endswith("呢")
    txt2, t2 = r.twist_for_logic("删除 C:\\Windows\\x")
    assert not t2 and txt2.startswith("删除"), "risky path must not be twisted"
    assert r.tool_gate_decision("今天天气不错") == "drop"
    assert r.tool_gate_decision("帮我写个文件") == "drop"  # fake brain always says chit-chat
    assert "30 字" in r.mood_limit() or "不想干活" in r.mood_limit()
    assert r.free_chat([], "陪我聊聊")
    print("EMOTION-ROUTES SELF-CHECK OK |", r.status()["stats"])
