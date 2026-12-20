# -*- coding: utf-8 -*-
r"""Persona MOD entry — wires the four layers into the skeleton hook bus.

Layers (bottom to top):
  1. Drives (drives.py): 12 emotion/desire state machine — THE CORE.
  2. MoodField (mood_field.py): derived hormones + PAD + mode + felt (pure compute).
  3. EmotionBrain (brain.py): generic OpenAI-compatible soft-task client.
  4. BrainMarrow (brain_marrow.py): C-route tool-intent classifier.

Closed loop:
  on_request  -> score user mood -> apply_deltas -> drive hormone/felt -> inject
  on_response -> light relaxation toward baseline (keep inertia, avoid stacking)
  mood_tick   -> time decay + loneliness growth (absence evolution)

Manifest contract:
  hooks: on_request, on_response, mood_tick
  requires: recall (memory is below persona; persona may ask bus for recall)

Mounting:
  from mod import PersonaMod
  persona = PersonaMod(register_hook=server.register_hook)
  persona.start()   # optional: background mood_tick timer

No persona data bundled — prompts are generic; a specific persona (name, voice,
backstory) is a separate config, never shipped here.
"""
import json
import os
import threading
import time

from drives import Drives, BASELINE, KEYS
import mood_field
from brain import EmotionBrain, parse_json_int
from brain_marrow import BrainMarrow

# Generic sentiment scoring prompt (persona-agnostic).
SCORE_SYS = (
    "Judge the user's willingness to keep chatting and their mood from the message. "
    'Output only JSON: {"score": number}.\n'
    "0~0.2 = dismissive / uninterested / negative (e.g. 'mm', 'ok', 'whatever', '?'); "
    "0.4~0.6 = neutral but responsive; "
    "0.8~1 = happy, engaged, asks follow-ups.\n"
    "Short dismissive replies must score low. JSON only, no explanation."
)

# Map a 0..1 chat-willingness score to a delta on the socially-relevant drives.
# Generic mapping: positive chat -> joy/affection up; dismissive -> yearning/sorrow up.
SCORE_TO_DRIVES = {
    "positive": {"joy": 14, "affection": 4, "curiosity": 2},
    "neutral": {"joy": 1, "affection": 2},
    "negative": {"yearning": 8, "sorrow": 6, "affection": -2},
}


class PersonaMod:
    def __init__(self, register_hook=None, drives_path=None, log=None):
        self.log = log or (lambda m: None)
        self.drives = Drives(path=drives_path, log=self.log).load()
        self.brain = EmotionBrain(log=self.log)
        self.marrow = BrainMarrow(brain=self.brain, log=self.log)
        self._tick_thread = None
        self._tick_stop = threading.Event()
        self.last_score = None
        self.tick_count = 0
        if register_hook:
            register_hook("on_request", self.on_request)
            register_hook("on_response", self.on_response)
            register_hook("mood_tick", self.mood_tick)

    # ---- hooks ----
    def on_request(self, payload):
        """Score the last user message, update drives, inject felt context."""
        try:
            messages = payload.get("messages") or []
            user_text = ""
            for m in reversed(messages):
                if isinstance(m, dict) and m.get("role") == "user":
                    c = m.get("content")
                    user_text = c if isinstance(c, str) else (
                        " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                        if isinstance(c, list) else "")
                    break
            if not user_text:
                return payload
            # 1) score mood (soft task, safe degradation to neutral)
            raw = self.brain.ask(SCORE_SYS, user_text, max_tokens=16, temperature=0.1,
                                 fallback='{"score": 0.5}')
            score = parse_json_int(raw, "score", 50)  # treat as 0..100
            self.last_score = score / 100.0
            # 2) apply to drives
            band = "positive" if score >= 70 else ("negative" if score <= 30 else "neutral")
            self.drives.apply_deltas(SCORE_TO_DRIVES[band])
            self.drives.save()
            # 3) derive felt (pure compute) and inject as a system hint if present
            vals = self.drives.values()
            derived = mood_field.derive(vals)
            felt = derived.get("felt", "") if derived else ""
            if felt:
                hint = "[mood context: %s]" % felt
                messages = list(messages)
                messages.insert(0, {"role": "system", "content": hint})
                payload["messages"] = messages
        except Exception as ex:  # noqa: BLE001
            self.log("[persona] on_request failed, pass through: %s" % ex)
        return payload

    def on_response(self, payload):
        """Light per-turn relaxation toward baseline; persist."""
        try:
            self.drives.relax()
            self.drives.save()
        except Exception as ex:  # noqa: BLE001
            self.log("[persona] on_response failed: %s" % ex)

    def mood_tick(self, now=None):
        """Time-based evolution: decay + loneliness. Call periodically (e.g. 120s)."""
        try:
            now = now or time.time()
            elapsed = (now - self.drives.state["updated_at"]) / 60.0
            if elapsed > 0:
                self.drives.decay(elapsed)
                self.drives.save()
            self.tick_count += 1
        except Exception as ex:  # noqa: BLE001
            self.log("[persona] mood_tick failed: %s" % ex)
        return self.drives.values()

    # ---- brain-marrow C route ----
    def needs_tool(self, user_text):
        """C-route: is this a work instruction? False on any failure."""
        return self.marrow.needs_tool(user_text)

    # ---- background ticker ----
    def start(self, interval=120):
        if self._tick_thread and self._tick_thread.is_alive():
            return
        self._tick_stop.clear()

        def loop():
            while not self._tick_stop.wait(interval):
                self.mood_tick()

        self._tick_thread = threading.Thread(target=loop, daemon=True, name="persona-tick")
        self._tick_thread.start()

    def stop(self):
        self._tick_stop.set()

    def status(self):
        return {
            "drives": self.drives.status(),
            "mood_field": mood_field.status(),
            "brain": self.brain.status(),
            "marrow": self.marrow.status(),
            "last_score": self.last_score,
            "tick_count": self.tick_count,
        }

    # ---- AI control plane ----
    def ai_tools(self):
        return [
            {"name": "persona.status",
             "description": "Inspect the 12 emotion/desire drives, derived hormones/PAD/mode, "
                            "emotion brain and brain-marrow (C-route) status.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status},
            {"name": "persona.needs_tool",
             "description": "Brain-marrow C-route: decide whether a user message is a work "
                            "instruction requiring tools. Returns bool; False on any failure.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string", "description": "the user message to classify"}},
                 "required": ["user_text"]},
             "handler": self.needs_tool},
            {"name": "persona.mood_tick",
             "description": "Advance mood by one time-decay step (also happens automatically "
                            "every 120s). Returns the current drive values.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.mood_tick},
        ]


if __name__ == "__main__":
    import tempfile
    hooks = []
    with tempfile.TemporaryDirectory() as td:
        p = PersonaMod(register_hook=lambda name, fn: hooks.append((name, fn)),
                       drives_path=os.path.join(td, "d.json"))
        assert [n for n, _ in hooks] == ["on_request", "on_response", "mood_tick"]
        # stub brain for deterministic scoring
        p.brain._client = lambda messages, mt, temp: '{"score": 90}'
        payload = {"messages": [{"role": "user", "content": "今天真开心，你怎么样？"}]}
        out = p.on_request(payload)
        assert out["messages"][0]["role"] == "system", "felt hint should be injected"
        assert p.drives.values()["joy"] > BASELINE["joy"], "joy should rise"
        p.on_response(payload)
        p.mood_tick()
        print("hooks:", [n for n, _ in hooks])
        print("joy:", p.drives.values()["joy"], "| score:", p.last_score)
        print("PERSONA MOD SELF-CHECK OK")
