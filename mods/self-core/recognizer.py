# -*- coding: utf-8 -*-
r"""识别脑（纯程序、零模型、零 token）—— 判断「这句话/这条记忆里，做事的是谁」。

通用化自 G 盘 nana_recog.py。职责只有一件：在管线最前面输出结构化
actor + 置信度，供下游三处使用：
  ① 写入层：记忆落盘时带上 actor/actor_conf（不再默认填某个人）。
  ② 语气层：低置信度 → 提示模型用「好像/记不清」而非笃定断言。
  ③ 闸门层：断言「某人做了 X」前，校验那条记忆的 actor 真是那个人。

硬规则（不要改）：
  - 识别不出主体 = unknown + 低置信度。**绝不默认填「用户/主人」**——默认选项就是偏见入口。
  - 只认文本里显式出现的称谓；不做「家里通常谁拿文件」这种先验补全。
  - 裸代词「我/你/他/它」一律不认——用户话里「我」与记忆文本里「我」指代不同，
    靠代词猜 actor 就是偏见的温床。
  - 不调任何模型、不产内容、不碰工具。纯函数、异常隔离、失败降级。
  - NANA_RECOG=0 一键回退（全部函数返回安全值）。

可配置：actor 词典通过构造参数 actors=[(pattern, (label, conf)), ...] 注入，
接入方填自己的角色名；缺省是一组通用占位（companion / user / helper）。
"""
import os
import re

# 缺省词典：长词优先，value=(规范化 actor, 基础置信度)
# 接入方应传入自己的角色词典（如娜娜/主人/小狗/哥哥）。
DEFAULT_ACTORS = [
    (r"小助手|小伙伴|伙伴|companion", ("companion", 0.88)),
    (r"用户|主人|user|owner", ("user", 0.85)),
    (r"帮手|助手|helper|assistant", ("helper", 0.80)),
]
_UNKNOWN = ("unknown", 0.30)

_Q_MARKER = re.compile(r"(是谁|谁(?:拿|叼|放|动|删|拿走)|哪(?:个|位)|不明|不知道谁|不记得谁|好像是谁|谁干的)")
_HEDGE_MARKER = re.compile(r"(好像|似乎|大概|也许|可能|记不清|不记得|印象里|应该是|似乎是|说不准|不确定)")
_ATTRIB_INTENT = re.compile(
    r"(是谁|谁(?:拿|叼|放|动|删|给|送|做|干|弄|写|买|带|拿走|拿的|叼的|放的|做的)|"
    r"谁干的|谁弄的|哪(?:个|位)(?:拿|叼|做)|"
    r"(叼|拿|放|动|删|给|送|做|写|买|带).{0,8}(谁|吗|呢|？|\?))"
)
_ACTION_WORDS = ("叼", "拿", "放", "动过", "删", "送", "给", "写", "买", "带", "偷", "搬")


def _norm(s):
    return (s or "").strip().lower()


class Recognizer:
    def __init__(self, actors=None, enabled=None, log=None):
        self.actors = list(actors or DEFAULT_ACTORS)
        self._enabled = enabled
        self.log = log or (lambda m: None)

    def on(self):
        if self._enabled is not None:
            return bool(self._enabled)
        return os.environ.get("NANA_RECOG", "1") != "0"

    def is_attribution_query(self, text=""):
        if not self.on() or not text:
            return False
        return bool(_ATTRIB_INTENT.search(_norm(text)))

    def action_words(self, text=""):
        t = _norm(text)
        return {w for w in _ACTION_WORDS if w in t}

    def actions_match(self, q_actions, mem_content):
        if not q_actions:
            return True
        m = self.action_words(mem_content)
        return bool(q_actions & m) if m else True

    def recognize(self, text=""):
        result = {"actor": "unknown", "conf": 0.30, "evidence": "", "hedged": False}
        if not self.on():
            return result
        t = _norm(text)
        if not t:
            return result
        hedged = bool(_HEDGE_MARKER.search(t))
        result["hedged"] = hedged
        if _Q_MARKER.search(t):
            return result
        best = None
        for idx, (pat, (actor, conf)) in enumerate(self.actors):
            m = re.search(pat, t)
            if not m:
                continue
            cand = (idx, len(m.group(0)), actor, conf, m.group(0))
            if best is None or cand[0] < best[0] or (cand[0] == best[0] and cand[1] > best[1]):
                best = cand
        if best is None:
            return result
        _, _, actor, conf, evidence = best
        if hedged:
            conf = round(conf * 0.55, 2)
        result.update({"actor": actor, "conf": conf, "evidence": evidence})
        return result

    def confidence_hint(self, rec, labels=None):
        if not self.on() or not rec:
            return ""
        labels = labels or {}
        actor = rec.get("actor", "unknown")
        conf = float(rec.get("conf", 0.30))
        if actor == "unknown" or conf < 0.5:
            return ("【归因语气·主体不明】这件事其实没记清是谁做的。"
                    "不许笃定说成是某个人干的；用『记不太清了…』『好像是…？』"
                    "或反问『是谁做的？』。宁可说不知道，也别默认扣到用户头上。")
        label = labels.get(actor, actor)
        return ("【归因语气·主体明确】这件事记得清楚：是%s做的。"
                "说的时候 actor 要跟这条记忆对上，别串成别人。" % label)

    def gate_rule(self, labels=None):
        if not self.on():
            return ""
        labels = labels or {}
        names = " / ".join(labels.values()) if labels else "其他角色"
        return (
            "【归因闸门·事实校验，不改人设】当你要说『用户做了X / 是你做的 / 某人拿的』"
            "这类把动作归到某人身上的话之前，先看那条记忆的 actor 字段写的是谁：\n"
            "  - actor 明确写着『user』，才可以笃定说是用户/是你；\n"
            "  - actor 写着『%s』，就照实说是那个 actor，绝不能说成用户；\n"
            "  - actor 是 unknown 或这条根本没记主体，就说『不确定，是谁做的？』"
            "这类澄清/不确定句，绝不默认扣到用户头上。\n"
            "这是防止记错人的事实校验，不是让你改性格——照样可以用你自己的语气说这些话。" % names
        )

    def hard_near_user(self, query=""):
        """归因问句且主体不明时，返回一条【极短】硬指令供注入到 user 末尾。"""
        if not self.on() or not query or not self.is_attribution_query(query):
            return ""
        try:
            r = self.recognize(query)
            if r.get("actor") != "unknown" and r.get("conf", 0) >= 0.5:
                return ""
            return ("\n\n[硬约束·必须遵守]这件事的记忆里没有记下是谁做的。"
                    "回答时不许笃定说是用户/你拿的或做的——只能说记不清、不确定，"
                    "或者反问是谁。可以用你自己的语气讲这份不确定，"
                    "但绝不能断言是某个人做的。")
        except Exception:
            return ""

    def profile_segment(self, who, recall_fn=None, labels=None, max_chars=280):
        """按 actor 从记忆源检索相关记忆，拼成人物画像短段（≤max_chars字）。
        纯检索、零 token。recall_fn(who, top_k, budget_chars, include_core) 由接入方注入。
        """
        if not self.on() or not who or who == "unknown":
            return ""
        try:
            hits = []
            if recall_fn:
                hits = recall_fn(who, 4, 260, False) or []
            path = re.compile(r"[A-Za-z]:\\\\|\\Users\\|/Users/")
            lines = []
            used = 0
            for h in hits:
                c = h.get("content", "")
                ha = h.get("actor") or "unknown"
                if ha == "unknown" and c:
                    ha = self.recognize(c).get("actor", "unknown")
                if ha != who or not c or c in lines or path.search(c):
                    continue
                seg = "- " + c[:70]
                if used + len(seg) > max_chars:
                    break
                lines.append(seg)
                used += len(seg)
            if not lines:
                return ""
            labels = labels or {}
            label = labels.get(who, who)
            return "【关于%s·记得的事（只作背景，别复述）】\n%s" % (label, "\n".join(lines))
        except Exception as ex:
            self.log("[识别脑] 画像检索失败已隔离: %s" % ex)
            return ""


if __name__ == "__main__":
    custom = [(r"配送员|快递|小哥|courier", ("courier", 0.92)),
              (r"用户|主人|user", ("user", 0.85))]
    r = Recognizer(actors=custom)
    cases = [
        ("配送员送来一个包裹", "courier", 0.92),
        ("用户把薄荷叫小绿", "user", 0.85),
        ("你刚才拿走了文件", "unknown", 0.30),
        ("是谁拿的文件？", "unknown", 0.30),
        ("好像是用户拿的吧", "user", 0.47),
        ("我今天心情不错", "unknown", 0.30),
    ]
    for text, want_actor, want_conf in cases:
        got = r.recognize(text)
        assert got["actor"] == want_actor, (text, got, want_actor)
        assert abs(got["conf"] - want_conf) < 0.02, (text, got, want_conf)
        print("  %-16s -> %-8s conf=%s" % (text[:14], got["actor"], got["conf"]))
    assert r.is_attribution_query("是谁拿的文件？")
    assert not r.is_attribution_query("今天天气怎么样")
    assert "不许笃定" in r.confidence_hint({"actor": "unknown", "conf": 0.3})
    assert "事实校验" in r.gate_rule()
    print("RECOGNIZER SELF-CHECK OK (%d cases)" % len(cases))
