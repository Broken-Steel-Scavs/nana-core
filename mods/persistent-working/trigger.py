# -*- coding: utf-8 -*-
"""持续工作的「对话内触发」：纯文本解析层，零副作用。

提炼自 G:/ai/persistent_trigger.py（主人 2026-12-17~21 实战打磨）。
挂载方在 chat 请求进来时调用 detect()/audit_answer()，命中就直接回确认、
后台起引擎，不占推理槽。本模块只解析文本、不碰文件、不启动进程。

触发写法（任选）：
    持续模式：把这三个建筑补出来
    /persist 把这三个建筑补出来     /持续 把这三个建筑补出来
    开始持续：目标…                持续任务：目标…
停止 / 进度 / 运行中注入：
    停止持续 / 停持续 / /persist stop / 持续模式停止
    持续进度 / 查看持续 / 持续状态 / /persist status
    持续收敛（收尾并停）/ 持续指令：…
    任务运行中时大白话「停一下/暂停/先别做了/歇会儿」也算收敛。

★ 包装鲁棒：DSH 等 agent 客户端会在用户指令前注入 <system-reminder>… 等块，
  所以解析采用「剥标签 + 逐行找指令」，不依赖整条消息以触发词开头。
  session_first_prompt() 取新会话第一条真实 user 原话（后续 reminder 是注入块）。
"""
import re

# 触发前缀（含中文/英文冒号、空格都算）。越具体越靠前。
_START_PREFIXES = ("持续模式", "开始持续", "持续任务", "persist", "持续")
_STOP_WORDS = ("停止持续", "停持续", "持续模式停止", "持续停止", "persist stop", "/persist stop")
_PROGRESS_WORDS = ("持续进度", "查看持续", "持续状态", "/persist status", "持续怎样", "持续咋样")
# 运行中实时注入：让后台会话「下一次思考」读到指令并收敛收尾。
_INJECT_PREFIXES = ("持续收敛", "收尾持续", "持续收尾", "持续指令", "告诉持续", "给持续")
_INJECT_CONVERGE = ("持续收敛", "收尾持续", "持续收尾")

# 自然语言收敛：任务在跑时说这些大白话都算「停一下」，由控制层保证仅 running 时生效。
_NATURAL_CONVERGE = (
    "停一下", "停一停", "暂停", "先停", "停下", "停吧", "停手", "别做了", "先别做",
    "别弄了", "先别弄", "别跑了", "不做了", "不用做了", "歇一下", "歇会儿", "先歇",
    "收敛", "收个尾", "收尾", "打包", "结束吧", "好了停", "停停", "stop", "pause",
)
# 单字/极短词必须整句就是它，不能当子串（否则「停车」「暂停键」误伤）
_NATURAL_STOP_EXACT = ("停", "停吧", "好了", "收工", "收")

# 审计(Y/N)询问回复判定：整句完全等于关键词才算，绝不把疑问句误判成 Y/N。
_YES_WORDS = ("y", "yes", "是", "好", "开", "开启", "要", "审计", "审计版", "嗯", "ok")
_NO_WORDS = ("n", "no", "否", "不", "不要", "不开", "跳过", "普通", "无审计", "不用", "算了")

# agent 客户端注入的包装标签（成块或行内都要剥掉）
_TAG_RE = re.compile(r"</?[A-Za-z_][\w\-]*(?:\s[^>]*)?>")


def is_natural_converge(text):
    """大白话停止意图。整句较短且命中即算，带疑问语气的是提问不是命令。"""
    s = (text or "").strip().lower().rstrip("。.!！~～ ")
    if not s or len(s) > 24:
        return False
    if any(q in s for q in ("吗", "呢", "哪", "怎么", "什么", "?", "？")):
        return False
    return s in _NATURAL_STOP_EXACT or any(w in s for w in _NATURAL_CONVERGE)


def is_progress_query(text):
    """是不是在问进度（必须先于 detect，否则「持续进度」会被「持续」前缀吞成启动）。"""
    return (text or "").strip().lower() in _PROGRESS_WORDS


def _user_text(m):
    """从一条 user 消息取纯文本（兼容 content 为 str 或 [{type:text,text:...}]）。"""
    c = m.get("content")
    if isinstance(c, str):
        return c.strip()
    if isinstance(c, list):
        parts = []
        for x in c:
            if isinstance(x, dict) and x.get("type") in (None, "text"):
                parts.append(str(x.get("text", "")))
        return " ".join(parts).strip()
    return ""


def _is_injected_reminder(m, text):
    """判断是否为客户端注入块而非用户原话（满足任一即跳过）。

    实测两种特征：
      1) data.source.kind 是 time-context / skill-catalog / runtime-context 等非 user 来源；
      2) 文本以 <system-reminder>/<user_info>/<environment> 开头，或是时间采样话术。
    """
    if not isinstance(m, dict):
        return True
    d = m.get("data")
    if isinstance(d, dict):
        src = d.get("source")
        kind = str((src or {}).get("kind", "")) if isinstance(src, dict) else ""
        if kind and kind != "user":
            return True
    t = (text or "").lstrip()
    if t.startswith("<system-reminder") or t.startswith("<user_info") or t.startswith("<environment"):
        return True
    if "Time sampled while preparing" in t or "Browser time zone for this request" in t:
        return True
    return False


def _last_user_text(messages):
    """取最后一条『用户真正发的』消息文本，跳过注入块。用于老会话后续轮次。"""
    if not isinstance(messages, list):
        return ""
    for m in reversed(messages):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = _user_text(m)
        if _is_injected_reminder(m, text):
            continue
        return text
    return ""


def session_first_prompt(messages):
    """取「新会话第一句用户原话」；不是新会话第一句则返回空。

    agent 客户端新会话结构实测：
        [system, user(原话), user(<system-reminder>), user(<skills>), user(时间采样)]
    用户指令在第一条 user，后面几条是注入块。
    「新会话」判据：messages 里没有 assistant/tool 历史——老会话后续轮次有 assistant，
    不会误把历史里的旧指令当新触发。
    """
    if not isinstance(messages, list):
        return ""
    for m in messages:
        if isinstance(m, dict) and m.get("role") in ("assistant", "tool"):
            return ""
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = _user_text(m)
        if _is_injected_reminder(m, text):
            continue
        return text
    return ""


def is_title_request(text):
    """会话标题生成请求：含用户指令的转义副本，绝不能当触发。"""
    head = (text or "").strip().lower()
    return ("generate the session title" in head or
            "create a concise title" in head or
            "session-title" in head)


def audit_answer(text):
    """判定对「是否开启审计」的回复：返回 'yes' / 'no' / None。"""
    s = (text or "").strip().lower().rstrip("。.!！~～ ，,？?")
    if not s or len(s) > 12:
        return None
    if s in _YES_WORDS:
        return "yes"
    if s in _NO_WORDS:
        return "no"
    return None


def audit_prompt(goal):
    """双卡驻留时的询问文案：两种跑法，请回 Y/N。中性语气，不绑角色。"""
    return ("检测到当前是双卡驻留～这条持续任务有两种跑法：\n"
            "  · 开启审计（推荐）：一张卡干活、一张卡当监工，每两轮截图目检一次，"
            "看得见看不见先自己看，判决回灌给干活的；慢一点但质量有闸门。\n"
            "  · 不开启：单卡闷头细化，快，但没人替你看画面。\n"
            "目标：%s\n"
            "回『Y』开审计，回『N』不开。我先等你这句话，还没开工～" % goal[:80])


def resume_prompt(info):
    """审计确认后、启动前的第二问：检测到历史方案，问是否续跑。

    info 是 mod.resume_info() 的返回（{available,modules,rounds,note,module_names}）。
    回 Y 续跑（跳过拆解），回 N 全新跑。沿用 audit_answer 的 Y/N 判定。
    """
    note = (info or {}).get("note", "有历史方案")
    names = (info or {}).get("module_names") or []
    hint = "、".join(str(n) for n in names[:3]) + ("…" if len(names) > 3 else "")
    return ("再问一句～检测到这个项目有现成的持续方案（%s）%s\n"
            "  · 回『Y』续跑：直接接着上次的进度干，跳过拆解和验证，省十来分钟、方案不漂移。\n"
            "  · 回『N』全新：重新拆解规划，从零开始。\n"
            "我等你这句话，还没开工～" % (note, "，模块：" + hint if hint else ""))


def _candidate_lines(text):
    """拆成「可能的指令行」：剥标签后逐行取非空行（标签替换成换行）。"""
    s = text or ""
    stripped = _TAG_RE.sub("\n", s)
    lines = []
    for chunk in (s, stripped):
        for ln in chunk.splitlines():
            ln = ln.strip()
            if ln and ln not in lines:
                lines.append(ln)
    return lines


def _detect_start_in_line(line):
    """判断单行是否是启动指令，是则返回 (start, goal)，否则 None。"""
    m = re.match(r"^/?persist[\s:：]+(.+)$", line, re.I)
    if m:
        goal = m.group(1).strip()
        if goal.lower() in ("stop", "停止"):
            return ("stop", "")
        return ("start", goal) if goal else None
    for p in sorted(_START_PREFIXES, key=len, reverse=True):
        if line.startswith(p):
            rest = line[len(p):].lstrip(" :：，,。")
            return ("start", rest.strip()) if rest else None
    return None


def detect(text):
    """返回 (kind, goal)：kind ∈ start|stop|converge|inject|None。

    对客户端注入包装鲁棒：逐行找指令，不要求整条消息以触发词开头。
    """
    s = (text or "").strip()
    if not s:
        return (None, "")
    # ★ 2026-12-22 修触发误判：引擎自己发的工作/规划/监工 prompt 带
    #   「【持续模式 · 第N轮 …】/【持续模式 · 规划轮 …】」标记，其中若出现
    #   「【持续模式任务…】」行会被当成用户新任务触发 → 每轮弹审计询问、拦截
    #   模型回复 → 引擎解析不出 JSON 空转。带此标记的请求一律放行，不参与触发。
    if "持续模式 ·" in s:
        return (None, "")
    lines = _candidate_lines(s)
    if not lines:
        return (None, "")

    # 1) 整段提示词直接贴进来（开头是【持续模式任务…】）——原文整个当目标
    for ln in lines:
        if ln.startswith("【持续模式任务"):
            return ("start", s)

    # 2) 进度查询必须先于 stop/start
    for ln in lines:
        if is_progress_query(ln):
            return (None, "")

    # 3) 运行中实时注入必须先于 stop/start（否则「持续收敛」被「持续」吞成启动）
    for ln in lines:
        low = ln.strip().lower()
        for p in _INJECT_PREFIXES:
            pl = p.lower()
            if low == pl or low.startswith(pl):
                rest = ln.strip()[len(p):].lstrip("：: 　").strip()
                converge = any(low == c or low.startswith(c.lower()) for c in _INJECT_CONVERGE)
                return ("converge" if converge else "inject", rest)

    # 4) 停止优先（避免「持续」前缀误吞）
    for ln in lines:
        low = ln.lower()
        for w in _STOP_WORDS:
            w = w.strip().lower()
            if low == w or low.startswith(w):
                return ("stop", "")

    # 5) 启动指令逐行匹配
    for ln in lines:
        r = _detect_start_in_line(ln)
        if r:
            return r
    return (None, "")


def confirm_message(kind, goal, res):
    """造一条确认消息（纯文本，直接显示）。"""
    if kind == "stop":
        return "好嘞，收到停止信号啦～这一轮做完我就停，进度都攒在项目的进度日志里了。"
    if kind == "converge":
        return ("收到收到！我马上收尾～手下这几个改动做完就打包，把进度整理进项目的进度日志，"
                "然后停下来等你。最多这一小会儿，别急哦～")
    if kind == "inject":
        return "收到你的话啦，我已经塞进后台那位的下一次思考里——她马上就会看到并照着调整～"
    if res.get("ok"):
        mins = int(res.get("budget_sec", 28800)) // 60
        return ("收到收到！我已经开工持续模式啦：%s\n"
                "这一跑最长 %d 分钟，我自己调工具、看结果、换方法，不用你一直喂我。\n"
                "我在后台自己跑，不占这个聊天窗；想看进度就喊『持续进度』。"
                "你在这跟我说话的时候我会让位，不抢推理槽。" % (goal, mins))
    err = res.get("err", res.get("error", "?"))
    if "已有持续任务" in str(err):
        return "我手上已经有一个持续任务在跑啦，先喊『停止持续』我才能接新的～"
    return "糟糕，持续模式没启动起来：%s。你检查下网关和引擎～" % err


def progress_message(state):
    """回应『持续进度』：把 state 摘要成一段话。"""
    status = state.get("status", "idle")
    rounds = state.get("rounds", 0)
    mx = state.get("max_rounds", "?")
    goal = state.get("goal", "") or "（无）"
    if status in ("idle", "stopped", "done", "error"):
        tail = {"done": "已经全部做完啦", "stopped": "已经停下了",
                "error": "出了点岔子", "idle": "还没开跑"}.get(status, "")
        return "持续模式%s。目标：%s。要看详细记录去状态目录看 state.json。" % (tail, goal)
    prog = state.get("progress") or []
    last = prog[-1].get("progress", "") if prog else "刚开工"
    return ("还在跑着呢～第 %s/%s 轮，目标『%s』。最近一轮：%s。"
            "你先忙你的，杵这边我会让位哦。" % (rounds, mx, goal, last[:80]))


def _selftest():
    cases = [
        ("持续模式：把三个建筑补出来", ("start", "把三个建筑补出来")),
        ("持续模式 把三个建筑补出来", ("start", "把三个建筑补出来")),
        ("持续模式：", (None, "")),
        ("/persist 整理分镜", ("start", "整理分镜")),
        ("/persist stop", ("stop", "")),
        ("停止持续", ("stop", "")),
        ("你好呀", (None, "")),
        ("开始持续：优化美术", ("start", "优化美术")),
        ("<system-reminder>当前时间 2026</system-reminder>\n\n持续模式：把三个建筑补出来",
         ("start", "把三个建筑补出来")),
        ("<system-reminder>规则…</system-reminder>\n\n停止持续", ("stop", "")),
        ("<system-reminder>规则…</system-reminder>\n\n持续进度", (None, "")),
        ("<user_info>主人</user_info>持续任务：优化美术", ("start", "优化美术")),
        ("【持续模式任务 · 优化游戏】\n细节…", ("start", "【持续模式任务 · 优化游戏】\n细节…")),
        # ★ 引擎内部 prompt 带「持续模式 ·」标记，即便含【持续模式任务…】也不触发
        ("【持续模式 · 第 27 轮 · 当前模块：===== 引用文件 =====】\n总目标：\n"
         "【持续模式任务 · 长篇小说创作】\n细节…", (None, "")),
        ("【持续模式 · 规划轮 第1/2 轮】\n总目标：写小说", (None, "")),
        ("持续收敛", ("converge", "")),
        ("持续指令：换个方向", ("inject", "换个方向")),
    ]
    for text, want in cases:
        got = detect(text)
        assert got == want, "%r -> %r want %r" % (text, got, want)
    print("detect: OK (%d cases)" % len(cases))

    msgs = [{"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "text", "text": "持续模式：测一下"}]}]
    assert detect(_last_user_text(msgs)) == ("start", "测一下")
    new_session = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "持续模式：按提示词优化游戏"},
        {"role": "user", "content": "<system-reminder>环境</system-reminder>"},
        {"role": "user", "content": "Time sampled while preparing turn 1"},
    ]
    assert detect(session_first_prompt(new_session)) == ("start", "按提示词优化游戏")
    assert session_first_prompt(new_session + [{"role": "assistant", "content": "好的"}]) == ""
    print("user-text helpers: OK")

    assert is_title_request("Generate the session title from this JSON array: "
                            '[{"text":"持续模式：优化游戏"}]')
    assert not is_title_request("持续模式：优化游戏")
    assert is_progress_query("持续进度") and not is_progress_query("持续模式")
    assert is_natural_converge("停一下") and not is_natural_converge("停车")
    assert not is_natural_converge("暂停键在哪")
    print("guards: OK")

    for yes in ("Y", "y", "yes", "是", "好", "开", "开启", "要", "嗯", "Y。", " ok "):
        assert audit_answer(yes) == "yes", (yes, audit_answer(yes))
    for no in ("N", "n", "no", "否", "不", "不要", "不开", "跳过", "算了"):
        assert audit_answer(no) == "no", (no, audit_answer(no))
    for other in ("", "开启审计吗", "要不要开审计", "y 好的", "继续", "你好呀今天天气"):
        assert audit_answer(other) is None, (other, audit_answer(other))
    assert "Y" in audit_prompt("目标X") and "N" in audit_prompt("目标X")
    print("audit: OK")

    c = confirm_message("start", "测一下", {"ok": True, "budget_sec": 28800})
    assert "测一下" in c and "480" in c
    assert "停止信号" in confirm_message("stop", "", {})
    assert "第 3/10 轮" in progress_message({"status": "running", "rounds": 3,
                                             "max_rounds": 10, "goal": "x",
                                             "progress": [{"progress": "建了个盒子"}]})
    print("confirm/progress: OK")
    print("ALL TRIGGER SELF-TESTS PASSED")


if __name__ == "__main__":
    _selftest()
