# -*- coding: utf-8 -*-
r"""弱信号打分 —— 补七情五欲"默认不动"的短板（规则兜底 + 可选本地脑）。

通用化自 G 盘 nana_weak_signal.py。情绪脑的铁律是"默认什么都不加，只有明确证据
才动分"，挡住了强情绪被寒暄叠满，但也让弱信号（敷衍/冷淡/调侃/吃醋）激不起情绪。
本模块识别这些弱信号，输出克制的 12 维小 delta，由调用方决定是否叠加。

铁律：
  * 纯查询：不写状态、不改 drives。
  * NANA_WEAK_SIGNAL=0 一键关闭；模型失败降级规则匹配（零依赖），仍失败返回 {}。
  * delta 克制：单维 ±1~6，避免大起大落。
  * 不烧在线 token：模型打分走注入的 brain 回调（接入方确保指向本地脑）。
"""
import os
import re

FALLBACK_KEYS = ["joy", "anger", "worry", "yearning", "sorrow", "fear",
                 "surprise", "appetite", "affection", "possessiveness",
                 "curiosity", "dominance"]
_MAX = 6

# 规则兜底：(正则, key, delta)。确定性、零依赖。
_RULES = [
    (re.compile(r"^\s*(嗯+|哦+|噢+|随便|都行|行了|知道了|好吧|ok|OK)(吧|了|呀|呢)?[\s。！？~～]*$"), "affection", -3),
    (re.compile(r"^\s*(嗯+|哦+|噢+|随便|都行|行了|知道了|好吧)(吧|了|呀|呢)?[\s。！？~～]*$"), "yearning", 2),
    (re.compile(r"(没空|在忙|忙着呢|我先忙|先忙了|回头再说|回头说|先这样|别烦|没工夫)"), "yearning", 3),
    (re.compile(r"(没空|在忙|忙着呢|我先忙|先忙了|回头再说|回头说|先这样|别烦|没工夫)"), "worry", 2),
    (re.compile(r"(小笨蛋|傻瓜|笨蛋|逗你|糊弄|小恶魔|使唤)"), "possessiveness", 2),
    (re.compile(r"(小笨蛋|傻瓜|笨蛋|逗你|糊弄|小恶魔|使唤)"), "affection", 1),
    (re.compile(r"(我跟.{1,8}(聊|玩|出去)|和.{1,8}(聊得|玩得)好)"), "possessiveness", 3),
    (re.compile(r"(我跟.{1,8}(聊|玩|出去)|和.{1,8}(聊得|玩得)好)"), "affection", 2),
    (re.compile(r"(早点睡|多喝水|注意身体|别熬了)"), "affection", 2),
    (re.compile(r"(这是什么|什么是|诶|咦|好奇|为什么)"), "curiosity", 2),
]
_POLITE = re.compile(r"(谢谢|感谢|辛苦|麻烦你|好的呢|收到)")
_SYS = (
    "Judge whether a sentence contains SUBTLE implicit emotion signals. "
    "Output ONLY JSON: {\"changes\":{\"key\":int}}, or {\"changes\":{}} if none. "
    "Keys: joy anger worry yearning sorrow fear surprise appetite affection "
    "possessiveness curiosity dominance. Only weak signals (perfunctory/cold/teasing/"
    "jealousy); ignore strong emotions and plain tasks. Per-key delta -4..+4. "
    "Never invent. Only output JSON."
)


class WeakSignal:
    def __init__(self, brain_call=None, keys=None, log=None):
        self.brain_call = brain_call
        self.keys = list(keys or FALLBACK_KEYS)
        self.log = log or (lambda m: None)

    def on(self):
        return os.environ.get("NANA_WEAK_SIGNAL", "1") == "1"

    @staticmethod
    def _clamp(d):
        return max(-_MAX, min(_MAX, d))

    def rule_score(self, text):
        if not isinstance(text, str) or not text.strip():
            return {}
        if _POLITE.search(text):
            return {}
        out = {}
        for rx, key, delta in _RULES:
            if rx.search(text):
                out[key] = out.get(key, 0) + delta
        return {k: self._clamp(v) for k, v in out.items()}

    def _parse(self, raw):
        if not raw:
            return {}
        txt = str(raw).strip()
        i, j = txt.find("{"), txt.rfind("}")
        if i < 0 or j <= i:
            return {}
        try:
            import json
            data = json.loads(txt[i:j + 1])
        except Exception:
            return {}
        ch = data.get("changes") if isinstance(data, dict) else None
        if not isinstance(ch, dict):
            return {}
        out = {}
        for k, v in ch.items():
            if k not in self.keys:
                continue
            try:
                d = self._clamp(int(round(float(v))))
            except (TypeError, ValueError):
                continue
            if d:
                out[k] = out.get(k, 0) + d
        return {k: self._clamp(v) for k, v in out.items()}

    def score(self, text, use_model=None):
        if not isinstance(text, str) or not text.strip():
            return {}
        want_model = use_model if use_model is not None else self.on()
        if want_model and self.brain_call:
            try:
                d = self._parse(self.brain_call(_SYS, text[:300], max_tokens=80) or "")
                if d:
                    return d
            except Exception as ex:
                self.log("[弱信号] 模型失败降级规则: %s" % ex)
        return self.rule_score(text)

    def status(self):
        return {"enabled": self.on(), "rules": len(_RULES),
                "keys": len(self.keys), "model": bool(self.brain_call)}


if __name__ == "__main__":
    w = WeakSignal()
    assert w.rule_score("嗯")["affection"] == -3
    assert w.rule_score("我跟小明聊得很好")["possessiveness"] == 3
    assert w.rule_score("谢谢你") == {}, "polite should not be cold"
    assert w.score("在忙")["yearning"] == 3
    print("WEAK-SIGNAL SELF-CHECK OK |", w.status())
