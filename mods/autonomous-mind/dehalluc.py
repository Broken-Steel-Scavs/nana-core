# -*- coding: utf-8 -*-
r"""去幻觉话术改写 —— 只掐"说成做了"，保留可爱（纯规则、零 token）。

通用化自 G 盘 nana_dehalluc.py。问题：后台念头"想说"里偶发把"改外部数字系统"
说成做了——"我把天空盒换好了""我把文件名改规整了"——注入网关后逻辑脑当成既成
事实接话，就成了幻觉。

边界（不要放宽）：
  * 只改"注入前的话术"，不改念头本身、不改日志、不改落盘作品。
  * 极度保守，宁可漏掐、绝不改坏：只对"外部数字系统动作 + 完成态"的小交集下手；
    愿望/疑问/未来/情绪/比喻/撒娇一律原样放行。
  * 命中则把动词前的"我"后插入"想"、去掉完成标记"了/好/完"，其余一字不动。
  * NANA_DEHALLUC=0 可关；异常返回原文。

系统宾语词可配——接入方填自己的"外部系统"名词表（demo/关卡/文件名/数据库…）。
"""
import os
import re

DEFAULT_SYSTEM_OBJECTS = (
    "demo", "fps", "关卡", "天空盒", "代码", "文件名", "文件夹", "仪表盘",
    "面板", "接口", "索引", "曲线", "vitals", "存档", "程序", "脚本",
    "数据库", "记忆库", "库里", "小抄", "展台", "03d", "3d",
)
SYS_ACTIONS = (
    "改规整", "写进", "存进", "搭", "建", "理出来", "重排", "另存", "排好",
    "换", "改", "存", "加", "设成", "删", "填", "修", "复制",
)
DONE = r"(?:好了|成了|规整了|了|好|成|过)"
PASS_HEAD = ("想", "我要", "打算", "准备", "不如", "能不能", "要不要", "可要",
             "敢不敢", "明天", "下周", "以后", "等下", "回头", "下次", "现在就",
             "别", "没", "忘了", "还欠", "还没", "希望", "盼", "忍不住", "想起", "记得")
PASS_TAIL = ("吗", "呢", "吧", "嘛", "呀", "哦", "?", "？", "好不好", "行吗", "不")
PASS_ANY = ("能不能", "要不要", "可要", "好不好", "行吗", "敢不敢", "吗", "呢",
            "要是", "如果", "假如", "别想", "别再", "刚", "刚才", "真", "确实",
            "已经", "终于", "别老", "回头", "没碰", "没接", "没读", "没问", "还想",
            "想改", "想换", "想存", "想加", "想搭", "想建", "想写进", "想改成")


class Dehalluc:
    def __init__(self, system_objects=None, enabled=None, log=None):
        self.system_objects = tuple(system_objects or DEFAULT_SYSTEM_OBJECTS)
        self._enabled = enabled
        self.log = log or (lambda m: None)
        act = "|".join(re.escape(a) for a in sorted(SYS_ACTIONS, key=len, reverse=True))
        self._pat1 = re.compile(
            r"(我|咱)(?P<mid>(?:把|给|将|跟|帮|顺手|偷偷|又|先|自己|往|在)?[^，。！？!?；;]{0,8}?)"
            r"(?P<act>" + act + r")(?P<done>" + DONE + r")"
            r"(?P<comp>[^，。！？!?；;吗呢吧嘛呀哦]{0,10})"
            r"(?=$|[，。！？!?；;])")
        self._pat2 = re.compile(
            r"(我|咱)(?P<mid>(?:把|给|将|跟|帮|顺手|偷偷|又|先|自己|往|在)?[^，。！？!?；;]{0,8}?)"
            r"(?P<act>" + act + r")"
            r"(?P<comp>[^，。！？!?；;吗呢吧嘛呀哦]{0,10}?)"
            r"(?P<done>" + DONE + r")(?=$|[，。！？!?；;])")

    def on(self):
        if self._enabled is not None:
            return bool(self._enabled)
        return os.environ.get("NANA_DEHALLUC", "1") != "0"

    def _has_system_object(self, seg):
        low = seg.lower()
        return any(o.lower() in low for o in self.system_objects)

    @staticmethod
    def _pass_subclause(seg):
        s = seg.strip()
        if not s:
            return True
        if any(s.startswith(w) for w in PASS_HEAD):
            return True
        if any(s.endswith(w) for w in PASS_TAIL):
            return True
        if any(w in s for w in PASS_ANY):
            return True
        return False

    def soften(self, text):
        if not text or not self.on():
            return text
        try:
            parts = re.split(r"(?<=[，。！？!?；;])", str(text))
            out, changed = [], False
            for seg in parts:
                if self._pass_subclause(seg) or not self._has_system_object(seg):
                    out.append(seg)
                    continue
                def repl(m):
                    mid = m.group("mid")
                    lead = "" if "想" in mid else "想"
                    return "%s%s%s%s%s" % (
                        m.group(1), lead, mid, m.group("act"), m.group("comp"))
                new = self._pat1.sub(repl, seg)
                new = self._pat2.sub(repl, new)
                if new != seg:
                    changed = True
                out.append(new)
            return "".join(out) if changed else text
        except Exception as ex:
            self.log("[去幻觉] 软化失败已隔离: %s" % ex)
            return text

    def status(self):
        return {"enabled": self.on(), "system_objects": len(self.system_objects)}


if __name__ == "__main__":
    d = Dehalluc()
    cases = [
        ("主人，我把天空盒换好了，下午别喊我改代码哦", True),
        ("主人，那个FPS关卡我偷偷换了天空盒，你进来看看", True),
        ("我把demo卡点写进长期记忆了，明天别问我", True),
        ("主人，我给那株小绿配了句今日多云，快看看呀", False),
        ("主人，我攒了一肚子话，慢慢说给你听", False),
        ("椅子我偷偷挪过去半寸啦，等你回来坐坐看", False),
        ("明天有风的话，我第一个跑去楼顶告诉你", False),
        ("主人，我想拿新接口读一遍真实数据，能帮我跑一次吗", False),
    ]
    ok = 0
    for src, want in cases:
        got = d.soften(src)
        changed = got != src
        flag = "OK " if changed == want else "FAIL"
        ok += (changed == want)
        print("[%s] %s -> %s" % (flag, src[:20], got[:30]))
    assert ok == len(cases), "%d/%d passed" % (ok, len(cases))
    old = os.environ.get("NANA_DEHALLUC")
    os.environ["NANA_DEHALLUC"] = "0"
    assert d.soften("我把天空盒换好了") == "我把天空盒换好了"
    if old is None:
        os.environ.pop("NANA_DEHALLUC", None)
    else:
        os.environ["NANA_DEHALLUC"] = old
    print("DEHALLUC SELF-CHECK OK | %d/%d" % (ok, len(cases)))
