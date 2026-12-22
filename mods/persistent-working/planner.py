# -*- coding: utf-8 -*-
r"""规划驱动 —— 一句话目标 → 连拆 2 轮 + 第 3 轮校验 → 模块清单。

从 persistent_engine_v2.py 移植的核心（主人 2026-12-20 定方向）：
  * 模型不需要对整个任务做判断，只管规划拆解；引擎管计划、调度、停止。
  * 拆得不对/不够 → 连着拆两轮（第1轮初拆、第2轮细化补漏），第3轮验证定稿。
  * 三轮同构 prompt 骨架，前缀稳定 → KV 缓存命中（连续同构请求快）。
  * 本地 35B 不保证严格 JSON → 鲁棒抠取（```json 块 / 最大平衡花括号块）。

纯 stdlib，零角色数据。提示词通用化（不含具体项目名/路径硬编码）。
"""
import json
import re

PLAN_PASSES = 2          # 开工前连续拆解轮数


# ---------------- 结构化输出解析（鲁棒） ----------------
def extract_json(text):
    """从回复里抠出第一个合法 JSON 对象：优先 ```json 块，再退到最大平衡花括号块。"""
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            pass
    cands, depth, start, instr, esc = [], 0, None, False, False
    for i, ch in enumerate(text):
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                cands.append(text[start:i + 1])
                start = None
    cands.sort(key=len, reverse=True)
    for c in cands:
        try:
            return json.loads(c)
        except Exception:  # noqa: BLE001
            continue
    return None


def norm_modules(data):
    """把模型输出规范化成引擎可调度的模块清单。"""
    if not isinstance(data, dict):
        return None
    mods = data.get("modules")
    if not isinstance(mods, list) or not mods:
        return None
    out = []
    for i, m in enumerate(mods):
        if not isinstance(m, dict):
            continue
        name = str(m.get("name") or m.get("name_zh") or m.get("模块") or "").strip()
        if not name:
            continue
        # ★ 容错（2026-12-22）：模型偶尔把 @引用标记/整段提示词当模块名吐出来
        # （压缩后目标召回错位的典型症状）。这类垃圾模块会让每轮 prompt 爆掉且
        # 永远落不了盘，直接过滤，宁可退回兜底单模块也不带病开工。
        if "=====" in name or "引用文件" in name or len(name) > 60:
            continue
        files = m.get("files") or []
        if isinstance(files, str):
            files = [files]
        out.append({
            "id": str(m.get("id") or ("m%d" % (i + 1))),
            "name": name,
            "files": [str(x) for x in files],
            "plan": str(m.get("plan") or m.get("goal") or m.get("目标") or ""),
            "status": "pending",
            "rounds": 0,
        })
    return out or None


def merge_modules(old, new):
    """校验修订后合并：保留已有模块的 rounds 进度，新模块从头开始。"""
    oldmap = {m["id"]: m for m in old}
    out = []
    for nm in new:
        om = oldmap.get(nm["id"])
        if om:
            nm["rounds"] = int(om.get("rounds", 0))
        out.append(nm)
    return out


# ---------------- 三轮同构 prompt ----------------
def build_plan_prompt(goal, project_path, pass_no=1, prev_modules=None, task_type=""):
    """规划轮：连着拆两轮（骨架相同，只有 pass 说明和 prev_modules 变化）。

    ★ 2026-12-22 主人定：去掉一切按题材（小说/游戏）分的 prompt 特化。
    任务类型细节写在总目标里，由模型从项目实际内容出发自己拆——prompt 本身
    不预设任何题材的模块示例，这才是通用。task_type 仅保留兼容调用点。
    """
    head = ["【持续模式 · 规划轮 第%d/%d 轮】" % (pass_no, PLAN_PASSES),
            "总目标：" + goal, "项目地址：" + project_path, ""]
    schema = ('{"modules":[{"id":"m1","name":"模块名","files":["相对项目根的路径"],'
              '"plan":"这个模块准备细化什么"}]}')
    if pass_no == 1:
        body = [
            "先读一遍这个项目的结构和现有内容，然后把它拆成可以逐一细化的模块。"
            "模块类型完全从项目实际内容出发，不要套用任何预设的模块概念。",
            "拆的标准：每个模块能独立开工、有明确的落点（哪份文档/文件、哪几处内容）、"
            "细化时有具体可做的内容。模块数量按项目规模定，别为了凑数硬拆。",
            "只输出模块清单 JSON；模块名要能反映这个项目的实际内容，"
            "不要把引用标记、路径或占位符当模块名。",
        ]
    else:
        body = [
            "这是你上一轮拆出的模块清单：",
            json.dumps({"modules": prev_modules or []}, ensure_ascii=False),
            "",
            "再连着拆一轮：把每个模块拆得更准、更可执行，补上漏掉的模块，"
            "合并重叠的，给每个模块写清楚具体细化什么。这是定稿前最后一轮拆解。",
        ]
    tail = ["", "严格按下面 JSON 输出，不要多余的话（系统要读它来给你派活）：", schema, ""]
    return "\n".join(head + body + tail)


def build_verify_plan_prompt(goal, project_path, modules, task_type=""):
    """规划第 3 轮：验证连着拆出的清单。骨架与拆轮一致，保住 KV 前缀缓存。"""
    rule = ("确认每个模块都能独立开工、有明确落点、合起来能覆盖总目标。"
            "拆得不对的改掉、不够的补上、重叠的合并。模块名要反映项目实际内容，"
            "不能是引用标记或占位符。这就是定稿，之后照它开工。")
    schema = ('{"verdict":"ok或revise","modules":[{"id":"m1","name":"模块名",'
              '"files":["路径"],"plan":"细化方向"}]}')
    return "\n".join([
        "【持续模式 · 规划轮 第3轮】", "总目标：" + goal, "项目地址：" + project_path, "",
        "这是连着两轮拆出的模块清单：", json.dumps({"modules": modules}, ensure_ascii=False), "",
        "现在做验证：" + rule, "",
        "严格按下面 JSON 输出（含最终模块清单），不要多余的话：", schema, "",
    ])


class Planner:
    """规划器：连拆 PLAN_PASSES 轮 + 1 轮验证，产出定稿模块清单。"""

    def __init__(self, ask, log=None):
        self.ask = ask            # ask(prompt) -> str
        self.log = log or (lambda m: None)

    def plan(self, goal, project_path, fallback_name=None, task_type=""):
        """返回定稿模块 list。拆解全失败时用兜底单模块（不卡死）。"""
        modules = None
        for p in range(1, PLAN_PASSES + 1):
            pp = build_plan_prompt(goal, project_path, pass_no=p,
                                   prev_modules=modules, task_type=task_type)
            self.log("规划第 %d/%d 轮（拆解）" % (p, PLAN_PASSES))
            try:
                reply = self.ask(pp)
            except Exception as ex:  # noqa: BLE001
                reply = ""
                self.log("  规划调用失败: %s" % ex)
            got = norm_modules(extract_json(reply))
            if got:
                modules = got
                self.log("  拆出 %d 个模块" % len(got))
        if not modules:
            # 兜底模块名不能截 @展开后的 goal（前40字常是「===== 引用文件：…」标记块）
            safe = (fallback_name or re.sub(r"=====.*?=====", "", goal, flags=re.S)).strip()
            modules = [{"id": "m1", "name": (safe[:40] or "首轮开工"),
                        "files": [], "plan": goal, "status": "pending", "rounds": 0}]
            self.log("拆解没解析出模块清单，用兜底单模块继续（不卡死）")
        # 第三轮：验证拆解
        self.log("规划第 3 轮（验证拆解）")
        try:
            vreply = self.ask(build_verify_plan_prompt(goal, project_path, modules,
                                                      task_type=task_type))
        except Exception:  # noqa: BLE001
            vreply = ""
        vdata = extract_json(vreply)
        if isinstance(vdata, dict):
            vmods = norm_modules(vdata)
            if vmods:
                modules = merge_modules(modules, vmods)
                self.log("  验证后定稿 %d 个模块" % len(modules))
        self.log("规划定稿：%d 个模块 [%s]" % (
            len(modules), ", ".join(m["name"] for m in modules)))
        return modules


if __name__ == "__main__":
    # 离线自测：假 ask 依次返回拆解/细化/验证 JSON
    replies = [
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影"}]}',
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
        '{"verdict":"ok","modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
    ]
    it = iter(replies)
    pl = Planner(ask=lambda p: next(it))
    mods = pl.plan("优化游戏", "G:/proj")
    assert len(mods) == 2 and mods[0]["name"] == "渲染", mods
    # ★ 2026-12-22 主人定：规划 prompt 全通用、不分题材——不含任何题材模块示例
    pt = build_plan_prompt("写小说", "/novel", 1, task_type="text")
    pc = build_plan_prompt("优化游戏", "/proj", 1, task_type="code")
    for p in (pt, pc):
        assert "人物线" not in p and "渲染光影" not in p and "伏笔簇" not in p, p
        assert "从项目实际" in p and "不要套用任何预设" in p, p
        assert "不要把引用标记" in p, p
    pv = build_verify_plan_prompt("写小说", "/novel", [], task_type="text")
    assert "人物线" not in pv and "覆盖整本书" not in pv and "引用标记" in pv, pv
    # ★ 压缩后目标召回错位：引用标记/整段提示词当模块名时必须过滤
    junk = norm_modules({"modules": [
        {"id": "m1", "name": "===== 引用文件：G:\\ai\\brief.md ====="},
        {"id": "m2", "name": "人物线·主角"},
        {"id": "m3", "name": "x" * 80},
    ]})
    assert junk and len(junk) == 1 and junk[0]["name"] == "人物线·主角", junk
    # 鲁棒 JSON 抠取：带 ```json 块 + 前后废话
    d = extract_json('好的，\n```json\n{"modules":[{"name":"测试"}]}\n```\n以上是。')
    assert d and d["modules"][0]["name"] == "测试"
    # 带括号字符串的平衡解析
    d2 = extract_json('前缀 {"a": "含 } 括号", "b": 1} 后缀')
    assert d2 and d2["b"] == 1, d2
    print("PLANNER SELF-CHECK OK |", [m["name"] for m in mods])
