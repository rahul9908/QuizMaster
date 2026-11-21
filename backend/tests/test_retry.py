import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import DOC, QuizGenerationError, ready_quiz, upload_txt, wait_quiz


def failed_quiz(c, fake_ai, code="ai_unavailable"):
    """Upload while generation fails with `code`; returns (id, headers)."""
    real = fake_ai.generate_quiz

    def boom(*a, **k):
        raise QuizGenerationError(code, "nope")

    fake_ai.generate_quiz = boom
    r = upload_txt(c, data=DOC)
    assert r.status_code == 202
    qid = r.json()["id"]
    q = wait_quiz(c, qid)
    assert q["status"] == "failed" and q["failure_code"] == code
    fake_ai.generate_quiz = real
    return qid, {"X-Edit-Key": r.json()["edit_key"]}


def err(r):
    return r.json()["error"]


def test_retry_success_and_retryable_flag(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai)
    assert client.get(f"/api/quizzes/{qid}").json()["retryable"] is True
    r = client.post(f"/api/quizzes/{qid}/retry", headers=h)
    assert r.status_code == 202 and r.json() == {"id": qid, "status": "processing"}
    q = wait_quiz(client, qid)
    assert q["status"] == "ready" and q["failure_code"] is None and q["failure_reason"] is None
    assert q["question_count"] == 5 and q["retryable"] is False


def test_retry_owner_only(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai)
    assert client.post(f"/api/quizzes/{qid}/retry").status_code == 404
    r = client.post(f"/api/quizzes/{qid}/retry", headers={"X-Edit-Key": "wrong"})
    assert r.status_code == 404 and err(r)["code"] == "QUIZ_NOT_FOUND"
    assert client.post("/api/quizzes/q_nope/retry", headers=h).status_code == 404
    assert client.get(f"/api/quizzes/{qid}").json()["status"] == "failed"


@pytest.mark.parametrize("code", ["too_few_questions", "interrupted", "internal_error", "budget_exhausted"])
def test_retry_allowed_codes(client, fake_ai, code):
    qid, h = failed_quiz(client, fake_ai, code)
    assert client.post(f"/api/quizzes/{qid}/retry", headers=h).status_code == 202
    assert wait_quiz(client, qid)["status"] == "ready"


@pytest.mark.parametrize("code", ["scanned", "encrypted", "corrupt", "empty", "too_many_pages"])
def test_retry_refused_codes(client, fake_ai, code):
    qid, h = failed_quiz(client, fake_ai, code)
    assert client.get(f"/api/quizzes/{qid}").json()["retryable"] is False
    r = client.post(f"/api/quizzes/{qid}/retry", headers=h)
    assert r.status_code == 409 and err(r)["code"] == "QUIZ_NOT_RETRYABLE"
    assert err(r)["details"]["failure_code"] == code


def test_retry_ready_quiz_refused(client):
    qid = ready_quiz(client)
    r = client.post(f"/api/quizzes/{qid}/retry", headers={"X-Edit-Key": client.last_edit_key})
    assert r.status_code == 409 and err(r)["code"] == "QUIZ_NOT_READY" and err(r)["details"]["status"] == "ready"


def test_retry_file_missing(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai)
    path = sqlite3.connect(client.app.state.settings.db_path).execute(
        "SELECT stored_path FROM quizzes WHERE id=?", (qid,)).fetchone()[0]
    os.remove(path)
    r = client.post(f"/api/quizzes/{qid}/retry", headers=h)
    assert r.status_code == 409 and err(r)["code"] == "QUIZ_NOT_RETRYABLE"
    assert err(r)["details"]["reason"] == "file_missing"
    assert client.get(f"/api/quizzes/{qid}").json()["status"] == "failed"


def test_concurrent_retries_one_wins(make_client, fake_ai):
    client = make_client(UPLOAD_RATE_LIMIT="100/hour")
    qid, h = failed_quiz(client, fake_ai)
    gate, calls = threading.Event(), []
    real = fake_ai.generate_quiz

    def slow(*a, **k):
        calls.append(1)
        gate.wait(5)
        return real(*a, **k)

    fake_ai.generate_quiz = slow
    with ThreadPoolExecutor(8) as ex:
        codes = [f.result().status_code for f in
                 [ex.submit(client.post, f"/api/quizzes/{qid}/retry", headers=h) for _ in range(8)]]
    gate.set()
    # The losers see "already being retried" (409), or the per-IP in-progress cap (429) when they race the winner.
    assert codes.count(202) == 1 and codes.count(409) + codes.count(429) == 7
    assert wait_quiz(client, qid)["status"] == "ready"
    assert len(calls) == 1


def test_retry_queue_full_keeps_failed(make_client, fake_ai):
    c = make_client(MAX_CONCURRENT_GENERATIONS=1, GENERATION_QUEUE_MAX=0)
    qid, h = failed_quiz(c, fake_ai)
    gate = threading.Event()
    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = lambda *a, **k: (gate.wait(5), real(*a, **k))[1]
    blocker = upload_txt(c).json()["id"]
    r = c.post(f"/api/quizzes/{qid}/retry", headers=h)
    assert r.status_code == 429 and err(r)["code"] == "GENERATION_QUEUE_FULL"
    assert c.get(f"/api/quizzes/{qid}").json()["status"] == "failed"
    gate.set()
    wait_quiz(c, blocker)
    assert c.post(f"/api/quizzes/{qid}/retry", headers=h).status_code == 202


def test_retry_budget_exhausted(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai, "budget_exhausted")
    fake_ai.ai_mode = lambda: "live"
    fake_ai.generation_available = lambda: False
    r = client.post(f"/api/quizzes/{qid}/retry", headers=h)
    assert r.status_code == 503 and err(r)["code"] == "BUDGET_EXHAUSTED"
    assert client.get(f"/api/quizzes/{qid}").json()["status"] == "failed"


def test_retry_counts_against_upload_rate(make_client, fake_ai):
    c = make_client(UPLOAD_RATE_LIMIT="2/hour")
    qid, h = failed_quiz(c, fake_ai)  # provider down, nothing billed: does not count
    assert c.post(f"/api/quizzes/{qid}/retry", headers=h).status_code == 202  # 1 of 2
    wait_quiz(c, qid)
    assert upload_txt(c).status_code == 202  # 2 of 2
    r = upload_txt(c)
    assert r.status_code == 429 and err(r)["details"]["limit"] == "uploads"


def test_failed_quiz_does_not_use_the_upload_quota(make_client, fake_ai):
    import time
    c = make_client(UPLOAD_RATE_LIMIT="1/hour")
    failed_quiz(c, fake_ai, "too_short")                      # failed before any AI call
    time.sleep(0.1)                                           # the refund runs as the job finishes
    assert upload_txt(c).status_code == 202                   # so the quota is still free
    assert upload_txt(c).status_code == 429                   # a quiz that is made does count



def test_paid_failure_still_uses_the_upload_quota(make_client, fake_ai, tmp_path):
    import sqlite3
    import time
    c = make_client(UPLOAD_RATE_LIMIT="1/hour")

    def billed(quiz_id, *a, **k):                             # the AI was called and billed, then failed
        db = sqlite3.connect(tmp_path / "test.db")
        db.execute("CREATE TABLE IF NOT EXISTS ai_calls (quiz_id TEXT, cost_usd REAL)")
        db.execute("INSERT INTO ai_calls (quiz_id, cost_usd) VALUES (?, 0.002)", (quiz_id,))
        db.commit()
        db.close()
        raise QuizGenerationError("too_few_questions", "nope")

    fake_ai.generate_quiz = billed
    assert upload_txt(c).status_code == 202
    time.sleep(0.3)
    assert upload_txt(c).status_code == 429


def test_provider_outage_does_not_use_the_upload_quota(make_client, fake_ai):
    import time
    c = make_client(UPLOAD_RATE_LIMIT="1/hour")
    failed_quiz(c, fake_ai, "ai_unavailable")                 # every call failed, nothing billed
    time.sleep(0.1)
    assert upload_txt(c).status_code == 202
