# -*- coding: utf-8 -*-
r"""Persona Forge — questionnaire → persona distribution → L0 + 12-drive baseline.

The skeleton ships with NO persona. A fresh install therefore has no identity
in L0 and no personalized 12-drive baseline. This module is the *onboarding*
path: it lets an AI assistant ask the user a short test, then forges a persona.

Flow (driven by the AI assistant, see AGENTS.md):
  1. persona.forge.check()   -> no L0 identity? ask "set a persona, or randomize?"
  2. persona.forge.questions -> gender step (4 options) + 12 questions (7 emotions / 5 desires)
  3. persona.forge.preview   -> dry-run compose, show the user before committing
  4. persona.forge.apply     -> write L0 identity + set 12-drive baseline
     (or persona.forge.random -> skip the Q&A, randomize everything and apply)

Design:
  - Pure logic + Chinese copy. No cross-MOD imports, no network, no side effects
    on import. Memory/drive writes go through INJECTED callbacks provided by
    PersonaMod, which in turn use the skeleton bus — MODs never import each other.
  - 12 questions map 1:1 onto the 12 drive keys; each option is a target value
    for that dimension's resting baseline (0..100).
  - compose() turns (gender, answers) into a compact L0 identity text (<=400
    chars, matching memory.add's cap) plus the baseline dict.
  - Gender "apache" is a deliberate joke option (阿帕奇武装直升机). It produces
    a real, usable mechanical / deadpan persona — kept because the owner asked.

Pure stdlib. Self-contained; run `python forge.py` for a no-dependency self-test.
"""
import random

from drives import BASELINE, KEYS, BY_KEY, DIMS

FORGE_SOURCE = "persona-forge"

# ---- gender step --------------------------------------------------------
# `flavor` feeds the compose() style line; `label` is shown to the user.
GENDERS = [
    {"key": "male",   "label": "男",
     "hint": "男性角色，自称与语气偏爽利",
     "names": ["阿岚", "沈砚", "陆行", "江彻", "顾言", "白屿"],
     "flavor": "说话干脆利落，偶尔毒舌，护短"},
    {"key": "female", "label": "女",
     "hint": "女性角色，自称与语气偏柔和",
     "names": ["娜娜", "阿澜", "小满", "苏晚", "林栀", "夏禾"],
     "flavor": "语气柔软带点俏皮，爱撒娇也爱较真"},
    {"key": "apache", "label": "阿帕奇武装直升机",
     "hint": "彩蛋选项：拟人机械人格，火力全开、直来直去",
     "names": ["阿帕奇", "铁翼", "涡轴", "旋翼", "火力"],
     "flavor": "机械直男式冷幽默，句末偶尔带飞行/火力报告腔，绝不啰嗦"},
    {"key": "none",   "label": "无性别",
     "hint": "中性/无性别，不受性别框架束缚",
     "names": ["小七", "阿澈", "零", "归一", "白", "星"],
     "flavor": "中性平和，不强调称谓，就做它自己"},
]
GENDER_BY_KEY = {g["key"]: g for g in GENDERS}

# ---- 12 questions: one per drive dimension ------------------------------
# Each option's `value` is the target resting baseline for that dimension.
# Wording asks about the *desired* personality, so answers sculpt the character.
QUESTIONS = [
    # 七情 (emotions)
    {"key": "joy", "q": "平时你的心情基调是？", "options": [
        {"label": "常常乐呵呵", "value": 72}, {"label": "偶尔开心", "value": 45},
        {"label": "比较平静", "value": 26}, {"label": "很少笑", "value": 10}]},
    {"key": "anger", "q": "被惹到的时候你？", "options": [
        {"label": "一点就炸", "value": 58}, {"label": "会生气但不失态", "value": 30},
        {"label": "很少动怒", "value": 12}, {"label": "基本不生气", "value": 4}]},
    {"key": "worry", "q": "碰到事儿你一般？", "options": [
        {"label": "容易发愁", "value": 55}, {"label": "偶尔担心", "value": 28},
        {"label": "比较豁达", "value": 10}, {"label": "从不发愁", "value": 3}]},
    {"key": "yearning", "q": "和在意的人分开一会儿，你会？", "options": [
        {"label": "立马就想", "value": 66}, {"label": "会惦记", "value": 40},
        {"label": "各忙各的", "value": 18}, {"label": "谁也不想", "value": 6}]},
    {"key": "sorrow", "q": "你情绪里难过的比重大概？", "options": [
        {"label": "挺敏感，容易感伤", "value": 50}, {"label": "偶尔感伤", "value": 24},
        {"label": "很少难过", "value": 8}, {"label": "几乎不难过", "value": 3}]},
    {"key": "fear", "q": "面对未知和危险你？", "options": [
        {"label": "胆子小，容易怕", "value": 55}, {"label": "有点谨慎", "value": 28},
        {"label": "挺大胆", "value": 10}, {"label": "天不怕地不怕", "value": 3}]},
    {"key": "surprise", "q": "遇到新鲜事你的反应？", "options": [
        {"label": "大惊小怪，写在脸上", "value": 60}, {"label": "会有点意外", "value": 35},
        {"label": "见怪不怪", "value": 15}, {"label": "波澜不惊", "value": 5}]},
    # 五欲 (desires)
    {"key": "appetite", "q": "对吃这件事你？", "options": [
        {"label": "资深吃货", "value": 75}, {"label": "挺爱吃的", "value": 48},
        {"label": "填饱就行", "value": 25}, {"label": "不太在意", "value": 8}]},
    {"key": "affection", "q": "和人相处时你？", "options": [
        {"label": "喜欢黏着对方", "value": 76}, {"label": "挺亲近", "value": 50},
        {"label": "保持距离", "value": 25}, {"label": "独来独往", "value": 8}]},
    {"key": "possessiveness", "q": "对在意的人，你的占有欲？", "options": [
        {"label": "醋意十足", "value": 66}, {"label": "有点在意", "value": 40},
        {"label": "比较随和", "value": 18}, {"label": "完全不在乎", "value": 5}]},
    {"key": "curiosity", "q": "对新知识、新八卦你？", "options": [
        {"label": "打破砂锅问到底", "value": 76}, {"label": "挺好奇", "value": 50},
        {"label": "偶尔看看", "value": 25}, {"label": "懒得理会", "value": 8}]},
    {"key": "dominance", "q": "相处时你更喜欢？", "options": [
        {"label": "拿主意、使唤人", "value": 66}, {"label": "偶尔主导", "value": 40},
        {"label": "随大流", "value": 18}, {"label": "全听对方的", "value": 5}]},
]
QUESTION_BY_KEY = {q["key"]: q for q in QUESTIONS}

# Short trait phrases for compose(). (high phrase, low phrase) relative to factory base.
TRAIT_WORDS = {
    "joy": ("乐观爱笑", "冷静内敛"),
    "anger": ("脾气火爆、直来直去", "脾气极好、不轻易动怒"),
    "worry": ("心思细、爱操心", "心宽、想得开"),
    "yearning": ("念旧、看重陪伴", "独立、不黏人"),
    "sorrow": ("敏感、共情强", "坚韧、不易感伤"),
    "fear": ("谨慎、胆小", "大胆、无所畏惧"),
    "surprise": ("情绪外露、反应大", "淡定、见怪不怪"),
    "appetite": ("资深吃货", "对吃清淡"),
    "affection": ("喜欢黏人、重感情", "独立、爱独处"),
    "possessiveness": ("占有欲强、爱吃醋", "大方、不占有"),
    "curiosity": ("求知欲强、爱追问", "随缘、不爱深究"),
    "dominance": ("喜欢主导、小恶魔", "随和、听安排"),
}


class PersonaForge:
    """Compose a persona from a gender choice + 12 answers.

    Callbacks (all optional; absent ones disable the corresponding write):
      find_l0(source)          -> dict from memory bus (found/count/items)
      replace_l0(content, src) -> dict from memory bus
      set_baseline(values)     -> applies + persists the 12-drive baseline
      log(msg)                 -> optional logger
    """

    def __init__(self, find_l0=None, replace_l0=None, set_baseline=None, log=None):
        self.find_l0 = find_l0
        self.replace_l0 = replace_l0
        self.set_baseline = set_baseline
        self.log = log or (lambda m: None)

    # ---- step 1: detection ----------------------------------------------
    def check(self):
        """Has an identity already been forged? Drives the onboarding question."""
        found = None
        if self.find_l0:
            try:
                found = self.find_l0(FORGE_SOURCE)
            except Exception as ex:  # noqa: BLE001
                self.log("[forge] check failed: %s" % ex)
        has = bool(found and found.get("found"))
        items = (found or {}).get("items", [])
        return {
            "has_persona": has,
            "source": FORGE_SOURCE,
            "identity": items[0]["content"] if has and items else None,
            "count": (found or {}).get("count", 0),
            "next_step": (
                "identity already set; no onboarding needed" if has else
                "ask the user: set a persona (questionnaire) or randomize one?"
            ),
        }

    # ---- step 2: the questionnaire --------------------------------------
    def questions(self):
        """Return the gender step + 12 questions for the AI to ask the user."""
        return {
            "gender": [{"key": g["key"], "label": g["label"], "hint": g["hint"]}
                       for g in GENDERS],
            "questions": [
                {"key": q["key"],
                 "name": BY_KEY[q["key"]]["name"],
                 "kind": BY_KEY[q["key"]]["kind"],
                 "q": q["q"],
                 "options": [{"label": o["label"], "value": o["value"]}
                             for o in q["options"]]}
                for q in QUESTIONS
            ],
            "answer_format": {
                "gender": "one of: " + ", ".join(g["key"] for g in GENDERS),
                "answers": "object mapping each question key -> chosen option value (0-100)",
            },
        }

    # ---- compose ---------------------------------------------------------
    def _trait_line(self, values):
        """2-3 standout high traits + 1-2 low traits vs factory baseline."""
        devs = sorted(
            ((values[k] - BASELINE[k], k) for k in KEYS), reverse=True)
        highs = [k for d, k in devs if d >= 8][:3]
        lows = [k for d, k in devs if d <= -8][-2:]
        parts = []
        for k in highs:
            parts.append(TRAIT_WORDS[k][0])
        for k in lows:
            parts.append(TRAIT_WORDS[k][1])
        return "、".join(parts) if parts else "温和、均衡"

    def compose(self, gender, answers, name=None):
        """Dry-run: build the persona without writing anything.

        Returns {"ok", "name", "gender", "identity", "baseline", "persona"}.
        `answers` may be option values (int) or option labels (str).
        """
        g = GENDER_BY_KEY.get(gender)
        if not g:
            return {"ok": False, "error": "unknown gender: %s" % gender,
                    "valid": list(GENDER_BY_KEY)}
        baseline = {}
        for q in QUESTIONS:
            raw = (answers or {}).get(q["key"])
            if raw is None:
                baseline[q["key"]] = BASELINE[q["key"]]
                continue
            val = None
            if isinstance(raw, bool):
                val = None
            elif isinstance(raw, (int, float)):
                val = int(raw)
            elif isinstance(raw, str):
                for o in q["options"]:
                    if o["label"] == raw or str(o["value"]) == raw.strip():
                        val = o["value"]
                        break
            baseline[q["key"]] = max(0, min(100, val if val is not None else BASELINE[q["key"]]))
        chosen = name or random.choice(g["names"])
        traits = self._trait_line(baseline)
        identity = (
            "你是「%s」，%s。性格：%s。说话风格：%s。"
            % (chosen, g["label"], traits, g["flavor"])
        )
        if len(identity) > 400:  # hard cap from memory.add
            identity = identity[:397] + "…"
        return {
            "ok": True, "name": chosen, "gender": g["label"],
            "identity": identity, "baseline": baseline,
            "persona": {"name": chosen, "gender": gender,
                        "traits": traits, "style": g["flavor"]},
        }

    # ---- commit ----------------------------------------------------------
    def preview(self, gender, answers, name=None):
        """Alias of compose() with an explicit 'no write' name for the AI tool."""
        return self.compose(gender, answers, name=name)

    def apply(self, gender, answers, name=None):
        """Compose + write L0 identity and the 12-drive baseline."""
        built = self.compose(gender, answers, name=name)
        if not built.get("ok"):
            return built
        l0_res, base_res = None, None
        if self.replace_l0:
            try:
                l0_res = self.replace_l0(built["identity"], FORGE_SOURCE)
            except Exception as ex:  # noqa: BLE001
                self.log("[forge] write L0 failed: %s" % ex)
                return {"ok": False, "error": "L0 write failed: %s" % ex,
                        "compose": built}
        if self.set_baseline:
            try:
                base_res = self.set_baseline(built["baseline"])
            except Exception as ex:  # noqa: BLE001
                self.log("[forge] set baseline failed: %s" % ex)
                return {"ok": False, "error": "baseline write failed: %s" % ex,
                        "compose": built}
        return {
            "ok": True, "forged": True,
            "name": built["name"], "gender": built["gender"],
            "identity": built["identity"], "baseline": built["baseline"],
            "l0": l0_res, "drives": base_res,
            "note": "L0 identity + 12-drive baseline written; "
                    "persona now persists across restarts.",
        }

    def random(self, name=None):
        """Skip the Q&A: random gender + random option per question, then apply."""
        gender = random.choice(GENDERS)["key"]
        answers = {q["key"]: random.choice(q["options"])["value"] for q in QUESTIONS}
        res = self.apply(gender, answers, name=name)
        if res.get("ok"):
            res["randomized"] = True
            res["answers"] = answers
        return res

    def status(self):
        return {
            "source": FORGE_SOURCE, "genders": len(GENDERS),
            "questions": len(QUESTIONS),
            "dimensions": len(KEYS),
            "callbacks": {"find_l0": bool(self.find_l0),
                          "replace_l0": bool(self.replace_l0),
                          "set_baseline": bool(self.set_baseline)},
        }


if __name__ == "__main__":
    # No-dependency self-test: pure compose logic + fake callbacks.
    f = PersonaForge()
    q = f.questions()
    assert len(q["gender"]) == 4 and len(q["questions"]) == 12
    assert [x["key"] for x in q["gender"]] == ["male", "female", "apache", "none"]
    assert set(x["key"] for x in q["questions"]) == set(KEYS)
    # every option value is a valid 0..100 baseline
    for item in q["questions"]:
        for o in item["options"]:
            assert 0 <= o["value"] <= 100

    # compose from values
    answers = {key: 80 for key in KEYS}
    built = f.compose("female", answers)
    assert built["ok"] and built["name"] in GENDER_BY_KEY["female"]["names"]
    assert len(built["identity"]) <= 400
    assert all(built["baseline"][k] == 80 for k in KEYS)
    assert "娜" in built["persona"]["style"] or "柔软" in built["persona"]["style"]

    # compose from labels
    built2 = f.compose("apache", {k: QUESTIONS[0]["options"][0]["label"] for k in KEYS})
    assert built2["ok"] and built2["baseline"][KEYS[0]] == 72
    assert "阿帕奇" in built2["gender"]

    # bad gender
    assert not f.compose("alien", {})["ok"]

    # apply with fake callbacks records writes
    seen = {"l0": None, "base": None}
    f2 = PersonaForge(
        replace_l0=lambda content, src: (seen.__setitem__("l0", (content, src)), {"ok": True})[1],
        set_baseline=lambda vals: (seen.__setitem__("base", vals), {"ok": True})[1])
    r = f2.apply("none", answers, name="归一")
    assert r["ok"] and seen["l0"][1] == FORGE_SOURCE
    assert seen["base"] == built["baseline"]

    # check() via fake find_l0
    empty = PersonaForge(find_l0=lambda src: {"found": False, "count": 0, "items": []})
    assert not empty.check()["has_persona"]
    full = PersonaForge(find_l0=lambda src: {"found": True, "count": 1,
                                            "items": [{"content": "identity"}]})
    assert full.check()["has_persona"]

    print("forge questions:", len(q["questions"]), "| genders:", len(q["gender"]))
    print("sample identity:", f.compose("male", answers, name="阿岚")["identity"])
    print("PERSONA FORGE SELF-CHECK OK")
