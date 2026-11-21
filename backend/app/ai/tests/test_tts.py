"""Quizmaster voice (xAI TTS): caching, budget guard, ledger, graceful failure. No real network."""
import httpx
import pytest

from app import ai
from app.ai import budget, tts


@pytest.fixture(autouse=True)
def voice_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path / "tts"))
    monkeypatch.setenv("XAI_BUDGET_USD", "1.00")
    monkeypatch.setenv("XAI_API_KEY", "test-not-a-real-key")
    monkeypatch.setattr(tts, "TRANSPORT", httpx.MockTransport(lambda r: pytest.fail(f"unexpected HTTP {r.url}")))


def mock(monkeypatch, status=200, body=b"ID3fake-mp3", calls=None):
    def handler(req):
        if calls is not None:
            calls.append(req)
        return httpx.Response(status, content=body, headers={"content-type": "audio/mpeg"})
    monkeypatch.setattr(tts, "TRANSPORT", httpx.MockTransport(handler))


def play_cost():
    return ai.quiz_cost("q1")["play"]


def test_speak_returns_audio_caches_and_books_cost(monkeypatch):
    calls = []
    mock(monkeypatch, calls=calls)
    a = ai.speak("q1", "quizbeard", "Arr, well done!")
    b = ai.speak("q1", "quizbeard", "Arr, well done!")
    assert a == b == b"ID3fake-mp3"
    assert len(calls) == 1  # second play served from cache, free
    sent = calls[0]
    assert sent.headers["authorization"] == "Bearer test-not-a-real-key"
    body = sent.read().decode()
    assert '"voice_id":"rex"' in body.replace(" ", "") and "Arr, well done!" in body
    pc = play_cost()
    assert pc["calls"] == 1 and pc["total_usd"] == pytest.approx(len("Arr, well done!") * tts.PRICE_PER_CHAR)


def test_mood_adds_speech_tag_and_voice_override(monkeypatch):
    calls = []
    mock(monkeypatch, calls=calls)
    monkeypatch.setenv("XAI_VOICE_DEADPAN", "eve")
    ai.speak("q1", "deadpan", "Wrong.", mood="sad")
    body = calls[0].read().decode()
    assert "[sigh]" in body and "<slow>" in body and '"voice_id":"eve"' in body.replace(" ", "")


def test_no_key_means_no_voice_and_no_call(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY")
    assert ai.voice_available() is False
    with pytest.raises(ai.VoiceUnavailable):
        ai.speak("q1", "deadpan", "Hello.")
    assert play_cost()["calls"] == 0


def test_budget_guard_refuses_before_calling(monkeypatch):
    monkeypatch.setenv("XAI_BUDGET_USD", "0")
    calls = []
    mock(monkeypatch, calls=calls)
    assert ai.voice_available() is False
    with pytest.raises(ai.VoiceUnavailable):
        ai.speak("q1", "deadpan", "Hello.")
    assert calls == []


@pytest.mark.parametrize("status,billed", [(500, True), (429, False), (401, False)])
def test_provider_errors_are_quiet_and_booked_correctly(monkeypatch, status, billed):
    mock(monkeypatch, status=status, body=b"upstream said sk-or-v1-SECRET")
    with pytest.raises(ai.VoiceUnavailable) as e:
        ai.speak("q1", "archivist", "Splendid.")
    assert "SECRET" not in str(e.value)
    pc = play_cost()
    assert pc["calls"] == 1
    assert (pc["total_usd"] > 0) is billed
    with budget._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM ai_reservations").fetchone()[0] == 0  # nothing left reserved


def test_timeout_books_worst_case(monkeypatch):
    def boom(req):
        raise httpx.ReadTimeout("slow", request=req)
    monkeypatch.setattr(tts, "TRANSPORT", httpx.MockTransport(boom))
    with pytest.raises(ai.VoiceUnavailable):
        ai.speak("q1", "archivist", "Splendid.")
    assert play_cost()["total_usd"] > 0


def test_overlong_text_is_trimmed(monkeypatch):
    calls = []
    mock(monkeypatch, calls=calls)
    ai.speak("q1", "quizbeard", "x" * 5000)
    assert len(calls[0].read()) < 1000



def test_symbols_are_not_read_aloud():
    from app.ai.tts import speakable
    assert speakable("You missed Q2 (page 4) and Q5 (lines 3-5).") == "You missed question 2 on page 4 and question 5 on lines 3 to 5."
    assert speakable('The document says (lines 1-1): \u201cCells divide.\u201d') == "The document says on lines 1: Cells divide."
    assert speakable("Rank #2 of 50+ [chuckle]* _ok_") == "Rank 2 of 50 chuckle ok"
