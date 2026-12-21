# -*- coding: utf-8 -*-
r"""人格底色整理层 —— 裸逻辑脑空闲时把账本归纳成一段清晰人格画像。

通用化自 G 盘 nana_persona_baseline.py。账本(disposition)吐的是零散轴值和事件，
缺一个冷静的整理者把它们归纳成"经历这些之后，现在是个怎样的人"——一段连贯画像。
用不带人格/情绪着色的裸逻辑脑整理：它不会代入角色演戏、不会自我美化。

铁律：
  * 只做归纳、不做对话、不做决策：喂账本数据 → 要一段第三人称人格描述文本。
    prompt 明令"不许脑补没发生的经历"；只表达已有账本值，绝不回写账本。
  * 空闲才跑、低频：距上次整理满 N 在线小时且账本有新事件才整理一次。
  * 直连注入的 brain 回调（经总线）、零在线 token（用本地脑）、带超时。
  * 失败沿用上一版底色，异常隔离。可关可回滚：NANA_BASELINE=0；状态留版本履历。

brain 回调：call(prompt, system, max_tokens) -> str，由接入方注入（本地裸脑）。
"""
import os
import json
import time
import threading

_SYS = (
    "You are a calm personality summarizer. You are NOT the character — do not roleplay, "
    "do not speak in first person. You receive a 'character ledger': a few axis values "
    "(0 = innate baseline, positive = toward the positive pole, negative = toward the "
    "negative pole, larger absolute = stronger deviation) plus key events that pushed "
    "those axes. Write a 150-250 character third-person description of 'what kind of "
    "person they have become after these experiences'. Requirements:\n"
    "1. Concrete behavioral tendencies, not vague adjectives;\n"
    "2. Show cause and effect — which kinds of experiences pushed them this way;\n"
    "3. Only summarize what is in the ledger. NEVER invent experiences not listed;\n"
    "4. Output only the description itself — no title, no explanation."
)
_BAD = ("以下是", "作为一个", "作为AI", "system", "人格账本", "性格账本", "prompt", "归纳器")
_AXIS_LABEL_HINT = "axis values: 0=innate baseline, +/- = deviation"


class Baseliner:
    def __init__(self, brain_call=None, path=None, interval_h=6, timeout=60, log=None):
        self.brain_call = brain_call
        self.path = path
        self.interval_h = interval_h
        self.timeout = timeout
        self.log = log or (lambda m: None)
        self._lock = threading.RLock()

    def on(self):
        return os.environ.get("NANA_BASELINE", "1") != "0"

    def _load(self):
        try:
            if self.path and os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        return {"current": "", "history": [], "last_event_count": 0, "last_gen_h": -1e9}

    def _save(self, d):
        try:
            if not self.path:
                return
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception as ex:
            self.log("[人格底色] 保存失败: %s" % ex)

    def build_prompt(self, ledger, satori=None):
        parts = ["【性格账本 · 各轴当前值（0=天性基线）】", _AXIS_LABEL_HINT]
        for k, v in (ledger.get("axes") or {}).items():
            parts.append("- %s：%+.0f%s" % (k, float(v),
                                            "（偏离明显）" if abs(float(v)) > 15 else ""))
        evs = ledger.get("events") or []
        if evs:
            parts.append("\n【近期推着变化的经历（最近12条）】")
            for ev in evs[-12:]:
                sigs = ", ".join(s.get("signal", "") for s in (ev.get("signals") or []))
                if sigs:
                    parts.append("- %s" % sigs)
        sats = satori or []
        if sats:
            parts.append("\n【自己想通的事】")
            for s in sats[-5:]:
                t = s.get("her_text") or s.get("trigger") or ""
                if t:
                    parts.append("- " + t[:120])
        return "\n".join(parts)

    @staticmethod
    def validate(text):
        if not text or len(text) < 60 or len(text) > 600:
            return False
        return not any(b in text for b in _BAD)

    def maybe_refresh(self, ledger=None, satori=None, online_h=0.0, force=False):
        if not self.on() or not self.brain_call:
            return False, "disabled"
        try:
            ledger = ledger or {}
            d = self._load()
            event_count = len(ledger.get("events") or [])
            if not force:
                if event_count <= int(d.get("last_event_count", 0)):
                    return False, "no_new_events"
                if online_h - float(d.get("last_gen_h", -1e9)) < self.interval_h:
                    return False, "too_soon"
            if not any(abs(float(v)) > 8 for v in (ledger.get("axes") or {}).values()):
                return False, "no_deviation"
            prompt = self.build_prompt(ledger, satori)
            self.log("[人格底色] 空闲整理中（账本%d事件）..." % event_count)
            text = self.brain_call(prompt, _SYS, max_tokens=420) or ""
            if not self.validate(text):
                self.log("[人格底色] 输出未通过校验，沿用上一版: %r" % text[:80])
                return False, "invalid_output"
            prev = d.get("current", "")
            if prev and (not d.get("history") or d["history"][-1].get("text") != prev):
                d.setdefault("history", []).append({"text": prev, "gen_h": d.get("last_gen_h", 0),
                                                    "replaced_at": time.time()})
                d["history"] = d["history"][-20:]
            d["current"] = text
            d["last_event_count"] = event_count
            d["last_gen_h"] = online_h
            d["updated_at"] = time.time()
            self._save(d)
            self.log("[人格底色] 已产出 %d 字画像（第%d版）" % (len(text), len(d["history"]) + 1))
            return True, "ok"
        except Exception as ex:
            self.log("[人格底色] 整理异常已隔离，沿用上一版: %s" % ex)
            return False, "error:%s" % str(ex)[:60]

    def current(self):
        if not self.on():
            return ""
        try:
            return str(self._load().get("current", "") or "")
        except Exception:
            return ""

    def rollback(self):
        d = self._load()
        hist = d.get("history") or []
        if not hist:
            return False
        prev = hist.pop()
        d["current"] = prev.get("text", "")
        d["history"] = hist
        self._save(d)
        return True

    def status(self):
        d = self._load()
        return {"enabled": self.on(), "has_baseline": bool(d.get("current")),
                "chars": len(d.get("current", "")),
                "versions": len(d.get("history", [])) + (1 if d.get("current") else 0),
                "last_gen_h": d.get("last_gen_h"), "interval_h": self.interval_h}


if __name__ == "__main__":
    import tempfile
    good = ("经历这些之后，她做事会先想一遍再动手，因为之前几次出错变得谨慎；"
            "被夸多了也有点小得意，但心里留着一道自己的门，不再什么都依赖别人，"
            "遇到新东西时胆子也大了些，愿意自己拿主意。")
    with tempfile.TemporaryDirectory() as td:
        def fake_brain(prompt, system, max_tokens=420):
            return good
        b = Baseliner(brain_call=fake_brain, path=os.path.join(td, "base.json"), interval_h=6)
        assert b.validate(good) and not b.validate("以下是根据账本归纳")
        ledger = {"axes": {"caution": 45, "humility": 20}, "events": [{"signals": [{"signal": "被夸"}]}]}
        ok, why = b.maybe_refresh(ledger, online_h=10, force=True)
        assert ok and b.current() == good, (ok, why)
        ok2, why2 = b.maybe_refresh(ledger, online_h=11)  # no new events yet
        assert not ok2 and why2 == "no_new_events", (ok2, why2)
        ledger2 = {"axes": {"caution": 45}, "events": [{"signals": [{"signal": "被夸"}]},
                                                         {"signals": [{"signal": "被善待"}]}]}
        ok3, why3 = b.maybe_refresh(ledger2, online_h=11)  # new events but too soon
        assert not ok3 and why3 == "too_soon", (ok3, why3)
        # second forced refresh pushes the first version into history
        ok4, _ = b.maybe_refresh(ledger2, online_h=12, force=True)
        assert ok4 and b.status()["versions"] >= 2
        assert b.rollback()
        print("BASELINER SELF-CHECK OK |", b.status())
