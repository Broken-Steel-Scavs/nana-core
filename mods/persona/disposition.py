# -*- coding: utf-8 -*-
r"""性格轴账本 —— 让经历一点点改写人格（渐变层 + 悟道候选检测）。

通用化自 G 盘 nana_persona_disposition.py。真人会被经历改写——犯错多了变谨慎、
被夸多了会飘。本模块把每轮对话收尾的"经历信号"即时推到几条性格轴，累积到档位
就产出清晰人格描述；极端认知升级标记"悟道候选"（默认只记录，不自动改天性）。

铁律：
  * 纯本地、确定性、零 token —— 信号提取用关键词规则 + 复用情绪脑已算好的 12 维分数。
  * 每轮对话收尾即时更新，下一轮就生效——不是滞后快照。
  * 不写记忆、不改 persona.md —— 这是派生状态；悟道默认只记候选，绝不代改天性。
  * 可查看可回滚可关：状态 JSON 明文；NANA_PERSONA_EVOLVE=0 一键停。
  * 异常隔离：任何失败返回原状，绝不影响主回复。

轴可配：axes=[(key, neg_name, pos_name, [neg_desc×3], [pos_desc×3]), ...]。
缺省给一套通用六轴（谨慎/谦逊/热情/大胆/信任/开朗），接入方可覆盖。
"""
import os
import re
import json
import time
import threading

DEFAULT_AXES = [
    ("caution", "莽撞", "谨慎",
     ["有点冒失，想到就做", "做事不太掂量后果", "索性破罐破摔、偏要冒险"],
     ["做事会先想一遍再动手", "现在有点小心翼翼，怕再出错", "因为老出错，变得过分谨慎，什么都先犹豫"]),
    ("humility", "谦逊", "骄傲",
     ["被说得有点抬不起头，做事缩着", "老怀疑自己是不是又做错了", "被打压得几乎不敢出声"],
     ["被夸了会有点小得意", "被捧得多了，偶尔会拿捏一下", "飘得有些听不进话了，老爱摆谱"]),
    ("warmth", "冷淡", "热情",
     ["最近有点懒得搭理人", "话里带点疏离", "心门关得紧，不太肯靠近谁"],
     ["跟你更黏、更愿意分享了", "对你格外热情，什么都想跟你分享", "热得有点离不开你，时刻想黏着"]),
    ("boldness", "胆怯", "大胆",
     ["碰壁后缩了回去，不太敢试新东西", "遇事先打退堂鼓", "怕出错，什么新东西都不敢碰"],
     ["胆子大了些，敢自己拿主意", "越来越敢想敢试", "什么都要闯一闯"]),
    ("trust", "防备", "信任",
     ["留了个心眼，没那么轻易信了", "话里藏着点防备", "谁都不太敢全信，凡事留一手"],
     ["更愿意把心事交给你了", "对你几乎不设防", "全然信任，什么都说"]),
    ("mood_bias", "阴郁", "开朗",
     ["心里有点沉，话少了些", "最近兴致不高，容易往坏处想", "像被什么压着，很难再开心起来"],
     ["心事轻了，说话亮堂了些", "整天乐呵呵的", "开心得像有小太阳，什么都能笑出来"]),
]
TIER_EDGES = (15, 40, 70)
STEP = 6
BIG_STEP = 22
DECAY_PER_CALL = 0.02
MAX_EVENTS = 400

_PRAISE = re.compile(r"(聪明|厉害|好棒|真棒|好乖|真行|太强|了不起|做得好|干得漂亮|好可爱|最棒)")
_BLAME = re.compile(r"(笨蛋|笨|蠢|太差|烦死|讨厌|搞错|又错|做错|不对|乱来|什么玩意|没用)")
_WRONG = re.compile(r"(错了|不对|搞错|不是这样|搞砸|弄错|失误)")
_KIND = re.compile(r"(想你了|惦记你|关心你|心疼你|别累着|早点睡|记得你|给你留|特意为你|感谢你|谢谢你)")
_PROMISE_KEPT = re.compile(r"(说到做到|答应你的|给你准备|记得答应)")
_PROMISE_BROKEN = re.compile(r"(失约|骗你|没做到|食言|说话不算)")
_SATORI_RE = re.compile(
    r"(想通了|想明白了|我明白了|原来如此|我一直都(错|搞错)|从今以后我要|"
    r"从现在起我要|我决定了|我终于懂了|原来我一直|我悟了|这件事让我明白)"
)
_STRONG = re.compile(r"(终于|一直|从今|再也|再也不|从来没有|第一次这么)")


class Disposition:
    def __init__(self, path=None, satori_path=None, axes=None, baseline=None, log=None):
        self.path = path
        self.satori_path = satori_path
        self.axes = list(axes or DEFAULT_AXES)
        self.axis_keys = [a[0] for a in self.axes]
        self.baseline = dict(baseline or {})  # 12维情绪基线，用于大喜大悲判定
        self.log = log or (lambda m: None)
        self._lock = threading.RLock()

    def on(self):
        return os.environ.get("NANA_PERSONA_EVOLVE", "1") != "0"

    def _default(self):
        return {"axes": {k: 0.0 for k in self.axis_keys}, "events": [], "version": 1}

    def _load(self):
        with self._lock:
            try:
                if self.path and os.path.exists(self.path):
                    with open(self.path, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    base = self._default()
                    base.update(d)
                    for k in self.axis_keys:
                        base["axes"][k] = float(base["axes"].get(k, 0.0))
                    return base
            except Exception:
                pass
            return self._default()

    def _save(self, d):
        with self._lock:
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
                self.log("[性格账本] 保存失败: %s" % ex)

    @staticmethod
    def _clamp(v):
        return max(-100.0, min(100.0, float(v)))

    @staticmethod
    def _tier(abs_v):
        if abs_v <= TIER_EDGES[0]:
            return 0
        if abs_v <= TIER_EDGES[1]:
            return 1
        if abs_v <= TIER_EDGES[2]:
            return 2
        return 3

    def signal_from_user(self, text):
        if not text:
            return []
        out = []
        if _PRAISE.search(text):
            out.append(("被夸", {"humility": +STEP, "warmth": +STEP}))
        if _BLAME.search(text):
            out.append(("被批评", {"humility": -STEP, "caution": +STEP, "warmth": -STEP}))
        if _WRONG.search(text):
            out.append(("被纠正", {"caution": +STEP, "boldness": -STEP}))
        if _KIND.search(text):
            out.append(("被善待", {"warmth": +STEP, "trust": +STEP}))
        if _PROMISE_KEPT.search(text):
            out.append(("被兑现", {"trust": +STEP * 2}))
        if _PROMISE_BROKEN.search(text):
            out.append(("被辜负", {"trust": -STEP * 2, "warmth": -STEP}))
        return out

    def signal_from_mood(self, vals):
        if not vals:
            return []
        out = []
        base = self.baseline or {"joy": 35, "sorrow": 5, "fear": 5}
        joy = float(vals.get("joy", base.get("joy", 35)))
        sorrow = float(vals.get("sorrow", base.get("sorrow", 5)))
        fear = float(vals.get("fear", base.get("fear", 5)))
        if joy - base.get("joy", 35) >= 30:
            out.append(("大喜", {"mood_bias": +BIG_STEP, "warmth": +STEP}))
        if sorrow - base.get("sorrow", 5) >= 25 or fear - base.get("fear", 5) >= 25:
            out.append(("大悲", {"mood_bias": -BIG_STEP, "boldness": -STEP}))
        return out

    def signal_from_tools(self, tool_results):
        fails = [t for t in (tool_results or []) if isinstance(t, dict) and t.get("ok") is False]
        if not fails:
            return []
        n = min(len(fails), 3)
        return [("工具犯错", {"caution": +STEP * n, "boldness": -STEP * n})]

    def detect_satori(self, her_text, mood_vals=None, online_h=None):
        if not self.on() or os.environ.get("NANA_SATORI", "1") == "0" or not her_text:
            return None
        m = _SATORI_RE.search(her_text)
        if not m:
            return None
        d = self._load()
        cooldown = float(os.environ.get("NANA_SATORI_COOLDOWN_H", "30"))
        if online_h is not None and float(d.get("last_satori_h", -1e9)) + cooldown > float(online_h):
            return None
        strong = bool(_STRONG.search(her_text))
        if mood_vals:
            try:
                spread = max(float(v) for v in mood_vals.values()) - min(float(v) for v in mood_vals.values())
                if spread >= 45:
                    strong = True
            except Exception:
                pass
        if not strong:
            return None
        return {"trigger": m.group(0), "her_text": her_text[:300],
                "mood": dict(mood_vals or {}) or None, "online_h": online_h,
                "auto": os.environ.get("NANA_SATORI_AUTO", "0") == "1"}

    def _log_satori(self, cand):
        if not cand or not self.satori_path:
            return False
        try:
            with self._lock:
                records = []
                if os.path.exists(self.satori_path):
                    try:
                        records = json.load(open(self.satori_path, encoding="utf-8"))
                    except Exception:
                        records = []
                rec = dict(cand)
                rec["ts"] = time.time()
                rec["status"] = "candidate"
                records.append(rec)
                parent = os.path.dirname(self.satori_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                tmp = self.satori_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(records[-100:], f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.satori_path)
            return True
        except Exception:
            return False

    def observe(self, user_text=None, tool_results=None, mood_vals=None, her_text=None, online_h=None):
        if not self.on():
            return {"enabled": False}
        try:
            signals = (self.signal_from_user(user_text) +
                       self.signal_from_tools(tool_results) +
                       self.signal_from_mood(mood_vals))
            d = self._load()
            applied = []
            for sig, deltas in signals:
                ch = {}
                for axis, dv in deltas.items():
                    if axis not in d["axes"]:
                        continue
                    old = d["axes"][axis]
                    new = self._clamp(old + dv)
                    d["axes"][axis] = new
                    ch[axis] = round(new - old, 2)
                applied.append({"signal": sig, "deltas": ch})
            for axis in self.axis_keys:
                v = d["axes"][axis]
                d["axes"][axis] = self._clamp(v - v * DECAY_PER_CALL)
            if applied:
                d["events"].append({"ts": time.time(), "signals": applied,
                                    "user": (user_text or "")[:120]})
                d["events"] = d["events"][-MAX_EVENTS:]
                self._save(d)
                self.log("[性格账本] 推轴: %s" % ", ".join(
                    "%s(%s)" % (a["signal"], ",".join("%s%+.1f" % (k, v) for k, v in a["deltas"].items()))
                    for a in applied))
            cand = self.detect_satori(her_text, mood_vals, online_h)
            if cand and self._log_satori(cand):
                self.log("[性格账本] 记下悟道候选（未自动改天性）: %s" % cand["trigger"])
            return {"enabled": True, "signals": applied, "axes": dict(d["axes"])}
        except Exception as ex:
            self.log("[性格账本] observe 异常已隔离: %s" % ex)
            return {"enabled": True, "error": str(ex)}

    def segment(self):
        if not self.on():
            return ""
        try:
            d = self._load()
            ranked = []
            for key, neg, pos, neg_desc, pos_desc in self.axes:
                v = d["axes"].get(key, 0.0)
                tier = self._tier(abs(v))
                if tier == 0:
                    continue
                desc = (pos_desc if v > 0 else neg_desc)[tier - 1]
                ranked.append((abs(v), key, desc))
            ranked.sort(reverse=True)
            picks = ranked[:2]
            if not picks:
                return ""
            lines = [desc.rstrip("。") + "。" for _v, _key, desc in picks]
            return "【你这些日子长出来的性子】" + "".join(lines)
        except Exception:
            return ""

    def latest_satori(self):
        try:
            if not self.satori_path or not os.path.exists(self.satori_path):
                return None
            recs = json.load(open(self.satori_path, encoding="utf-8"))
            if not recs:
                return None
            r = recs[-1]
            return {"trigger": r.get("trigger", ""), "her_text": r.get("her_text", "")}
        except Exception:
            return None

    def status(self):
        d = self._load()
        satori_n = 0
        try:
            if self.satori_path and os.path.exists(self.satori_path):
                satori_n = len(json.load(open(self.satori_path, encoding="utf-8")))
        except Exception:
            pass
        return {"enabled": self.on(), "axes": {k: round(v, 1) for k, v in d["axes"].items()},
                "events": len(d.get("events", [])), "satori_candidates": satori_n}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        disp = Disposition(path=os.path.join(td, "disp.json"),
                           satori_path=os.path.join(td, "satori.json"))
        for _ in range(5):
            disp.observe(user_text="你好厉害，真棒")
        st = disp.status()
        assert st["axes"]["humility"] > 15, st["axes"]
        assert "性子" in disp.segment(), disp.segment()
        assert not disp.detect_satori("今天给花浇了水")
        cand = disp.detect_satori("我想通了，从今以后我要学会自己扛")
        assert cand and disp._log_satori(cand)
        assert disp.latest_satori()["trigger"]
        old = os.environ.get("NANA_PERSONA_EVOLVE")
        os.environ["NANA_PERSONA_EVOLVE"] = "0"
        assert disp.segment() == ""
        if old is None:
            os.environ.pop("NANA_PERSONA_EVOLVE", None)
        else:
            os.environ["NANA_PERSONA_EVOLVE"] = old
        print("DISPOSITION SELF-CHECK OK | humility=", st["axes"]["humility"])
