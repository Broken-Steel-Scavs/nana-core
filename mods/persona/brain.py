# -*- coding: utf-8 -*-
r"""Emotion brain client — generic OpenAI-compatible, local-first with graceful fallback.

Design (matches the persona MOD contract):
  - Default backend: the local gateway (PERSONA_BRAIN_URL=http://127.0.0.1:8090/v1).
    No API key needed -> the emotion brain degrades to the local model automatically.
  - Optional: point at a free cloud source (e.g. Zhipu GLM-4-Flash) by setting
    PERSONA_BRAIN_URL / PERSONA_BRAIN_MODEL / PERSONA_BRAIN_KEY. Recommended in README.
  - Concurrency gate + minimum interval + retries, avoiding 429 storms.
  - Any failure -> safe degradation (empty string / False / neutral), never raises.

This module contains NO persona data — all prompts are generic and passed in by
callers (mod.py / brain_marrow.py). It is a pure transport + safety layer.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8090/v1"
DEFAULT_MODEL = "local"
MAX_CONCURRENT = 3
MIN_INTERVAL = 0.35
TIMEOUT = 8
RETRIES = 1


def _cfg():
    url = os.environ.get("PERSONA_BRAIN_URL", DEFAULT_URL).strip().rstrip("/")
    model = os.environ.get("PERSONA_BRAIN_MODEL", DEFAULT_MODEL).strip()
    key = os.environ.get("PERSONA_BRAIN_KEY", "").strip()
    return url, model, key


class EmotionBrain:
    def __init__(self, log=None, client=None):
        self.log = log or (lambda m: None)
        self._client = client  # injectable: (messages, max_tokens, temperature) -> str
        self._sem = threading.Semaphore(MAX_CONCURRENT)
        self._last_call = 0.0
        self._call_lock = threading.Lock()
        self.calls = 0
        self.fails = 0
        self.rate_limited = 0

    @property
    def available(self):
        url, _model, _key = _cfg()
        return bool(self._client) or bool(url)

    @property
    def model(self):
        return _cfg()[1]

    def _chat(self, messages, max_tokens=64, temperature=0.3):
        """One chat completion; returns content string. Raises on failure."""
        if not self.available:
            raise RuntimeError("emotion brain unavailable")
        url, model, key = _cfg()
        payload = json.dumps({
            "model": model, "messages": messages,
            "max_tokens": max_tokens, "temperature": temperature,
        }, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key

        def do_request():
            last = None
            for attempt in range(RETRIES + 1):
                try:
                    if self._client is not None:
                        return self._client(messages, max_tokens, temperature)
                    req = urllib.request.Request(
                        url + "/chat/completions", data=payload,
                        headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                        body = json.loads(r.read().decode("utf-8"))
                    return body["choices"][0]["message"]["content"]
                except urllib.error.HTTPError as e:
                    last = "HTTP %s" % e.code
                    if e.code == 429:
                        self.rate_limited += 1
                    if e.code in (400, 401, 403, 429):
                        break  # non-retryable
                except Exception as ex:  # noqa: BLE001
                    last = "%s: %s" % (type(ex).__name__, str(ex)[:80])
                if attempt < RETRIES:
                    time.sleep(0.6)
            raise RuntimeError(last or "unknown error")

        with self._sem:
            with self._call_lock:
                gap = time.time() - self._last_call
                if gap < MIN_INTERVAL:
                    time.sleep(MIN_INTERVAL - gap)
                self._last_call = time.time()
            out = do_request()
            self.calls += 1
            return out

    def ask(self, system, user_text, max_tokens=64, temperature=0.3, fallback=""):
        """Generic soft task. Safe: returns fallback on any error."""
        try:
            return self._chat([
                {"role": "system", "content": system},
                {"role": "user", "content": (user_text or "").strip()},
            ], max_tokens=max_tokens, temperature=temperature)
        except Exception as ex:  # noqa: BLE001
            self.fails += 1
            self.log("[persona.brain] soft task failed, fallback: %s" % ex)
            return fallback

    def status(self):
        url, model, key = _cfg()
        return {
            "available": self.available,
            "url": url, "model": model,
            "auth": "key" if key else "none (local / free source)",
            "calls": self.calls, "fails": self.fails,
            "rate_limited": self.rate_limited, "max_concurrent": MAX_CONCURRENT,
        }


def parse_json_int(raw, key, default=0):
    """Tolerant parse of a JSON int from a model reply (handles fences/spaces)."""
    if not raw:
        return default
    txt = str(raw).strip()
    i, j = txt.find("{"), txt.rfind("}")
    candidates = []
    if i >= 0 and j > i:
        candidates.append(txt[i:j + 1])
    compact = txt.replace(" ", "").strip().strip("`").strip()
    if compact.startswith("{") and compact.endswith("}"):
        candidates.append(compact)
    for c in candidates:
        try:
            return int(json.loads(c).get(key, default))
        except Exception:  # noqa: BLE001
            pass
    return default


if __name__ == "__main__":
    b = EmotionBrain()
    s = b.status()
    print("brain status:", json.dumps(s, ensure_ascii=False))
    print("parse_json_int('{tool:1 style}'):",
          parse_json_int('result: {"tool": 1}', "tool"))
    print("BRAIN SELF-CHECK OK")
