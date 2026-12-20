# -*- coding: utf-8 -*-
r"""Derived Emotion Field — 12 drives -> 6 hormones -> PAD + compound modes + implicit felt.

Pure computation, zero tokens: reads 12 numeric drive values, derives a mood state.
No network, no file writes, no model calls, no dependency on any persona data.

Data flow:
  12 drives --HORMONE_PAIRS(2:1)--> 6 hormones
            --W_HORMONE--> PAD (valence/arousal/dominance)
            --detect_mode--> compound mode (tsundere / sulky / ...)
            --FELT--> implicit felt sentence (safe to speak, no scores/emoji)

Intrinsic drift (OU bounded random walk) simulates "mood flows even when nobody
interacts". Off by default; enable with PERSONA_DRIFT=1. The drift accumulator is
process-local (resets on restart = "woke up with a fresh mood"), never persisted.

All derive* are exception-safe: any error returns an empty dict / calm state,
so a caller never crashes on bad mood data.
"""
import math
import os
import random
import threading
import time

# Baseline of the 12 drives (single source of truth for this MOD).
# A persona can override individual values via PERSONA_BASE_<KEY> if desired.
_FALLBACK_BASE = {
    "joy": 35, "anger": 5, "worry": 12, "yearning": 20, "sorrow": 5,
    "fear": 5, "surprise": 10, "appetite": 25, "affection": 40,
    "possessiveness": 18, "curiosity": 25, "dominance": 15,
}
BASE = dict(_FALLBACK_BASE)
for _k in list(BASE):
    try:
        _v = os.environ.get("PERSONA_BASE_" + _k.upper())
        if _v is not None:
            _n = int(_v)
            if 0 <= _n <= 100:
                BASE[_k] = _n
    except Exception:
        pass
KEYS = list(BASE.keys())


def enabled():
    return os.environ.get("PERSONA_MOOD_FIELD", "1") != "0"


def drift_enabled():
    return os.environ.get("PERSONA_DRIFT", "0") == "1"


def _env_float(name, default):
    try:
        return float(os.environ.get(name, str(default)))
    except (ValueError, TypeError):
        return default


# 12 drives -> 6 hormones: each drive used exactly once (12 = 6 x 2).
HORMONE_PAIRS = [
    ("dopamine",   "joy",             0.75, "curiosity",       0.45, "joy + curiosity -> reward / exploration"),
    ("cortisol",   "fear",            0.75, "worry",           0.75, "fear + worry -> stress / vigilance"),
    ("adrenaline", "anger",           0.85, "surprise",        0.60, "anger + surprise -> fast arousal"),
    ("oxytocin",   "yearning",        0.75, "sorrow",          0.45, "yearning + sorrow -> attachment"),
    ("serotonin",  "appetite",        0.75, "joy",             0.35, "appetite + joy -> contentment"),
    ("endorphin",  "possessiveness",  0.40, "affection",       0.75, "possessive + affection -> clingy bliss"),
]

W_HORMONE = {
    "valence":   {"dopamine": 0.8, "oxytocin": 0.7, "endorphin": 0.8,
                  "serotonin": 0.6, "cortisol": -0.9, "adrenaline": -0.15},
    "arousal":   {"adrenaline": 0.9, "cortisol": 0.6, "dopamine": 0.6,
                  "serotonin": -0.4, "oxytocin": -0.2, "endorphin": -0.1},
    "dominance": {"serotonin": 0.8, "dopamine": 0.4, "adrenaline": 0.4,
                  "oxytocin": -0.5, "cortisol": -0.5, "endorphin": 0.0},
}
VALENCE_SORROW_PENALTY = 0.55
VALENCE_ANGER_PENALTY = 0.30
PAD_SCALE = 0.6

MODE_CFG = {
    "affection_base":   _env_float("PERSONA_MF_AFF_BASE", 6.0),
    "grump_base":       _env_float("PERSONA_MF_GRUMP_BASE", 6.0),
    "grump_vs_joy":     _env_float("PERSONA_MF_GRUMP_VS_JOY", 0.55),
    "sorrow_ao":        _env_float("PERSONA_MF_SORROW_AO", 8.0),
    "sorrow_sulk":      _env_float("PERSONA_MF_SORROW_SULK", 9.0),
    "anger_sulk":       _env_float("PERSONA_MF_ANGER_SULK", 8.0),
    "anger_pout":       _env_float("PERSONA_MF_ANGER_POUT", 10.0),
    "sorrow_pout":      _env_float("PERSONA_MF_SORROW_POUT", 4.0),
    "sweet":            _env_float("PERSONA_MF_SWEET", 10.0),
    "yearn":            _env_float("PERSONA_MF_YEARN", 10.0),
    "yearn_sorrow_max": _env_float("PERSONA_MF_YEARN_SORROW_MAX", 7.0),
    "worry_high":       _env_float("PERSONA_MF_WORRY_HIGH", 11.0),
    "joy":              _env_float("PERSONA_MF_JOY", 10.0),
    "curious":          _env_float("PERSONA_MF_CURIOUS", 10.0),
    "worry_low":        _env_float("PERSONA_MF_WORRY_LOW", 10.0),
    "appetite":     _env_float("PERSONA_MF_APPETITE", 12.0),
    "dominance":    _env_float("PERSONA_MF_DOMINANCE", 10.0),
}

# Implicit felt: describes an impulse/sensation, never a score or emoji, TTS-safe.
FELT = {
    "傲娇": "胸口有点发紧，明明想靠近，嘴上却先绷着，话会先硬后软",
    "委屈": "喉咙有点发紧，话到嘴边会卡一下，声音发闷",
    "赌气": "憋着一口气，故意把话说得短短的，其实在等人哄",
    "开心": "心里像有小鼓在敲，话止不住往外冒，尾音都是上扬的",
    "好奇": "脑子里念头一个接一个，追着对方想问个明白",
    "思念": "心里空落落的，总想起对方，话里带点软软的牵挂",
    "甜黏": "胸口发暖，声音不自觉放软，想挨近一点",
    "忧心": "心往下沉，说话放轻了，总惦记着那件糟心事",
    "馋嘴": "脑子里总飘着好吃的，说话忍不住往吃的上绕",
    "使坏": "有点想逗对方，话到嘴边先拐了个弯",
    "平静": "",
}
TONE = {
    "傲娇": "嘴硬心软", "委屈": "低落简短", "赌气": "别扭简短", "开心": "雀跃",
    "好奇": "追问", "思念": "软软的牵挂", "甜黏": "亲昵放软", "忧心": "放轻",
    "馋嘴": "念叨", "使坏": "俏皮使坏", "平静": "",
}

DRIFT_SIGMA = _env_float("PERSONA_MF_DRIFT_SIGMA", 2.2)
DRIFT_THETA = _env_float("PERSONA_MF_DRIFT_THETA", 0.06)
DRIFT_MAX_STEP = _env_float("PERSONA_MF_DRIFT_STEP", 4.0)
DRIFT_STEP_MIN = _env_float("PERSONA_MF_DRIFT_STEP_MIN", 12.0)
DRIFT_RESET_DELTA = _env_float("PERSONA_MF_DRIFT_RESET", 15.0)
_drift_rng = random.Random()
_drift_lock = threading.Lock()
_drift_acc = {"values": None, "ts": 0.0}
_now = time.time


def set_drift_seed(seed):
    """Test hook: fix RNG seed for reproducible drift."""
    global _drift_rng
    with _drift_lock:
        _drift_rng = random.Random(seed)


def activation(value, key):
    """Positive activation relative to baseline, 0..1."""
    b = BASE.get(key)
    if b is None:
        return 0.0
    span = 100.0 - b
    if span <= 0:
        return 0.0
    try:
        return max(0.0, min(1.0, (float(value) - b) / span))
    except (TypeError, ValueError):
        return 0.0


def _clean_values(values):
    """Tolerance: keep known keys, valid numbers, fill missing with baseline."""
    out = {}
    src = values if isinstance(values, dict) else {}
    for k in KEYS:
        try:
            out[k] = max(0, min(100, int(round(float(src.get(k, BASE[k]))))))
        except (TypeError, ValueError):
            out[k] = BASE[k]
    return out


def derive_hormones(values):
    """12 drives -> 6 hormone concentrations (0..1). Pure function."""
    vals = _clean_values(values)
    out = {}
    for name, kA, wA, kB, wB, _note in HORMONE_PAIRS:
        h = wA * activation(vals[kA], kA) + wB * activation(vals[kB], kB)
        out[name] = round(max(0.0, min(1.0, h)), 3)
    return out


def derive_pad(hormones, values):
    """6 hormones -> PAD; sorrow/anger subtract from valence."""
    raw_by_axis = {}
    for axis, weights in W_HORMONE.items():
        raw_by_axis[axis] = PAD_SCALE * sum(
            weights.get(k, 0.0) * h for k, h in hormones.items())
    vals = _clean_values(values)
    raw_by_axis["valence"] -= VALENCE_SORROW_PENALTY * activation(vals["sorrow"], "sorrow")
    raw_by_axis["valence"] -= VALENCE_ANGER_PENALTY * activation(vals["anger"], "anger")
    return {axis: round(math.tanh(raw), 3) for axis, raw in raw_by_axis.items()}


def detect_mode(dev):
    """Compound mode from dev = {key: value - baseline}. Priority order matters."""
    c = MODE_CFG
    _grump = max(dev.get("possessiveness", 0), dev.get("anger", 0))
    if ((dev.get("affection", 0) >= c["affection_base"] or dev.get("yearning", 0) >= c["affection_base"])
            and _grump >= 6 and _grump >= dev.get("joy", 0) * c["grump_vs_joy"]
            and dev.get("sorrow", 0) < c["sorrow_ao"]):
        return "傲娇"
    if dev.get("sorrow", 0) >= c["sorrow_sulk"] and dev.get("anger", 0) < c["anger_sulk"]:
        return "委屈"
    if dev.get("anger", 0) >= c["anger_pout"] and dev.get("sorrow", 0) >= c["sorrow_pout"]:
        return "赌气"
    if dev.get("affection", 0) >= c["sweet"] and dev.get("affection", 0) >= dev.get("joy", 0):
        return "甜黏"
    if dev.get("worry", 0) >= c["worry_high"] and dev.get("worry", 0) >= dev.get("yearning", 0):
        return "忧心"
    if (dev.get("yearning", 0) >= c["yearn"] and dev.get("yearning", 0) >= dev.get("joy", 0)
            and dev.get("sorrow", 0) < c["yearn_sorrow_max"]):
        return "思念"
    if dev.get("joy", 0) >= c["joy"]:
        return "开心"
    if dev.get("curiosity", 0) >= c["curious"] or dev.get("surprise", 0) >= c["curious"]:
        return "好奇"
    if dev.get("worry", 0) >= c["worry_low"]:
        return "忧心"
    if dev.get("appetite", 0) >= c["appetite"]:
        return "馋嘴"
    if dev.get("dominance", 0) >= c["dominance"]:
        return "使坏"
    return "平静"


def _drift_step_once(vals):
    """One bounded OU random-walk step."""
    out = dict(vals)
    for k in KEYS:
        base, cur = BASE[k], float(vals[k])
        pull = DRIFT_THETA * (base - cur)
        step = max(-DRIFT_MAX_STEP, min(DRIFT_MAX_STEP, pull + _drift_rng.gauss(0, DRIFT_SIGMA)))
        out[k] = int(round(max(0, min(100, cur + step))))
    return out


def drift_values(values):
    """Intrinsic drift (process-local accumulator). Never writes files."""
    src = _clean_values(values)
    if not drift_enabled():
        return src
    try:
        now = _now()
        with _drift_lock:
            acc = _drift_acc["values"]
            if acc is not None:
                max_diff = max(abs(src[k] - acc[k]) for k in KEYS)
                if max_diff > DRIFT_RESET_DELTA:
                    acc = None
            if acc is None:
                _drift_acc["values"] = dict(src)
                _drift_acc["ts"] = now
                return src
            elapsed_min = (now - _drift_acc["ts"]) / 60.0
            steps = int(elapsed_min // DRIFT_STEP_MIN)
            if steps <= 0:
                return dict(acc)
            steps = min(steps, 6)
            cur = dict(acc)
            for _ in range(steps):
                cur = _drift_step_once(cur)
            _drift_acc["values"] = cur
            _drift_acc["ts"] = now
            return cur
    except Exception:
        return src


def reset_drift_acc():
    with _drift_lock:
        _drift_acc["values"] = None
        _drift_acc["ts"] = 0.0


def derive(values, use_drift=None):
    """Main entry: 12 drives -> full derived dict. Exception-safe, never raises."""
    if not enabled():
        return {}
    try:
        if use_drift is None:
            use_drift = drift_enabled()
        if use_drift:
            values = drift_values(values)
        vals = _clean_values(values)
        dev = {k: vals[k] - BASE[k] for k in KEYS}
        hormones = derive_hormones(vals)
        pad = derive_pad(hormones, vals)
        mode = detect_mode(dev)
        arousal = max(0.0, pad["arousal"])
        temp = round(max(0.5, min(1.1, 0.7 + 0.35 * arousal)), 2)
        top_p = round(max(0.85, min(0.98, 0.9 + 0.08 * arousal)), 2)
        return {
            "hormones": hormones, "pad": pad, "mode": mode,
            "note": TONE.get(mode, ""), "felt": FELT.get(mode, ""),
            "temp": temp, "top_p": top_p, "dev": dev, "values": vals,
        }
    except Exception:
        return {}


def felt_segment(values):
    """Convenience: only the implicit felt sentence (empty = nothing to inject)."""
    r = derive(values, use_drift=False)
    return r.get("felt", "") if r else ""


def status():
    return {
        "enabled": enabled(), "drift_enabled": drift_enabled(),
        "hormone_pairs": len(HORMONE_PAIRS), "modes": len(FELT),
        "drift_sigma": DRIFT_SIGMA, "drift_theta": DRIFT_THETA,
        "baseline_source": "self-contained",
    }


if __name__ == "__main__":
    # Self-check: classify a few typical states, no upstream needed.
    tests = [
        ("calm", {}, "平静"),
        ("joy", {"joy": 90, "affection": 60}, "开心"),
        ("sulky", {"sorrow": 90, "anger": 10}, "委屈"),
        ("tsundere", {"affection": 80, "possessiveness": 70, "joy": 20}, "傲娇"),
    ]
    for name, vals, want in tests:
        got = derive(vals, use_drift=False)
        mode = got.get("mode", "?")
        assert mode == want, "%s: want %s got %s" % (name, want, mode)
        print("  %-10s -> %s (pad=%s)" % (name, mode, got["pad"]))
    print("MOOD FIELD SELF-CHECK OK")
