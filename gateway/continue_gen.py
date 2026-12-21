# -*- coding: utf-8 -*-
r"""Anti-truncation continuation logic (skeleton layer, zero persona, pure functions).

Problem: when the upstream model hits max_tokens, finish_reason=length and the reply
is cut mid-sentence. This module provides the pure logic to detect and repair that:

  Non-stream: ensure_budget / is_truncated / build_continue_payload / merge_responses
  Stream:     is_probe / frames_from_bytes / split_at_finish / analyze_stream /
              sse_delta / sse_done

Design choices (kept from the battle-tested original):
  - max_tokens is a ceiling, not a fixed cost: raising a too-low value is nearly free.
  - Probe requests (max_tokens <= PROBE_MAX) must be respected -- don't make a
    health check wait through a full generation.
  - Non-stream can merge continuation; stream deltas already pushed can't be taken
    back, so stream relies on a raised ceiling (callers may re-infer on length).
  - tool_calls truncation is NOT merged here (half JSON needs a full re-generation);
    has_tool_calls() lets the caller skip continuation in that case.

No IO, no network, no persona data. Generalized from a client-specific module;
the actual network continuation is the caller's job (see server._proxy).
"""
import copy
import json

PROBE_MAX = 16
FLOOR = 1024
MAX_ROUNDS = 3
CONTINUE_HINT = "（把刚才没说完的话接着说完，不要重复已经说过的部分，直接继续。）"
TRUNC_REASONS = ("length", "max_tokens", "model_length")


# ---------------- non-stream ----------------

def ensure_budget(body):
    """Raise a too-low max_tokens in-place. Returns the value actually used.

    - missing / None / non-positive -> FLOOR
    - <= PROBE_MAX                  -> respect (probe)
    - PROBE_MAX < x < FLOOR         -> raise to FLOOR
    - >= FLOOR                      -> respect
    """
    if not isinstance(body, dict):
        return None
    mt = body.get("max_tokens")
    if mt is None:
        body["max_tokens"] = FLOOR
        return FLOOR
    if isinstance(mt, bool):
        mt = int(mt)
    if not isinstance(mt, (int, float)):
        body["max_tokens"] = FLOOR
        return FLOOR
    mt = int(mt)
    if mt <= 0:
        body["max_tokens"] = FLOOR
        return FLOOR
    if mt <= PROBE_MAX:
        return mt
    if mt < FLOOR:
        body["max_tokens"] = FLOOR
        return FLOOR
    return mt


def is_truncated(obj):
    """Non-stream response truncated by max_tokens?"""
    if not isinstance(obj, dict):
        return False
    choices = obj.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        return False  # n>1 is semantically complex, skip
    return (choices[0].get("finish_reason") or "").lower() in TRUNC_REASONS


def has_tool_calls(obj):
    """Non-stream response carries tool calls (skip continuation)."""
    try:
        return bool(obj["choices"][0].get("message", {}).get("tool_calls"))
    except Exception:
        return False


def content_of(obj):
    """Text of choices[0].message.content."""
    try:
        return obj["choices"][0].get("message", {}).get("content") or ""
    except Exception:
        return ""


def build_continue_payload(payload, partial_text):
    """Build a 'continue' request from an already-injected payload.

    Appends the partial assistant turn + a user hint. Strips tool definitions:
    a plain-text continuation with tools only induces more tool calls.
    """
    out = copy.deepcopy(payload)
    msgs = out.get("messages")
    if not isinstance(msgs, list):
        msgs = []
    out["messages"] = msgs + [
        {"role": "assistant", "content": partial_text},
        {"role": "user", "content": CONTINUE_HINT},
    ]
    out.pop("tools", None)
    out.pop("tool_choice", None)
    return out


def merge_responses(first, second):
    """Merge a continuation response back into the first. Keeps first's metadata."""
    out = copy.deepcopy(first)
    try:
        out["choices"][0].setdefault("message", {})["role"] = "assistant"
        out["choices"][0]["message"]["content"] = content_of(first) + content_of(second)
        out["choices"][0]["finish_reason"] = second["choices"][0].get("finish_reason", "stop")
    except Exception:
        return out
    try:
        u1 = first.get("usage") or {}
        u2 = second.get("usage") or {}
        if u1 and u2:
            out["usage"] = {
                k: (u1.get(k, 0) or 0) + (u2.get(k, 0) or 0)
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                if k in u1 or k in u2
            }
    except Exception:
        pass
    return out


def continue_nonstream(payload, fetch, max_rounds=MAX_ROUNDS, first_obj=None):
    """Run non-stream continuation loop. `fetch(payload)->dict` does the network call.

    Pass `first_obj` if the caller already fetched the first response, to avoid a
    duplicate upstream request. Returns (merged_obj, rounds_done). Never raises
    for continuation logic; a fetch failure leaves the last good obj intact.
    """
    obj = first_obj if first_obj is not None else fetch(payload)
    rounds = 0
    while (rounds < max_rounds and is_truncated(obj) and not has_tool_calls(obj)):
        try:
            cp = build_continue_payload(payload, content_of(obj))
            nxt = fetch(cp)
            obj = merge_responses(obj, nxt)
            rounds += 1
        except Exception:  # noqa: BLE001
            break
    return obj, rounds


# ---------------- stream ----------------

def is_probe(payload):
    """Probe request (tiny max_tokens) -- skip continuation."""
    mt = (payload or {}).get("max_tokens")
    return isinstance(mt, (int, float)) and not isinstance(mt, bool) and 0 < mt <= PROBE_MAX


def frames_from_bytes(buf):
    """Extract complete SSE data frames from a byte chunk. Returns (frames, residual)."""
    text = buf.decode("utf-8", errors="ignore") if isinstance(buf, bytes) else str(buf)
    parts = text.split("\n\n")
    residual = parts.pop() if parts else text
    frames = []
    for part in parts:
        for line in part.split("\n"):
            line = line.strip()
            if not line.startswith("data:"):
                continue
            pl = line[5:].strip()
            if pl == "[DONE]":
                frames.append({"_done": True})
                continue
            try:
                frames.append(json.loads(pl))
            except (ValueError, TypeError):
                pass
    return frames, residual.encode("utf-8")


def split_at_finish(chunk_bytes):
    """Split an SSE chunk at the first frame with a real finish_reason.

    Returns None if no complete finish frame in this chunk. finish_reason:null is
    a normal delta frame and must never be treated as a finish.
    """
    text = chunk_bytes.decode("utf-8", errors="ignore")
    pos = 0
    while True:
        end = text.find("\n\n", pos)
        if end < 0:
            break
        block = text[pos:end]
        is_finish = False
        for line in block.split("\n"):
            line = line.strip()
            if line.startswith("data:") and "finish_reason" in line:
                import re
                if re.search(r'"finish_reason"\s*:\s*null', line):
                    continue
                is_finish = True
                break
        if is_finish:
            head_len = len(text[:pos].encode("utf-8"))
            return chunk_bytes[:head_len], chunk_bytes[head_len:]
        pos = end + 2
    return None


def delta_content(frame):
    """delta.content text from an SSE frame; '' otherwise."""
    if not isinstance(frame, dict):
        return ""
    for ch in (frame.get("choices") or []):
        d = ch.get("delta") or {}
        if isinstance(d, dict) and isinstance(d.get("content"), str):
            return d["content"]
    return ""


def finish_reason(frame):
    """Lowercased finish_reason from an SSE frame; '' if none."""
    if not isinstance(frame, dict):
        return ""
    for ch in (frame.get("choices") or []):
        fr = ch.get("finish_reason")
        if fr:
            return str(fr).lower()
    return ""


def stream_has_tool_calls(frame):
    """Does an SSE frame contain tool calls?"""
    if not isinstance(frame, dict):
        return False
    for ch in (frame.get("choices") or []):
        d = ch.get("delta") or {}
        if isinstance(d, dict) and d.get("tool_calls"):
            return True
    return False


def analyze_stream(all_text):
    """Analyze a full cached SSE text for the final decision.

    Returns {truncated, tool_calls, text, last_id, last_model}.
    """
    truncated = tool_calls = False
    chunks = []
    last_id = last_model = ""
    raw = all_text if isinstance(all_text, bytes) else str(all_text).encode("utf-8")
    frames, _ = frames_from_bytes(raw)
    for fr in frames:
        if fr.get("_done"):
            continue
        if finish_reason(fr) in TRUNC_REASONS:
            truncated = True
        if stream_has_tool_calls(fr):
            tool_calls = True
        c = delta_content(fr)
        if c:
            chunks.append(c)
        if isinstance(fr, dict):
            last_id = fr.get("id") or last_id
            last_model = fr.get("model") or last_model
    return {"truncated": truncated, "tool_calls": tool_calls,
            "text": "".join(chunks), "last_id": last_id, "last_model": last_model}


def sse_delta(text, rid="", model="", finish=None):
    """Wrap a text fragment into an OpenAI-compatible SSE data frame (bytes)."""
    delta = {}
    if finish is None and text:
        delta["content"] = text
    obj = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
           "object": "chat.completion.chunk"}
    if rid:
        obj["id"] = rid
    if model:
        obj["model"] = model
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def sse_done():
    return b"data: [DONE]\n\n"


# ---------------- self test ----------------
if __name__ == "__main__":
    cases = [({}, FLOOR), ({"max_tokens": None}, FLOOR), ({"max_tokens": 1}, 1),
             ({"max_tokens": 16}, 16), ({"max_tokens": 17}, FLOOR),
             ({"max_tokens": 4096}, 4096), ({"max_tokens": "bad"}, FLOOR),
             ({"max_tokens": 0}, FLOOR)]
    for body, want in cases:
        assert ensure_budget(body) == want, (body, ensure_budget(body), want)
    assert is_truncated({"choices": [{"finish_reason": "length"}]}) is True
    assert is_truncated({"choices": [{"finish_reason": "stop"}]}) is False
    assert is_truncated({"choices": [{"finish_reason": "length"}, {}]}) is False

    payload = {"messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "Q"}],
               "tools": [{"x": 1}], "max_tokens": 1024}
    cp = build_continue_payload(payload, "half")
    assert [m["role"] for m in cp["messages"]] == ["system", "user", "assistant", "user"]
    assert "tools" not in cp and payload["messages"][-1]["content"] == "Q"

    a = {"id": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": "A"},
                                 "finish_reason": "length"}],
         "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
    b = {"id": "y", "choices": [{"index": 0, "message": {"role": "assistant", "content": "B"},
                                 "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}}
    m = merge_responses(a, b)
    assert m["id"] == "x" and m["choices"][0]["message"]["content"] == "AB"
    assert m["usage"]["completion_tokens"] == 13

    # non-stream loop via fake fetch
    seq = [a, b]
    merged, rounds = continue_nonstream(payload, lambda _p: seq.pop(0))
    assert merged["choices"][0]["message"]["content"] == "AB" and rounds == 1

    raw = ('data: {"choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":null}],"id":"x","model":"m"}\n\n'
           'data: {"choices":[{"index":0,"delta":{},"finish_reason":"length"}],"id":"x"}\n\n'
           'data: [DONE]\n\n')
    an = analyze_stream(raw)
    assert an["truncated"] and an["text"] == "hi" and an["last_id"] == "x", an
    assert is_probe({"max_tokens": 1}) and not is_probe({"max_tokens": 16384})
    full = (b'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"length"}],"id":"x"}\n\n'
            b'data: [DONE]\n\n')
    cut = split_at_finish(full)
    assert cut and b'"length"' not in cut[0] and b'"length"' in cut[1]
    assert split_at_finish(b'data: {"choices":[{"delta":{"content":"a"},"finish_reason":nu') is None
    assert split_at_finish(b'data: {"choices":[{"delta":{"content":"a"},"finish_reason":null}]}\n\n') is None
    d = sse_delta("x", "id", "m")
    assert d.startswith(b"data: ") and sse_done() == b"data: [DONE]\n\n"
    print("CONTINUE-GEN SELF-CHECK OK")
