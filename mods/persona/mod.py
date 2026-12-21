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
from forge import PersonaForge, FORGE_SOURCE
from emotion_routes import EmotionRoutes
from disposition import Disposition
from baseliner import Baseliner
from online_clock import OnlineClock
from weak_signal import WeakSignal
from emotion_async import AsyncOffload
from action_audit import ActionAudit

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
    def __init__(self, register_hook=None, drives_path=None, log=None,
                 find_l0=None, replace_l0=None, state_dir=None, audit_sources=None):
        self.log = log or (lambda m: None)
        self.state_dir = state_dir or os.path.join(os.path.dirname(__file__), ".state")
        self.drives = Drives(path=drives_path, log=self.log).load()
        self.brain = EmotionBrain(log=self.log)
        self.marrow = BrainMarrow(brain=self.brain, log=self.log)
        self._brain_call = lambda prompt, system, max_tokens=420: self.brain.ask(
            system, prompt, max_tokens=max_tokens, temperature=0.4)
        self.weak = WeakSignal(brain_call=self._brain_call, keys=KEYS, log=self.log)
        self.routes = EmotionRoutes(
            brain=self.brain, drives=self.drives, keys=KEYS, baseline=BASELINE,
            log=self.log)
        self.disposition = Disposition(
            path=os.path.join(self.state_dir, "disposition.json"),
            satori_path=os.path.join(self.state_dir, "satori.json"),
            baseline=BASELINE, log=self.log)
        self.clock = OnlineClock(path=os.path.join(self.state_dir, "online_clock.json"),
                                 log=self.log)
        self.baseliner = Baseliner(
            brain_call=self._brain_call,
            path=os.path.join(self.state_dir, "persona_baseline.json"),
            log=self.log)
        # Async offload: route-A scoring / route-C gate can run off the reply path.
        # Callers submit via persona_async_submit; default on (NANA_EMO_ASYNC=0 off).
        self.offload = AsyncOffload(log=self.log)
        # Hard-evidence audit: config-driven sources, default empty (no private paths).
        self.audit = ActionAudit(
            sources=audit_sources,
            baseline_path=os.path.join(self.state_dir, "audit_baseline.json"),
            log=self.log)
        self._tick_thread = None
        self._tick_stop = threading.Event()
        self.last_score = None
        self.tick_count = 0
        # Persona forge: writes go through callbacks injected by bootstrap from
        # the skeleton bus (memory services), so MODs never import each other.
        # set_baseline is local: it mutates THIS mod's drives and persists.
        self.forge = PersonaForge(
            find_l0=find_l0, replace_l0=replace_l0,
            set_baseline=self._forge_set_baseline, log=self.log)
        if register_hook:
            register_hook("on_request", self.on_request)
            register_hook("on_response", self.on_response)
            register_hook("mood_tick", self.mood_tick)

    def _forge_set_baseline(self, values):
        applied = self.drives.set_baseline(values)
        self.drives.save()
        return applied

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
            self._last_user_text = user_text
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
        """Light per-turn relaxation; persist; feed the character-ledger (disposition)."""
        try:
            self.drives.relax()
            self.drives.save()
        except Exception as ex:  # noqa: BLE001
            self.log("[persona] on_response failed: %s" % ex)
        # 经历改写人格：每轮收尾用原话 + 情绪 + 本轮回复推性格轴 / 记悟道候选。
        # 全程派生状态、零 token、异常隔离，绝不影响主回复。
        try:
            her_text = ""
            messages = payload.get("messages") or [] if isinstance(payload, dict) else []
            for m in reversed(messages):
                if isinstance(m, dict) and m.get("role") == "assistant":
                    c = m.get("content")
                    her_text = c if isinstance(c, str) else ""
                    break
            self.disposition.observe(
                user_text=getattr(self, "_last_user_text", ""),
                mood_vals=self.drives.values(),
                her_text=her_text,
                online_h=self.clock.online_hours())
        except Exception as ex:  # noqa: BLE001
            self.log("[persona] disposition observe failed: %s" % ex)

    # ---- evolution & emotion routes ----
    def observe_work(self, user_text=None, tool_results=None, her_text=None):
        """Explicitly feed work signals (tool failures) into the character ledger."""
        return self.disposition.observe(
            user_text=user_text, tool_results=tool_results,
            her_text=her_text, online_h=self.clock.online_hours())

    def score_and_commit(self, user_text):
        """Route A: score the user's ORIGINAL message, commit 12-drive deltas."""
        return self.routes.score_and_commit(user_text, weak_fn=self.weak.score)

    def twist_for_logic(self, user_text):
        """Route B: emotionally color the user's message for the logic brain (guarded)."""
        return self.routes.twist_for_logic(user_text)

    def tool_gate_decision(self, user_text):
        """Strict tool gate: 'drop' only on explicit tool=0, else 'keep' (fail-safe)."""
        return self.routes.tool_gate_decision(user_text)

    def free_chat(self, history, user_text):
        """Route: pure chit-chat answered by the cheap/free brain (empty = fallback)."""
        return self.routes.free_chat(history, user_text)

    # ---- async offload (route A / route C off the reply path) ----
    def score_async(self, user_text):
        """Queue route-A scoring in the background; returns immediately."""
        return {"queued": self.offload.submit(self.score_and_commit, user_text,
                                              key=("score", user_text))}

    def gate_async(self, user_text):
        """Queue route-C tool-gate judgment in the background; returns immediately."""
        return {"queued": self.offload.submit(self.tool_gate_decision, user_text,
                                              key=("gate", user_text))}

    def async_status(self):
        return self.offload.status()

    # ---- hard-evidence action audit ----
    def audit_baseline(self):
        """Save a hard-evidence snapshot as the current baseline."""
        snap = self.audit.baseline()
        return {"ok": True, "collected_at": snap["collected_at"],
                "sources": [k for k in snap if k not in ("collected_at", "collected_str")]}

    def audit_report(self):
        """Collect evidence now and diff against the saved baseline."""
        return self.audit.report()

    def audit_status(self):
        return self.audit.status()

    def mood_limit(self):
        return self.routes.mood_limit()

    def maybe_refresh_baseline(self, force=False):
        """Idle: summarize the ledger into a clear personality baseline via the plain brain."""
        ledger = self.disposition._load()
        satori = []
        try:
            if os.path.exists(self.disposition.satori_path):
                satori = json.load(open(self.disposition.satori_path, encoding="utf-8"))
        except Exception:
            pass
        return self.baseliner.maybe_refresh(
            ledger=ledger, satori=satori, online_h=self.clock.online_hours(), force=force)

    def clock_tick(self, model_on=True):
        return self.clock.tick(model_on)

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
            "forge": self.forge.status(),
            "routes": self.routes.status(),
            "disposition": self.disposition.status(),
            "baseliner": self.baseliner.status(),
            "weak_signal": self.weak.status(),
            "online_clock": self.clock.status(),
            "async_offload": self.offload.status(),
            "action_audit": self.audit.status(),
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
            {"name": "persona.forge.check",
             "description": "ONBOARDING FIRST STEP. Check whether this install already has a "
                            "persona identity in L0. On a fresh install it does NOT. Returns "
                            "has_persona + a next_step telling you to ask the user: set a "
                            "persona (questionnaire) or randomize one? Call this right after "
                            "installing before the first real chat.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.forge.check},
            {"name": "persona.forge.questions",
             "description": "Get the persona questionnaire: 4 gender options (male/female/"
                            "apache helicopter/genderless) + 12 questions mapped 1:1 to the "
                            "seven emotions and five desires. Ask the user these, then pass the "
                            "chosen option values to persona.forge.apply.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.forge.questions},
            {"name": "persona.forge.preview",
             "description": "Dry-run: compose a persona from gender + 12 answers WITHOUT writing "
                            "anything. Show the returned identity text to the user for approval "
                            "before calling apply. Values may be numbers or the option labels.",
             "parameters": {"type": "object", "properties": {
                 "gender": {"type": "string", "enum": ["male", "female", "apache", "none"],
                            "description": "chosen gender key"},
                 "answers": {"type": "object", "description": "question key -> chosen value or label"},
                 "name": {"type": "string", "description": "optional name; auto-picked if omitted"}},
                 "required": ["gender", "answers"]},
             "handler": self.forge.preview},
            {"name": "persona.forge.apply",
             "description": "Commit the persona: write the identity into L0 core memory and set "
                            "the 12-drive baseline so it survives restarts and mood decay. "
                            "Use after the user approves a preview.",
             "parameters": {"type": "object", "properties": {
                 "gender": {"type": "string", "enum": ["male", "female", "apache", "none"]},
                 "answers": {"type": "object", "description": "question key -> chosen value or label"},
                 "name": {"type": "string", "description": "optional name"}},
                 "required": ["gender", "answers"]},
             "handler": self.forge.apply},
            {"name": "persona.forge.random",
             "description": "Skip the questionnaire: randomize gender + all 12 answers and "
                            "immediately forge a persona. Use when the user picks 'randomize'.",
             "parameters": {"type": "object", "properties": {
                 "name": {"type": "string", "description": "optional name"}},
                 "required": []},
             "handler": self.forge.random},
            # ---- emotion routes ----
            {"name": "persona.score_and_commit",
             "description": "Route A: score the user's ORIGINAL message with the emotion brain "
                            "and commit the 12-drive deltas. Weak signals only fill uncovered "
                            "dimensions. Call at the start of a turn.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string"}}, "required": ["user_text"]},
             "handler": self.score_and_commit},
            {"name": "persona.twist_for_logic",
             "description": "Route B: color a neutral user message with the current mood before "
                            "feeding the logic brain. Guarded: paths/URLs/long numbers/commands "
                            "are never twisted; pronoun changes or heavy truncation fall back.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string"}}, "required": ["user_text"]},
             "handler": lambda user_text: self.twist_for_logic(user_text)[0]},
            {"name": "persona.tool_gate_decision",
             "description": "Strict tool gate: returns 'drop' ONLY on an explicit tool=0 chit-chat "
                            "verdict, else 'keep' (fail-safe). Never drops work requests on a "
                            "brain failure.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string"}}, "required": ["user_text"]},
             "handler": self.tool_gate_decision},
            {"name": "persona.free_chat",
             "description": "Pure chit-chat answered by the cheap/free emotion brain to save "
                            "logic-brain tokens. Returns empty string if unavailable — then "
                            "fall back to the logic brain. Do not use for work requests.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string"},
                 "history": {"type": "array", "description": "prior messages"}},
                 "required": ["user_text"]},
             "handler": lambda user_text, history=None: self.free_chat(history, user_text)},
            {"name": "persona.mood_limit",
             "description": "Get a word-count / refusal instruction based on current mood "
                            "(high sorrow -> shorter replies or chat-only). Empty = no limit.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.mood_limit},
            # ---- evolution ----
            {"name": "persona.observe_work",
             "description": "Feed work signals (tool failures) into the character ledger so "
                            "experiences gradually reshape personality axes. Zero token.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string"},
                 "tool_results": {"type": "array", "description": "[{ok, name}, ...]"},
                 "her_text": {"type": "string", "description": "own reply, for satori detection"}},
                 "required": []},
             "handler": lambda user_text=None, tool_results=None, her_text=None: self.observe_work(
                 user_text, tool_results, her_text)},
            {"name": "persona.disposition_status",
             "description": "Inspect the character-ledger: 6 personality axes, event count, "
                            "satori candidates, and the current injected disposition segment.",
             "parameters": {"type": "object", "properties": {}},
             "handler": lambda: {"status": self.disposition.status(),
                                 "segment": self.disposition.segment()}},
            {"name": "persona.refresh_baseline",
             "description": "Idle: summarize the character ledger into a clear third-person "
                            "personality baseline using the plain (uncolored) logic brain. "
                            "Only runs when there are new events and enough online hours.",
             "parameters": {"type": "object", "properties": {
                 "force": {"type": "boolean"}}, "required": []},
             "handler": lambda force=False: self.maybe_refresh_baseline(force=force)},
            {"name": "persona.rollback_baseline",
             "description": "Roll the personality baseline back to its previous version.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.baseliner.rollback},
            {"name": "persona.clock_tick",
             "description": "Accumulate one model-online clock tick (call from a watchdog ~30s). "
                            "Personality baseline and satori cooldown use model-online hours, "
                            "not wall-clock time.",
             "parameters": {"type": "object", "properties": {
                 "model_on": {"type": "boolean"}}, "required": []},
             "handler": lambda model_on=True: self.clock.tick(model_on)},
            {"name": "persona.score_async",
             "description": "Queue route-A emotion scoring in the background (off the reply "
                            "critical path). Returns immediately; takes effect next turn. "
                            "Same user_text is deduped while in flight.",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string", "description": "the user's original message"}},
                 "required": ["user_text"]},
             "handler": self.score_async},
            {"name": "persona.gate_async",
             "description": "Queue route-C tool-gate judgment in the background. Returns "
                            "immediately; the gate is fail-safe (keep unless explicit tool=0).",
             "parameters": {"type": "object", "properties": {
                 "user_text": {"type": "string", "description": "the user's original message"}},
                 "required": ["user_text"]},
             "handler": self.gate_async},
            {"name": "persona.async_status",
             "description": "Inspect the background offload queue (submitted/done/failed/deduped).",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.async_status},
            {"name": "persona.audit_baseline",
             "description": "Save a hard-evidence snapshot as baseline (tool logs / file mtimes / "
                            "state files). Sources are configured at mount time; none by default.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.audit_baseline},
            {"name": "persona.audit_report",
             "description": "Collect hard evidence now and diff against the saved baseline. "
                            "Answers 'did it really do X' without trusting self-reports.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.audit_report},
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
        # forge: detect -> preview -> apply -> check baseline persisted
        assert not p.forge.check()["has_persona"], "fresh install has no persona"
        tools = {t["name"] for t in p.ai_tools()}
        assert "persona.forge.check" in tools and "persona.forge.apply" in tools
        answers = {k: 80 for k in KEYS}
        joy_before = p.drives.values()["joy"]
        prev = p.forge.preview("female", answers, name="小满")
        assert prev["ok"] and prev["baseline"]["joy"] == 80
        assert p.drives.values()["joy"] == joy_before, "preview must not write"
        applied = p.forge.apply("female", answers, name="小满")
        assert applied["ok"] and p.drives.baseline()["joy"] == 80
        assert p.drives.values()["joy"] == 80, "apply snaps values onto forged base"
        # async offload: submit scoring, drain, check stats
        r = p.score_async("async test message")
        assert r["queued"] is True, r
        p.offload.drain()
        ast = p.async_status()
        assert ast["done"] >= 1 and ast["submitted"] >= 1, ast
        # action audit: configure a temp source, baseline then change, report delta
        proj = os.path.join(td, "proj")
        os.makedirs(proj, exist_ok=True)
        with open(os.path.join(proj, "a.py"), "w") as f:
            f.write("x=1")
        p2 = PersonaMod(audit_sources=[{"name": "files", "kind": "files", "path": proj}],
                        state_dir=os.path.join(td, "p2"))
        p2.audit_baseline()
        with open(os.path.join(proj, "b.py"), "w") as f:
            f.write("y=2")
        rep = p2.audit_report()
        assert rep["has_baseline"] and rep["sources"]["files"]["delta"]["count"] == 1, rep
        print("hooks:", [n for n, _ in hooks], "| tools:", len(tools))
        print("joy:", p.drives.values()["joy"], "| score:", p.last_score,
              "| forged base:", p.drives.baseline()["joy"])
        print("async:", ast["done"], "done | audit delta:", rep["sources"]["files"]["delta"])
        print("PERSONA MOD SELF-CHECK OK")
