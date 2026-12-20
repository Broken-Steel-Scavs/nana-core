# -*- coding: utf-8 -*-
r"""World-seed feeder — give an agent fresh "outside world" material.

Problem it solves: an agent that only reflects on its own memory/past chews
the same cud forever. This module supplies a fourth thread — "the outside
world" — a short, safe, non-sensitive curiosity nugget injected into its
stream so it occasionally wonders, explores, grows.

Two sources (combined):
  1. Offline curiosity library — built-in life/science/nature/food/travel
     trivia, never runs dry, zero network, zero tokens.
  2. Optional low-frequency online refresh — pull headlines/weather, filter
     out sensitive topics, keep only life/tech/culture/fun. Failure silently
     falls back to offline; never blocks the hot loop.

Interface:
  world_seed()  -> one injectable line, or "" on any failure
  refresh()     -> low-frequency online refresh (caller schedules it)
  status()      -> debug

Env:
  WORLD_ONLINE=0  disable online (offline library only)
  WORLD_REFRESH_SEC  refresh interval (default 1200)
"""
import os
import random
import time

WORLD_ONLINE = os.environ.get("WORLD_ONLINE", "0") == "1"  # default offline-only (safe)
REFRESH_SEC = int(os.environ.get("WORLD_REFRESH_SEC", "1200"))
_rng = random.Random()
_last_refresh = 0.0
_online_pool = []

# Offline curiosity library — generic, safe, no real personal data.
OFFLINE = [
    "Penguins have a knee hidden under their feathers, so they look jointless.",
    "A snail's teeth are on its tongue — thousands of them, more than a shark.",
    "Honey almost never spoils; edible honey was found in ancient tombs.",
    "Octopuses have three hearts and blue blood, and can open jars and recognize faces.",
    "Bananas are berries, but strawberries aren't — botany defies common sense.",
    "The light from the sun takes 8 minutes to reach you — you see the past.",
    "Trees share nutrients and messages through fungal networks underground.",
    "Sea otters hold hands while sleeping so they don't drift apart.",
    "Snowflakes are mostly hexagonal because water crystallizes that way.",
    "If Earth were a billiard ball, Jupiter would be about the size of a watermelon.",
    "Dolphins sleep with half their brain awake to keep breathing and alert.",
    "Caffeine occupies adenosine receptors — it blocks tiredness signals, not removes fatigue.",
    "A day compresses to 24 hours: human civilization is under the last minute.",
    "Giraffes have seven neck vertebrae, same as humans — just much longer.",
    "Rain's earthy smell is geosmin, made by actinomycetes; humans detect it exquisitely.",
    "Bamboo can grow nearly a meter a day — among the fastest-growing plants.",
    "Whale songs carry for hundreds of kilometers; pods have distinct dialects.",
    "Your small intestine, if flattened, is about the size of a tennis court.",
]

# Sensitive-topic filter for any online-sourced text (life/tech/culture/fun only).
_BLOCK = (
    "president", "election", "congress", "senate", "prime minister", "cabinet",
    "war", "military", "missile", "nuclear", "attack", "炸", "战争", "导弹",
    "选举", "总统", "国会", "内阁", "death", "killed", "casualty", "crash",
    "scandal", "arrest", "lawsuit", "sanction", "ceasefire", "geopolit",
)
_ALLOW = ("tech", "science", "nature", "culture", "food", "travel", "fun",
          "科技", "自然", "文化", "美食", "旅行", "趣味", "生活")


def _safe(text):
    low = str(text or "").lower()
    if any(b.lower() in low for b in _BLOCK):
        return False
    return True


def refresh(fetcher=None):
    """Low-frequency online refresh. `fetcher()` -> list[str] of candidate lines.

    Caller provides the fetcher (network stays out of this module's core).
    Failure / sensitive lines are silently dropped. Returns count accepted.
    """
    global _last_refresh, _online_pool
    if not WORLD_ONLINE or not callable(fetcher):
        return 0
    now = time.time()
    if now - _last_refresh < REFRESH_SEC:
        return 0
    _last_refresh = now
    try:
        kept = [s.strip() for s in (fetcher() or [])
                if isinstance(s, str) and 6 <= len(s.strip()) <= 200 and _safe(s)]
        if kept:
            _online_pool = kept[:50]
    except Exception:
        pass  # offline library always covers
    return len(_online_pool)


def world_seed():
    """Return one injectable line, or "" on any failure."""
    try:
        pool = OFFLINE + _online_pool
        if not pool:
            return ""
        line = _rng.choice(pool)
        return "[Outside world] " + line
    except Exception:
        return ""


def status():
    return {"online": WORLD_ONLINE, "offline_count": len(OFFLINE),
            "online_count": len(_online_pool), "refresh_sec": REFRESH_SEC,
            "last_refresh": _last_refresh}


if __name__ == "__main__":
    print("world_seed:", world_seed())
    print("status:", status())
    assert world_seed().startswith("[Outside world]")
    print("WORLD SELF-CHECK OK")
