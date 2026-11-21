"""Quizmaster voices via xAI text-to-speech (POST https://api.x.ai/v1/tts, raw MP3 back).

Every line is synthesized once and cached on disk, so replays cost nothing. Each real call
goes through the same budget guard and ledger as text generation (provider "xai", phase "play").
Failures never break play: callers get VoiceUnavailable and simply skip the audio.
"""
import hashlib
import os
import re
from pathlib import Path

import httpx

from . import budget

BASE_URL = "https://api.x.ai/v1"
TRANSPORT = None  # tests swap in httpx.MockTransport
PRICE_PER_CHAR = 15.0 / 1_000_000  # $15 per 1M characters (docs.x.ai pricing)
MAX_CHARS = 400  # quizmaster lines are short; refuse anything longer

# Built-in xAI voices per persona, overridable via env (XAI_VOICE_ARCHIVIST, ...).
VOICES = {"archivist": "atlas", "quizbeard": "rex", "deadpan": "sal"}
# Delivery per persona: speaking speed and a light expressive wrapper (xAI speech tags).
STYLE = {
    "archivist": (0.95, "{t}"),
    "quizbeard": (1.08, "{t}"),
    "deadpan": (0.92, "<slow>{t}</slow>"),
}


class VoiceUnavailable(Exception):
    """No key, budget used up, provider down: play continues without audio."""


def api_key() -> str:
    return os.environ.get("XAI_API_KEY", "").strip()


def available() -> bool:
    return bool(api_key()) and budget.can_afford("xai", MAX_CHARS * PRICE_PER_CHAR)


def _cache_dir() -> Path:
    d = Path(os.environ.get("TTS_CACHE_DIR", "/data/tts"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def voice_for(persona: str) -> str:
    return os.environ.get(f"XAI_VOICE_{persona.upper()}", "").strip() or VOICES.get(persona, "eve")


def speakable(text: str) -> str:
    """What the voice should say: "(page 4)" -> "on page 4", "Q2" -> "question 2", "lines 3-5" -> "lines 3 to 5",
    and brackets, quote marks and symbols dropped, so they are not read out literally."""
    t = re.sub(r"\((pages?|lines?)\s+([^)]*)\)", r" on \1 \2", text, flags=re.I)
    t = re.sub(r"\b(\d+)\s*[-\u2013]\s*\1\b", r"\1", t)                  # "2-2" -> "2"
    t = re.sub(r"\b(\d+)\s*[-\u2013]\s*(\d+)\b", r"\1 to \2", t)          # "3-5" -> "3 to 5"
    t = re.sub(r"\bQ(\d+)\b", r"question \1", t)
    t = re.sub(r"[()\[\]{}\"\u201c\u201d\u2018\u2019*#_|<>+=~^`\\/]", " ", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def speak(quiz_id: str, persona: str, text: str, mood: str = "") -> bytes:
    """MP3 bytes for one quizmaster line. Cached per (voice, styled text)."""
    text = speakable(text)[:MAX_CHARS]
    if not text:
        raise VoiceUnavailable("empty")
    speed, wrap = STYLE.get(persona, (1.0, "{t}"))
    styled = wrap.format(t=text)
    if mood == "happy":
        styled = "[chuckle] " + styled
    elif mood == "sad":
        styled = "[sigh] " + styled
    voice = voice_for(persona)
    path = _cache_dir() / (hashlib.sha256(f"{voice}|{speed}|{styled}".encode()).hexdigest() + ".mp3")
    if path.exists() and path.stat().st_size > 0:
        return path.read_bytes()
    if not api_key():
        raise VoiceUnavailable("no key")

    cost = len(styled) * PRICE_PER_CHAR
    try:
        rid = budget.reserve("xai", quiz_id, "play", f"tts:{voice}", cost)
    except Exception as e:  # BudgetExhausted
        raise VoiceUnavailable("budget") from e
    status, booked = "error", 0.0
    try:
        with httpx.Client(base_url=BASE_URL, transport=TRANSPORT, timeout=httpx.Timeout(20.0, connect=5.0)) as c:
            r = c.post("/tts", headers={"Authorization": f"Bearer {api_key()}"},
                       json={"text": styled, "voice_id": voice, "language": "auto", "speed": speed})
        if r.status_code != 200 or not r.content:
            status = f"http_{r.status_code}"
            # 4xx means the request was refused before synthesis; 5xx may have been billed.
            booked = cost if r.status_code >= 500 else 0.0
            raise VoiceUnavailable(status)
        status, booked = "ok", cost
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(r.content)
        tmp.replace(path)
        return r.content
    except httpx.TimeoutException as e:
        status, booked = "timeout", cost
        raise VoiceUnavailable("timeout") from e
    except httpx.HTTPError as e:
        status = "network_error"
        raise VoiceUnavailable("network") from e
    finally:
        # Charged per input character; xAI returns no usage field, so cost is computed.
        budget.settle(rid, tokens_in=len(styled), tokens_out=0, cost=booked, cost_source="computed", status=status)
