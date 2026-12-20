# -*- coding: utf-8 -*-
r"""Context budget + history trimming for the Nana soul gateway.

Keeps every request under the model's n_ctx by dropping the oldest
user/assistant pairs, while always preserving:
  - the system prompt (persona + memory + mood = Nana's soul)
  - the last user message (the actual current question)

Token counting uses the upstream llama-server /tokenize endpoint (exact),
with a conservative char-based fallback if that endpoint is unavailable.
Pure stdlib, no side effects on import.
"""
import json
import os
import time
import urllib.request

CTX = 32768          # fallback only — real value comes from active-ctx.txt (see get_ctx)
MAX_OUTPUT = 2048    # reserve for the reply
SAFETY = 512         # headroom for chat-template / special tokens
MAX_HISTORY_TOKENS = 44000  # 2026-12-19: 从 8192 调大。8192 帽触发"每轮丢最老消息→
                            # prompt 左边界漂移→llama.cpp 前缀缓存全废→每轮全量 prefill 17~26s"。
                            # 调大后历史纯追加、前缀命中，只算增量。预算仍受 ctx-reserve-safety 硬顶保护，
                            # 不会撑爆 64K（44000+system≈48000 < 62976）。回退值 8192。

# 上下文窗口来源（通用，无本机私有文件依赖）：
#   1) CORE_CTX 环境变量（推荐，启动网关时设置，与后端 -c 参数一致）
#   2) 模块级 CTX 回退值（默认 32768）
# 生产环境设 CORE_CTX=131072 之类即可与模型实际窗口对齐。
_ctx_cache = {"value": CTX, "at": 0.0}
_CTX_CACHE_SEC = 5.0


def get_ctx():
    """返回模型上下文窗口：优先 CORE_CTX 环境变量，否则回退 CTX。"""
    now = time.time()
    if now - _ctx_cache["at"] < _CTX_CACHE_SEC:
        return _ctx_cache["value"]
    try:
        n = int(os.environ.get("CORE_CTX", "").strip())
        if 4096 <= n <= 2097152:  # sane range 4K..2M
            _ctx_cache["value"] = n
    except Exception:
        pass  # 未设置或非法：沿用上次值或 CTX 回退
    _ctx_cache["at"] = now
    return _ctx_cache["value"]


def token_count(text, tokenize_url=None):
    """Exact token count via upstream /tokenize; fallback to char estimate."""
    if not text:
        return 0
    if tokenize_url:
        try:
            body = json.dumps({"content": text, "add_special": False}).encode("utf-8")
            req = urllib.request.Request(
                tokenize_url, data=body,
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as r:
                return len(json.loads(r.read()).get("tokens", []))
        except Exception:
            pass
    # fallback: CJK ~1.5 tok/char upper bound is too pessimistic; use 0.9
    # over total chars (mixed zh/en), conservative enough for a budget.
    return int(len(str(text)) * 0.9) + 8


def _msg_tokens(m, url):
    c = m.get("content", "")
    n = 8  # role + template overhead
    if isinstance(c, str):
        n += token_count(c, url)
    elif isinstance(c, list):
        for part in c:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    n += token_count(part.get("text", ""), url)
                elif part.get("type") == "image_url":
                    n += 1024  # rough; multimodal is rare for text clients
    if m.get("tool_calls"):
        n += token_count(json.dumps(m["tool_calls"], ensure_ascii=False), url)
    return n


def total_tokens(messages, url):
    return sum(_msg_tokens(m, url) for m in messages)


def trim(messages, system_prompt, max_tokens=None, url=None, ctx=None):
    """Return (trimmed_messages, info). Never mutates the input list.

    messages: client messages (already has system injected at index 0 by gateway,
              or will be — we detect and protect role=='system' entries).
    ctx: 窗口大小；None 时运行时读 active-ctx.txt（跟随 EXE 实际 -c）。
    """
    if ctx is None:
        ctx = get_ctx()
    reserve = MAX_OUTPUT
    if isinstance(max_tokens, int) and 0 < max_tokens < 16000:
        reserve = max_tokens + 128
    budget = ctx - reserve - SAFETY
    if budget < 1024:
        budget = 1024

    msgs = [m for m in messages if isinstance(m, dict)]
    # Protect all system messages + the final message; trim the middle.
    sys_msgs = [m for m in msgs if m.get("role") == "system"]
    sys_tok = sum(_msg_tokens(m, url) for m in sys_msgs)
    # Cap total history so prompt eval does not take minutes. system stays intact.
    budget = min(budget, sys_tok + MAX_HISTORY_TOKENS)
    if not msgs:
        return msgs, {"dropped": 0, "before": 0, "after": 0, "budget": budget}

    # Cache each message's token cost ONCE. The old code called total_tokens()
    # inside the drop loop -> O(n^2) HTTP requests; with 1000+ client messages
    # (WorkBuddy replays the whole history) that hung for minutes. Now O(n).
    costs = [_msg_tokens(m, url) for m in msgs]
    before = sum(costs)
    alive = [True] * len(msgs)      # last message and all system msgs stay alive
    running = before
    live_count = len(msgs)

    # Drop oldest non-system messages from the front until under budget.
    guard = 0
    max_guard = len(msgs) * 2 + 10
    while running > budget and live_count > 1 and guard < max_guard:
        guard += 1
        live_idx = [i for i, a in enumerate(alive) if a]
        last_live = live_idx[-1]
        drop_at = None
        for i in live_idx:
            if i == last_live:
                break                      # never drop the final message
            if msgs[i].get("role") != "system":
                drop_at = i
                break
        if drop_at is None:
            break
        # Prefer dropping a user+assistant pair together for coherence.
        rest = [j for j in live_idx if j > drop_at and j != last_live]
        pair = None
        if (msgs[drop_at].get("role") == "user" and rest
                and msgs[rest[0]].get("role") == "assistant"):
            pair = (drop_at, rest[0])
        for k in (pair if pair else (drop_at,)):
            alive[k] = False
            running -= costs[k]
            live_count -= 1

    kept = [m for m, a in zip(msgs, alive) if a]
    after = running
    # If a single final user message still exceeds budget, truncate its text.
    if after > budget and kept:
        last = kept[-1]
        if last.get("role") != "system" and isinstance(last.get("content"), str):
            c = last["content"]
            overhead = running - costs[-1] + 8   # everything except the final message
            notice = "\n（对话过长，更早的内容已省略）"
            notice_tok = token_count(notice, url)
            room = max(256, budget - overhead - notice_tok - 64)  # extra 64 safety
            # binary search the longest prefix that fits
            lo, hi = 0, len(c)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if token_count(c[:mid], url) <= room:
                    lo = mid
                else:
                    hi = mid - 1
            last["content"] = c[:lo] + notice
            after = overhead + token_count(last["content"], url)

    return kept, {
        "dropped": len(msgs) - len(kept),
        "before": before, "after": after, "budget": budget,
        "reserve": reserve, "ctx": ctx,
    }


if __name__ == "__main__":
    # quick self-check with fallback counting (no upstream needed)
    sysp = "人格" * 400 + "记忆" * 700
    msgs = [{"role": "system", "content": sysp}]
    for i in range(200):
        msgs.append({"role": "user", "content": ("用户第%d次询问历史对话细节" % i) * 3})
        msgs.append({"role": "assistant", "content": ("助手第%d次回答：这是一段用于测试的较长回复内容。" % i) * 5})
    msgs.append({"role": "user", "content": "当前问题：你是谁？"})  # real client always ends on user
    out, info = trim(msgs, sysp, url=None)
    print("before=%d after=%d budget=%d dropped=%d" %
          (info["before"], info["after"], info["budget"], info["dropped"]))
    print("first role:", out[0]["role"], "| last:", out[-1]["content"][:30])
    assert out[0]["role"] == "system" and out[-1]["role"] == "user"
    assert info["after"] <= info["budget"], "still over budget!"
    print("SELF-CHECK OK")
