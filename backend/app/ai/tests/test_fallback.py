"""OPENROUTER_FALLBACK_MODEL: a free model is tried once when the paid one can't be used."""
import httpx
import pytest

from app import ai
from app.ai import budget, llm
from .conftest import SENTENCES, FakeOpenRouter, good_question, model_reply
from .test_generate import _good

FREE = "vendor/free-model:free"


def _doc(write):
    return write("c.txt", "\n".join(SENTENCES))


def _rows(quiz_id=None):
    import sqlite3
    c = sqlite3.connect(budget._DB)
    try:
        if quiz_id:
            return c.execute("SELECT model, cost_usd, status FROM ai_calls WHERE quiz_id=? ORDER BY id",
                             (quiz_id,)).fetchall()
        return c.execute("SELECT model, cost_usd, status FROM ai_calls ORDER BY id").fetchall()
    finally:
        c.close()


@pytest.fixture
def fb(monkeypatch):
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODEL", FREE)


def test_budget_exhausted_uses_free_model(write, live, fb, monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.0001")  # too small for any paid call
    fake = live(FakeOpenRouter([(200, model_reply(_good()), 0.0)]))
    quiz = ai.generate_quiz("F1", _doc(write), "txt")
    assert len(quiz.questions) == 8
    assert [r[0] for r in _rows()] == [FREE] and _rows()[0][1] == 0
    assert fake.chat_requests[0]["model"] == FREE
    assert ai.generation_available()  # free fallback keeps new quizzes allowed


def test_402_then_free_model(write, live, fb):
    fake = live(FakeOpenRouter([(402, None, None), (200, model_reply(_good()), 0.0)]))
    quiz = ai.generate_quiz("F2", _doc(write), "txt")
    assert len(quiz.questions) == 8
    assert [m for m, _, _ in _rows()] == [llm.model(), FREE]
    assert fake.chat_requests[1]["model"] == FREE


def test_provider_outage_uses_free_model(write, live, fb):
    fake = live(FakeOpenRouter([(503, None, None)] * 3 + [(200, model_reply(_good()), 0.0)]))
    quiz = ai.generate_quiz("F3", _doc(write), "txt")
    assert len(quiz.questions) == 8
    assert [r[0] for r in _rows()] == [llm.model()] * 3 + [FREE]
    assert fake.chat_requests[-1]["provider"]["require_parameters"] is False


def test_model_not_found_falls_back_but_other_4xx_does_not(write, live, fb):
    live(FakeOpenRouter([(404, None, None), (200, model_reply(_good()), 0.0)]))
    assert len(ai.generate_quiz("F4", _doc(write), "txt").questions) == 8
    live(FakeOpenRouter([(401, None, None)]))  # bad key: the free model would fail too, so don't try
    with pytest.raises(ai.QuizGenerationError) as e:
        ai.generate_quiz("F4b", _doc(write), "txt")
    assert e.value.failure_code == "ai_unavailable"
    assert not any(m == FREE for m, _, _ in _rows("F4b"))  # the bad-key quiz never tried the free model


def test_no_fallback_configured_keeps_old_behaviour(write, live, monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.0001")
    fake = live(FakeOpenRouter([]))
    with pytest.raises(ai.BudgetExhausted):
        ai.generate_quiz("F5", _doc(write), "txt")
    assert fake.chat_requests == [] and not ai.generation_available()


def test_paid_fallback_is_blocked_by_budget(write, live, monkeypatch):
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODEL", "vendor/paid-model")
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.0001")
    fake = live(FakeOpenRouter([]))
    with pytest.raises(ai.BudgetExhausted):
        ai.generate_quiz("F6", _doc(write), "txt")
    assert fake.chat_requests == [] and _rows() == []


def test_model_listed_at_zero_counts_as_free(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-real-key")
    listing = {"data": [{"id": "a/zero", "pricing": {"prompt": "0", "completion": "0", "request": "0"}},
                        {"id": "a/cheap", "pricing": {"prompt": "0", "completion": "0.000001"}}]}
    monkeypatch.setattr(llm, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json=listing)))
    assert llm.is_free("a/zero") and not llm.is_free("a/cheap") and not llm.is_free("a/unknown")


def test_fallback_also_failing_raises_original_code(write, live, fb):
    fake = live(FakeOpenRouter([(402, None, None), (503, None, None), (503, None, None), (503, None, None)]))
    with pytest.raises(ai.BudgetExhausted) as e:
        ai.generate_quiz("F7", _doc(write), "txt")
    assert e.value.failure_code == "budget_exhausted"
    assert len(fake.chat_requests) == 4  # 1 primary + 3 free tries, then stop
    assert all(c == 0 for m, c, _ in _rows() if m == FREE)


def test_no_infinite_retry(write, live, fb):
    fake = live(FakeOpenRouter([(503, None, None)] * 6))
    with pytest.raises(ai.QuizGenerationError) as e:
        ai.generate_quiz("F8", _doc(write), "txt")
    assert e.value.failure_code == "ai_unavailable"
    assert len(fake.chat_requests) == 6  # 3 primary + 3 fallback, never more


def test_fallback_without_time_left_is_not_tried(live, fb):
    import time
    fake = live(FakeOpenRouter([]))
    with pytest.raises(ai.QuizGenerationError):
        llm.chat_json("F9", [{"role": "user", "content": "x"}], {}, 100, deadline=time.monotonic() + 0.5)
    assert fake.chat_requests == []


def test_chat_uses_fallback(write, live, fb, monkeypatch):
    from app.ai import chat
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.0001")
    fake = live(FakeOpenRouter([(200, '{"reply": "Mitochondria make energy.", "in_document": true}', 0.0)]))
    out = chat.reply("F10", "deadpan", _doc(write), "txt", "What do mitochondria do?")
    assert out["paid"] and "energy" in out["reply"]
    assert fake.chat_requests[0]["model"] == FREE
    rows = _rows()
    assert rows == [(FREE, 0.0, "ok")]
    assert ai.quiz_cost("F10")["play"]["total_usd"] == 0
