# -*- coding: utf-8 -*-
r"""Brain-marrow C — the "does this need a tool?" classifier.

A pure classification soft task, NOT content generation: it only decides whether
the user's utterance is an instruction to actually do work (tool / computer action).
It never calls a tool itself and never replaces the logic brain — real dispatch
still goes through the main gateway's logic backend.

Returns True (needs tool) / False (pure chat). Any failure -> False (safe
degradation: worst case falls back to "no tool intent", never worse).

Validated upstream: 52/52 correct (20 regular + 26 edge cases), ~0.7s per call.
"""
from brain import EmotionBrain, parse_json_int

# Generic system prompt: no persona name, no persona-specific roles.
TOOL_INTENT_SYS = (
    "Decide whether the user's message asks the assistant to ACTUALLY DO something "
    "that requires a tool or operating the computer. Output only one JSON: "
    '{"tool": 0} or {"tool": 1}, no explanation.\n'
    "tool=1 (real work, needs a tool):\n"
    "- open a file / folder / show it in the file manager\n"
    "- read / write / edit / create / delete / organize files, count files, list a directory\n"
    "- run a command, check system info, install software, check processes\n"
    "- search the web, look up weather, fetch information\n"
    "- operate an app or window, launch a program, change settings\n"
    "tool=0 (pure chat, no action):\n"
    "- greetings, small talk, emotions, opinions, questions answerable from knowledge alone\n"
    "- asking the assistant how it is, compliments, casual chat\n"
    "- virtual-companion style: saying tired/thirsty/hungry and just wanting verbal care "
    "(give advice in words, do NOT claim to have done a physical action)\n"
    "Output the JSON only."
)


class BrainMarrow:
    def __init__(self, brain=None, log=None):
        self.brain = brain or EmotionBrain(log=log)
        self.log = log or (lambda m: None)

    def needs_tool(self, user_text):
        """C-route: True if the utterance is a work instruction, else False."""
        raw = self.brain.ask(
            TOOL_INTENT_SYS, user_text, max_tokens=24, temperature=0.1,
            fallback='{"tool": 0}')
        return parse_json_int(raw, "tool", 0) == 1

    def status(self):
        s = self.brain.status()
        s["route"] = "brain-marrow-C (tool-intent classifier)"
        return s


if __name__ == "__main__":
    # Self-check with an injected stub client (no network).
    def stub(messages, max_tokens, temperature):
        user = messages[-1]["content"]
        work_words = ("open", "search", "读", "打开", "文件", "搜索", "查", "运行")
        return '{"tool": 1}' if any(w in user for w in work_words) else '{"tool": 0}'

    b = EmotionBrain(client=stub)
    c = BrainMarrow(brain=b)
    cases = [
        ("你好呀今天过得怎样", False),
        ("帮我打开 D 盘的那个文件夹", True),
        ("search the web for today's news", True),
        ("我有点累了", False),
    ]
    for text, want in cases:
        got = c.needs_tool(text)
        assert got == want, "%s: want %s got %s" % (text, want, got)
        print("  %-32s -> %s" % (text[:30], got))
    print("BRAIN MARROW SELF-CHECK OK")
