import json
import sqlite3
import threading

import pytest

from app import ai
from app.ai import budget
from .conftest import SENTENCES, FakeOpenRouter, good_question, model_reply


def test_reserve_refuses_before_limit(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.10")
    monkeypatch.setenv("AI_BUDGET_SAFETY_USD", "0.01")
    r = budget.reserve("openrouter", "q", "make", "m", 0.05)
    budget.settle(r, tokens_in=1, tokens_out=1, cost=0.03, cost_source="provider", status="ok")
    budget.reserve("openrouter", "q", "make", "m", 0.05)  # 0.03 spent + 0.05 + 0.01 margin <= 0.10
    with pytest.raises(ai.BudgetExhausted):
        budget.reserve("openrouter", "q", "make", "m", 0.02)  # 0.08 committed + 0.02 + 0.01 > 0.10


def test_concurrent_reservations_never_overshoot(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "1.00")
    monkeypatch.setenv("AI_BUDGET_SAFETY_USD", "0")
    ok, refused = [], []
    barrier = threading.Barrier(40)

    def worker():
        barrier.wait()
        try:
            ok.append(budget.reserve("openrouter", "q", "make", "m", 0.1))
        except ai.BudgetExhausted:
            refused.append(1)

    threads = [threading.Thread(target=worker) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 10 and len(refused) == 30


def test_provider_reported_remaining_wins_when_lower(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "5.00")
    monkeypatch.setenv("AI_BUDGET_SAFETY_USD", "0.01")
    budget.set_provider_remaining("openrouter", 0.20)  # evaluator's key already mostly spent
    r = budget.reserve("openrouter", "q", "make", "m", 0.1)
    budget.settle(r, tokens_in=1, tokens_out=1, cost=0.15, cost_source="provider", status="ok")
    # spent since the report counts against it: 0.20 - 0.15 = 0.05 left
    summary = ai.costs_summary()
    orr = summary["providers"][0]
    assert orr["provider"] == "openrouter" and orr["remaining_usd"] == pytest.approx(0.05)
    assert orr["provider_reported_remaining_usd"] == 0.20 and orr["spent_usd"] == 0.15
    with pytest.raises(ai.BudgetExhausted):
        budget.reserve("openrouter", "q", "make", "m", 0.05)


def test_key_limit_fetched_and_blocks_generation(write, live, monkeypatch):
    fake = live(FakeOpenRouter([], key_remaining=0.001))
    with pytest.raises(ai.BudgetExhausted):
        ai.generate_quiz("B1", write("c.txt", "\n".join(SENTENCES)), "txt")
    assert fake.chat_requests == []  # refused before calling the model
    assert ai.generation_available() is False
    s = ai.costs_summary()
    assert s["providers"][0]["blocked"] is True and s["providers"][0]["provider_reported_remaining_usd"] == 0.001


def test_local_budget_blocks_generation(write, live, monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.001")
    fake = live(FakeOpenRouter([]))
    assert ai.generation_available() is False
    with pytest.raises(ai.BudgetExhausted):
        ai.generate_quiz("B2", write("c.txt", "\n".join(SENTENCES)), "txt")
    assert fake.chat_requests == []


def test_costs_summary_shape(write, live):
    qs = [good_question(SENTENCES[i], max(SENTENCES[i].split(), key=len).strip(".,"), i) for i in range(6)]
    live(FakeOpenRouter([(200, model_reply(qs), 0.004)], key_remaining=4.2))
    ai.generate_quiz("C1", write("c.txt", "\n".join(SENTENCES)), "txt")
    s = ai.costs_summary()
    assert s["ai_mode"] == "live" and s["quizzes_made"] == 1 and s["avg_make_usd"] == 0.004
    orr, xai = s["providers"]
    assert orr == {"provider": "openrouter", "spent_usd": 0.004, "budget_usd": 1.5,
                   "provider_reported_remaining_usd": 4.2, "remaining_usd": 1.496, "blocked": False,
                   "daily_limit_usd": None, "spent_today_usd": 0.004}
    assert xai == {"provider": "xai", "spent_usd": 0, "budget_usd": 1.5, "provider_reported_remaining_usd": None,
                   "remaining_usd": 1.5, "blocked": False, "daily_limit_usd": None, "spent_today_usd": 0}
    assert ai.generation_available() is True


def test_init_is_idempotent_and_books_stale_reservations(tmp_path):
    db = str(tmp_path / "test.db")
    budget.reserve("openrouter", "Q", "make", "m", 0.07)  # process "crashes" mid-call
    ai.init(db)
    ai.init(db)
    assert ai.quiz_cost("Q")["make"]["total_usd"] == 0.07


def test_stub_mode_health():
    assert ai.ai_mode() == "stub" and ai.generation_available() is True
    assert ai.PERSONAS[2]["id"] == ai.DEFAULT_PERSONA == "deadpan"


def test_missing_cost_booked_from_tokens_or_worst_case(write, live, monkeypatch):
    import httpx
    from .conftest import FakeOpenRouter, model_reply, good_question, SENTENCES
    good = [good_question(SENTENCES[i], w, i) for i, w in enumerate(
        ["power", "genetic material", "proteins", "sunlight", "entry control", "enzymes"])]

    class NoCost(FakeOpenRouter):
        def __call__(self, request):
            r = super().__call__(request)
            if request.url.path.endswith("/chat/completions"):
                body = json.loads(r.content)
                body["usage"].pop("cost")
                return httpx.Response(r.status_code, json=body)
            return r
    live(NoCost([(200, model_reply(good), None)]))
    ai.generate_quiz("NC", write("c.txt", "\n".join(SENTENCES)), "txt")
    # 1000 in x 1e-7 + 500 out x 5e-7 from /models pricing
    assert ai.quiz_cost("NC")["make"]["total_usd"] == pytest.approx(0.00035)

    live(FakeOpenRouter([httpx.ReadError("reset")]))
    with pytest.raises(ai.QuizGenerationError):
        ai.generate_quiz("RE", write("d.txt", "\n".join(SENTENCES)), "txt")
    assert ai.quiz_cost("RE")["make"]["total_usd"] > 0.001  # worst case booked


def test_init_marks_processing_interrupted(tmp_path):
    db = str(tmp_path / "test.db")
    budget.record_quiz("P", "live", "processing")
    ai.init(db)
    c = sqlite3.connect(db)
    assert c.execute("SELECT status FROM ai_quizzes WHERE quiz_id='P'").fetchone()[0] == "interrupted"


def test_daily_share_caps_spend_per_day(monkeypatch):
    """With AI_DAILY_BUDGET_SHARE=0.25 of $1, a day can spend $0.25: the guard refuses before that
    and says the daily cap (not the total budget) is the limit."""
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "1.00")
    monkeypatch.setenv("AI_BUDGET_SAFETY_USD", "0")
    monkeypatch.setenv("AI_DAILY_BUDGET_SHARE", "0.25")
    rid = budget.reserve("openrouter", "D", "make", "m", 0.20)
    budget.settle(rid, tokens_in=1, tokens_out=1, cost=0.20, cost_source="computed", status="ok")
    assert budget.can_afford("openrouter", 0.05) and not budget.can_afford("openrouter", 0.06)
    with pytest.raises(ai.BudgetExhausted):
        budget.reserve("openrouter", "D", "make", "m", 0.06)
    assert ai.budget_scope() == "daily"
    orr = ai.costs_summary()["providers"][0]
    assert orr["daily_limit_usd"] == 0.25 and orr["spent_today_usd"] == 0.2 and orr["remaining_usd"] == 0.05
    monkeypatch.setenv("AI_DAILY_BUDGET_SHARE", "1")  # off: the total budget is the only limit again
    assert budget.can_afford("openrouter", 0.5) and ai.budget_scope() == "total"


def test_tiny_total_budget_is_not_called_a_daily_limit(monkeypatch):
    """When even the whole budget can't pay for the next quiz, the message must not say "try again tomorrow"."""
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.0001")
    monkeypatch.setenv("AI_DAILY_BUDGET_SHARE", "0.25")
    assert ai.budget_scope() == "total"


def test_quiz_breakdown_per_phase_and_provider(write, live, monkeypatch):
    """The cost page's numbers come straight from the ledger: cost per phase, calls, tokens and voice characters."""
    monkeypatch.setenv("XAI_BUDGET_USD", "1")
    qs = [good_question(SENTENCES[i], max(SENTENCES[i].split(), key=len).strip(".,"), i) for i in range(6)]
    live(FakeOpenRouter([(200, model_reply(qs), 0.004)]))
    ai.generate_quiz("BK1", write("c.txt", "\n".join(SENTENCES)), "txt")
    rid = budget.reserve("xai", "BK1", "play", "atlas", 0.01)
    budget.settle(rid, tokens_in=120, tokens_out=0, cost=0.0018, cost_source="computed", status="ok")
    rid = budget.reserve("openrouter", "BK1", "play", "m", 0.01)
    budget.settle(rid, tokens_in=0, tokens_out=0, cost=0.0, cost_source="none", status="http_429")
    b = ai.cost_breakdown()["BK1"]
    assert b["make_usd"] == 0.004 and b["play_usd"] == 0.0018 and b["total_usd"] == 0.0058
    assert b["calls"] == 3 and b["failed_calls"] == 1 and b["voice_chars"] == 120
    assert b["tokens_in"] == 1000 and b["tokens_out"] == 500 and "atlas" in b["models"]
