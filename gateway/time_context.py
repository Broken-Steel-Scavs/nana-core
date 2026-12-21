# -*- coding: utf-8 -*-
r"""Shared time context (skeleton layer, zero persona, stdlib only).

Architecture rule: the gateway stays generic and never bakes a client's time into
the system prefix (that would break llama.cpp prefix caching). Clients inject time
themselves by calling this module. Two entries:

  date_prompt() -- full date/time with UTC+8, for clients that need precise time.
  segment()     -- light time-of-day bucket, for thoughts / shallow loops.

Both are pure local, zero token, deterministic. CORE_TIME_CONTEXT=0 disables both
(returns empty strings). The timezone label is configurable via CORE_TIME_ZONE so
the skeleton stays neutral -- a downstream app may override it.

Generalized from a client-specific time module; no persona data, no private info.
"""
import datetime
import os

WEEKDAYS = "一二三四五六日"
PERIODS = ((1, 6, "大半夜"), (6, 9, "清早"), (9, 12, "上午"),
           (12, 14, "中午"), (14, 18, "下午"), (18, 23, "晚上"))


def _off():
    return os.environ.get("CORE_TIME_CONTEXT", "1") == "0"


def _zone():
    """Timezone label shown to the model. Neutral default; app may override."""
    return os.environ.get("CORE_TIME_ZONE", "中国标准时间 UTC+8")


def now_text():
    """Full current local time string, e.g. 2026年12月15日 星期二 13:39（…）. """
    t = datetime.datetime.now()
    return "%d年%02d月%02d日 星期%s %02d:%02d（%s）" % (
        t.year, t.month, t.day, WEEKDAYS[t.weekday()], t.hour, t.minute, _zone())


def date_prompt():
    """Full time injection segment for precise clients (calls / voice)."""
    if _off():
        return ""
    return "当前时间：" + now_text() + "。涉及日期、星期、早晚的问题一律以此为准，不要猜。"


def _period(h):
    for lo, hi, name in PERIODS:
        if lo <= h < hi:
            return name
    return "深夜"


def segment():
    """Light injection for thoughts / shallow loops: date + weekday + period only."""
    if _off():
        return ""
    try:
        now = datetime.datetime.now()
        return "【现在】%d年%d月%d日 星期%s，%s。" % (
            now.year, now.month, now.day, WEEKDAYS[now.weekday()], _period(now.hour))
    except Exception:  # noqa: BLE001
        return ""


def status():
    return {"enabled": not _off(), "zone": _zone(),
            "date_prompt": date_prompt(), "segment": segment()}


if __name__ == "__main__":
    assert "星期" in date_prompt()
    assert "【现在】" in segment()
    os.environ["CORE_TIME_CONTEXT"] = "0"
    assert date_prompt() == "" and segment() == ""
    os.environ["CORE_TIME_CONTEXT"] = "1"
    print("TIME-CONTEXT SELF-CHECK OK |", now_text())
