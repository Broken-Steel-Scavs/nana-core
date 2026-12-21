# -*- coding: utf-8 -*-
r"""12 Drives — the seven emotions + five desires state machine (七情五欲).

This is the CORE of the persona MOD: 12 drive dimensions with baselines,
persistent state, event-driven deltas, time decay, loneliness growth, and
expressions. The hormone system (mood_field.py) is a DERIVED layer on top of
these 12 values — not a replacement for them.

Seven emotions (情): joy, anger, worry, yearning, sorrow, fear, surprise
Five desires (欲):  appetite, affection, possessiveness, curiosity, dominance
  (sexual desire deliberately excluded — desire here means emotional drives)

Design:
  - Persistent state (JSON), atomic write, process-safe lock.
  - apply_deltas: intake model-scored integer changes, clamp per-step to avoid
    wild swings; only known dimensions accepted.
  - relax: light per-turn regression toward baseline (prevents joy stacking to 100).
  - decay: time-based evolution during absence — regression toward baseline over
    24h (90% max, emotion leaves a trace) + loneliness lifting social drives.
  - prominent(): which drives are worth expressing (deviation from baseline).
  - No persona data: expressions are generic; a persona config may override them.

Pure stdlib, no side effects on import.
"""
import json
import os
import threading
import time

# ---- Tuning ----
MAX_STEP = 22
DECAY_RATE = 0.10
DECAY_FULL_MINUTES = 24 * 60
DECAY_MAX_FRACTION = 0.90
LONELY_START_MIN = 45
LONELY_FULL_MIN = 24 * 60
LONELY_GAIN = {
    "yearning": 16, "affection": 14, "sorrow": 10, "possessiveness": 8,
}
MIN_DEVIATION = 12
MAX_EXPRESS = 3
RELAX_RATE = 0.05

# ---- 12 dimension definitions (generic expressions; persona may override) ----
DIMS = [
    {"key": "joy", "name": "喜悦", "kind": "情", "base": 35,
     "lo": "兴致缺缺", "hi": "开心到想欢呼",
     "express": [(78, "开心得快要跳起来，满脑子都是好事，语气止不住地雀跃"),
                 (58, "心情很好，说话轻快带笑"),
                 (42, "心里有点甜，语气软软的")]},
    {"key": "anger", "name": "恼怒", "kind": "情", "base": 5,
     "lo": "全然不恼", "hi": "气到想拍桌",
     "express": [(78, "正在气头上，气得不轻，说话带火气"),
                 (55, "有点上火，语气会冲一点"),
                 (38, "微微不高兴，语气带点刺")]},
    {"key": "worry", "name": "忧愁", "kind": "情", "base": 12,
     "lo": "无忧无虑", "hi": "愁到心里发沉",
     "express": [(78, "忧心忡忡，说的话都带着放不下的牵挂"),
                 (56, "挺发愁的，语气沉甸甸的"),
                 (40, "有点犯愁，语气放轻了")]},
    {"key": "yearning", "name": "思念", "kind": "情", "base": 20,
     "lo": "不想念", "hi": "思念到坐立难安",
     "express": [(78, "特别想念，一刻没见都惦记，话里全是牵挂"),
                 (58, "很想念，忍不住提起"),
                 (42, "有点想念，语气软软的")]},
    {"key": "sorrow", "name": "悲伤", "kind": "情", "base": 5,
     "lo": "毫无难过", "hi": "难过得想掉眼泪",
     "express": [(78, "难过得厉害，声音发闷带鼻音"),
                 (55, "挺难过的，语气低落"),
                 (38, "有点难过，语气有点沉")]},
    {"key": "fear", "name": "恐惧", "kind": "情", "base": 5,
     "lo": "毫无惧意", "hi": "怕到心里发毛",
     "express": [(78, "害怕得不行，说话发紧"),
                 (55, "有点害怕，语气发虚"),
                 (38, "微微不安，语气有点犹豫")]},
    {"key": "surprise", "name": "惊讶", "kind": "情", "base": 10,
     "lo": "见怪不怪", "hi": "惊讶得说不出话",
     "express": [(78, "惊讶得瞪大眼睛，话都乱了"),
                 (56, "挺吃一惊的，语气带着意外"),
                 (40, "有点意外，语气带了点好奇")]},
    {"key": "appetite", "name": "食欲", "kind": "欲", "base": 25,
     "lo": "不想吃", "hi": "馋得不行",
     "express": [(80, "馋得不行，满脑子都是好吃的"),
                 (60, "挺想吃的，念叨着想吃点心"),
                 (44, "有点馋，想找点好吃的")]},
    {"key": "affection", "name": "依恋欲", "kind": "欲", "base": 40,
     "lo": "想自己待着", "hi": "急切想黏着对方",
     "express": [(80, "特别想黏着、靠近对方，话里话外都想被放在心上"),
                 (62, "很想挨着，想被在乎"),
                 (50, "想靠近，语气亲昵")]},
    {"key": "possessiveness", "name": "占有欲", "kind": "欲", "base": 18,
     "lo": "毫不在意", "hi": "醋到想把对方藏起来",
     "express": [(80, "醋意大发，特别想独占对方的注意力"),
                 (60, "挺吃醋的，想独占注意力"),
                 (46, "有点在意对方和别人好，语气带点酸")]},
    {"key": "curiosity", "name": "求知欲", "kind": "欲", "base": 25,
     "lo": "毫无兴趣", "hi": "急切想追问到底",
     "express": [(80, "好奇得不行，追着对方想问个明白"),
                 (60, "很有兴趣，老想追问细节"),
                 (44, "有点好奇，想多打听两句")]},
    {"key": "dominance", "name": "主导欲", "kind": "欲", "base": 15,
     "lo": "完全随对方", "hi": "急切想拿捏、当小恶魔",
     "express": [(80, "小恶魔本性上来了，特别想拿捏、使唤、逗对方"),
                 (60, "想主导一下，喜欢指挥、逗对方"),
                 (46, "有点想使坏逗人，语气俏皮")]},
]

KEYS = [d["key"] for d in DIMS]
BY_KEY = {d["key"]: d for d in DIMS}
BASELINE = {d["key"]: d["base"] for d in DIMS}


def _clamp(v, lo=0, hi=100):
    return max(lo, min(hi, int(v)))


def default_state():
    # `baseline` is the persona's per-character resting point. relax()/decay()
    # regress toward THIS, not the module-wide BASELINE, so a forged persona
    # keeps its shape. Old state files (no `baseline`) fall back to BASELINE.
    return {"values": dict(BASELINE), "baseline": dict(BASELINE),
            "updated_at": 0.0, "version": 3}


def _clean_values(raw, fallback):
    """Clamp a dict of drive values to KEYS, filling gaps from `fallback`."""
    clean = {}
    for k in KEYS:
        try:
            clean[k] = _clamp((raw or {}).get(k, fallback[k]))
        except Exception:  # noqa: BLE001
            clean[k] = fallback[k]
    return clean


class Drives:
    """12-drive persistent state machine. Thread-safe, atomic save."""

    def __init__(self, path=None, log=None):
        self.path = path or os.environ.get(
            "PERSONA_DRIVES_FILE",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), ".state", "drives.json"))
        self.log = log or (lambda m: None)
        self._lock = threading.RLock()
        self.state = default_state()

    # ---- persistence ----
    def load(self):
        with self._lock:
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                # v2 had no baseline: treat module BASELINE as that persona's base.
                base = _clean_values(d.get("baseline"), BASELINE)
                vals = _clean_values(d.get("values"), base)
                self.state = {"values": vals, "baseline": base,
                              "updated_at": float(d.get("updated_at", 0.0) or 0.0),
                              "version": 3}
            except Exception as ex:  # noqa: BLE001
                self.state = default_state()
                self.log("[drives] load failed, using baseline: %s" % ex)
            return self

    def save(self):
        with self._lock:
            try:
                d = os.path.dirname(self.path)
                if d:
                    os.makedirs(d, exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.state, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)  # atomic
                return True
            except Exception as ex:  # noqa: BLE001
                self.log("[drives] save failed: %s" % ex)
                return False

    # ---- value access ----
    def values(self):
        with self._lock:
            return dict(self.state["values"])

    def baseline(self):
        """This persona's resting point (falls back to module BASELINE)."""
        with self._lock:
            return dict(self.state.get("baseline") or BASELINE)

    def brief(self):
        """Compact one-line snapshot for prompts."""
        vals = self.values()
        return ", ".join("%s=%d" % (k, vals[k]) for k in KEYS)

    def deviations(self):
        vals, base = self.values(), self.baseline()
        return {k: vals[k] - base[k] for k in KEYS}

    def set_baseline(self, values, reset=True):
        """Forge a persona: set its resting point and (optionally) snap current
        values onto it so the new character starts exactly at the designed shape.
        Unknown keys are ignored; values are clamped 0..100.
        """
        applied = {}
        with self._lock:
            base = _clean_values(values, self.state.get("baseline") or BASELINE)
            self.state["baseline"] = base
            if reset:
                self.state["values"] = dict(base)
            self.state["updated_at"] = time.time()
            applied = dict(base)
        return applied

    # ---- mutations ----
    def apply_deltas(self, deltas):
        """Apply model-scored integer deltas; clamp per-step; return applied."""
        applied = {}
        with self._lock:
            for k, raw in (deltas or {}).items():
                if k not in BY_KEY:
                    continue
                try:
                    step = int(round(float(raw)))
                except Exception:  # noqa: BLE001
                    continue
                if step == 0:
                    continue
                step = max(-MAX_STEP, min(MAX_STEP, step))
                old = self.state["values"][k]
                new = _clamp(old + step)
                real = new - old
                if real:
                    self.state["values"][k] = new
                    applied[k] = real
            if applied:
                self.state["updated_at"] = time.time()
        return applied

    def relax(self, rate=None):
        """Light per-turn regression toward THIS persona's baseline; return applied."""
        rate = RELAX_RATE if rate is None else rate
        applied = {}
        with self._lock:
            base = self.state.get("baseline") or BASELINE
            for k in KEYS:
                cur = self.state["values"][k]
                step = int(round((base[k] - cur) * rate))
                if step == 0:
                    continue
                new = _clamp(cur + step)
                real = new - cur
                if real:
                    self.state["values"][k] = new
                    applied[k] = real
        return applied

    def decay(self, elapsed_minutes=None):
        """Absence evolution: regression toward baseline + loneliness lift.
        Returns applied changes. Direct time evolution, not subject to MAX_STEP.
        """
        rate = DECAY_RATE
        lonely = 0.0
        if elapsed_minutes is not None and elapsed_minutes > 0:
            if elapsed_minutes < 1:
                return {}
            rate = min(DECAY_MAX_FRACTION,
                       DECAY_MAX_FRACTION * elapsed_minutes / float(DECAY_FULL_MINUTES))
            if elapsed_minutes > LONELY_START_MIN:
                span = (elapsed_minutes - LONELY_START_MIN) / float(
                    LONELY_FULL_MIN - LONELY_START_MIN)
                lonely = min(1.0, span)
        applied = {}
        with self._lock:
            pbase = self.state.get("baseline") or BASELINE
            for k in KEYS:
                cur = self.state["values"][k]
                base = pbase[k]
                target = base + int(round(LONELY_GAIN.get(k, 0) * lonely))
                diff = target - cur
                if diff == 0:
                    continue
                step = diff if diff > 0 else int(round(diff * rate))
                if step == 0:
                    continue
                new = _clamp(cur + step)
                real = new - cur
                if real:
                    self.state["values"][k] = new
                    applied[k] = real
        return applied

    # ---- expression ----
    def prominent(self, max_n=MAX_EXPRESS, min_dev=MIN_DEVIATION):
        """Drives worth expressing, ordered by deviation from baseline."""
        dev = self.deviations()
        ranked = [(k, d) for k, d in dev.items() if abs(d) >= min_dev]
        ranked.sort(key=lambda x: abs(x[1]), reverse=True)
        return ranked[:max_n]

    def expression(self, key, value=None):
        """Human-readable expression for one drive at current (or given) value."""
        d = BY_KEY.get(key)
        if not d:
            return ""
        v = self.values()[key] if value is None else value
        for threshold, text in d["express"]:
            if v >= threshold:
                return text
        return d["lo"] if v < self.baseline()[key] else ""

    def section(self):
        """Full persona-mood section for prompt injection (generic wording)."""
        lines = []
        for k, dev in self.prominent():
            lines.append("- %s(%s): %s" % (
                BY_KEY[k]["name"], BY_KEY[k]["kind"], self.expression(k)))
        return "\n".join(lines)

    def status(self):
        return {"dimensions": len(DIMS), "emotions": 7, "desires": 5,
                "baseline": self.baseline(), "factory_baseline": BASELINE,
                "path": self.path, "updated_at": self.state["updated_at"]}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "drives.json")
        d = Drives(path=p).load()
        assert len(KEYS) == 12
        assert len(d.values()) == 12
        assert d.values()["joy"] == 35
        # deltas clamp
        d.apply_deltas({"joy": 50, "bogus": 99})
        assert d.values()["joy"] == 35 + MAX_STEP
        assert "bogus" not in d.values()
        d.save()
        d2 = Drives(path=p).load()
        assert d2.values()["joy"] == 35 + MAX_STEP
        # relax + prominent
        d2.relax()
        assert d2.values()["joy"] < 35 + MAX_STEP
        prom = d2.prominent()
        assert prom and prom[0][0] == "joy"
        # forge a persona: custom baseline survives relax + reload (v3)
        d2.set_baseline({"joy": 70, "anger": 2})
        assert d2.values()["joy"] == 70 and d2.baseline()["joy"] == 70
        d2.apply_deltas({"joy": 20})
        d2.relax(rate=0.5)
        assert d2.values()["joy"] > 60, "relax must regress toward forged base (70), not 35"
        d2.save()
        d3 = Drives(path=p).load()
        assert d3.baseline()["joy"] == 70 and d3.baseline()["anger"] == 2
        # v2 migration: old state without `baseline` still loads fine
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"values": {"joy": 44}, "updated_at": 1.0, "version": 2}, f)
        d4 = Drives(path=p).load()
        assert d4.baseline()["joy"] == BASELINE["joy"]
        assert d4.values()["joy"] == 44
        print("12 drives:", len(d3.values()), "| forged joy base:", d3.baseline()["joy"])
        print("DRIVES SELF-CHECK OK")
