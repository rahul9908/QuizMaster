"""Cost-abuse protections: duplicate documents, shared upload budget, daily and global caps,
per-IP queue share, daily AI budget. The fake AI never spends money; these check the gates."""
import os
import sqlite3
import threading
import types

from conftest import fake_quiz, owner, ready_quiz, upload_txt, wait_quiz

DOC_A = b"The cell membrane controls what enters the cell.\nMitochondria make energy.\n"


def test_identical_file_is_refused_and_points_to_the_quiz(make_client, fake_ai, tmp_path):
    c = make_client()
    calls = []
    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = lambda *a, **k: calls.append(a[0]) or real(*a, **k)
    first = upload_txt(c, data=DOC_A)
    assert first.status_code == 202
    q = wait_quiz(c, first.json()["id"])
    # Same bytes under another name, from another IP: nothing is generated, the answer names the quiz.
    again = upload_txt(c, name="renamed.txt", data=DOC_A, ip="203.0.113.9")
    assert again.status_code == 409
    err = again.json()["error"]
    assert err["code"] == "DUPLICATE_DOCUMENT"
    assert err["details"] == {"quiz_id": q["id"], "title": q["title"], "status": "ready"}
    assert "edit_key" not in again.text and calls == [q["id"]]
    assert len(os.listdir(tmp_path / "uploads")) == 1  # the refused copy is not kept


def test_same_text_in_a_different_file_stops_before_the_ai(make_client, fake_ai):
    c = make_client()
    built = []

    def gen(quiz_id, path, source_type, filename=None, on_document=None, **kw):
        text = open(path, encoding="utf-8").read()
        if on_document:  # what the real pipeline does right after reading the text
            on_document(types.SimpleNamespace(text=" ".join(text.split())))
        built.append(quiz_id)
        return fake_quiz(quiz_id, path, source_type)

    fake_ai.generate_quiz = gen
    a = wait_quiz(c, upload_txt(c, data=b"Alpha beta gamma.\nDelta epsilon.\n").json()["id"])
    # Different bytes (case, spacing, line breaks) but the same words: a re-saved copy.
    r = upload_txt(c, data=b"alpha   BETA gamma.  delta EPSILON.")
    assert r.status_code == 202
    b = wait_quiz(c, r.json()["id"])
    assert b["status"] == "failed" and b["failure_code"] == "duplicate" and b["duplicate_of"] == a["id"]
    assert b["retryable"] is False and built == [a["id"]]
    # An exact copy of the failed copy points at the original, not at the copy.
    again = upload_txt(c, data=b"alpha   BETA gamma.  delta EPSILON.")
    assert again.status_code == 409 and again.json()["error"]["details"]["quiz_id"] == a["id"]


def test_whole_regeneration_uses_the_upload_budget(make_client, fake_ai):
    c = make_client(UPLOAD_RATE_LIMIT="2/hour")
    qid = ready_quiz(c)  # upload 1 of 2
    assert c.post(f"/api/quizzes/{qid}/regenerate", headers=owner(c)).status_code == 202  # 2 of 2
    wait_regen(c, qid)
    r = c.post(f"/api/quizzes/{qid}/regenerate", headers=owner(c))
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "uploads"
    assert upload_txt(c).status_code == 429  # and uploads are out too


def test_daily_upload_cap(make_client, fake_ai):
    c = make_client(UPLOAD_RATE_LIMIT="100/hour", UPLOAD_DAILY_LIMIT="2/day")
    assert [upload_txt(c).status_code for _ in range(2)] == [202, 202]
    r = upload_txt(c)
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "uploads_daily"


def test_daily_regeneration_cap(make_client, fake_ai):
    c = make_client(REGENERATIONS_PER_IP_DAILY="1/day")
    qid = ready_quiz(c)
    qs = c.get(f"/api/quizzes/{qid}/edit", headers=owner(c)).json()["questions"]
    url = f"/api/quizzes/{qid}/questions/{{}}/regenerate"
    assert c.post(url.format(qs[0]["id"]), headers=owner(c)).status_code == 200
    r = c.post(url.format(qs[1]["id"]), headers=owner(c))
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "regenerations_daily"


def test_global_ai_job_cap_spans_ips_and_skips_refused_uploads(make_client, fake_ai):
    c = make_client(AI_JOBS_GLOBAL_LIMIT="2/hour")
    assert upload_txt(c, data=DOC_A, ip="198.51.100.1").status_code == 202
    assert upload_txt(c, data=DOC_A, ip="198.51.100.2").status_code == 409  # a refused copy uses no AI job
    assert upload_txt(c, ip="198.51.100.2").status_code == 202
    r = upload_txt(c, ip="198.51.100.3")  # a fresh IP doesn't help
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "ai_jobs"


def test_one_ip_cannot_fill_the_queue(make_client, fake_ai):
    c = make_client(GENERATIONS_PER_IP="1")
    gate = threading.Event()
    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = lambda *a, **k: gate.wait(5) and real(*a, **k)
    try:
        first = upload_txt(c, ip="198.51.100.7")
        assert first.status_code == 202
        r = upload_txt(c, ip="198.51.100.7")
        assert r.status_code == 429 and r.json()["error"]["code"] == "TOO_MANY_IN_PROGRESS"
        assert upload_txt(c, ip="198.51.100.8").status_code == 202  # others still get a slot
    finally:
        gate.set()
    assert wait_quiz(c, first.json()["id"])["status"] == "ready"
    assert upload_txt(c, ip="198.51.100.7").status_code == 202  # the slot comes back when the job ends


def test_daily_budget_says_so(make_client, fake_ai):
    fake_ai.ai_mode = lambda: "live"
    fake_ai.generation_available = lambda: False
    fake_ai.budget_scope = lambda: "daily"
    c = make_client()
    r = upload_txt(c)
    err = r.json()["error"]
    assert r.status_code == 503 and err["code"] == "BUDGET_EXHAUSTED" and err["details"]["scope"] == "daily"
    assert "Today" in err["message"]


def test_old_quizzes_get_a_file_fingerprint_on_startup(make_client, fake_ai, tmp_path):
    c = make_client()
    qid = wait_quiz(c, upload_txt(c, data=DOC_A).json()["id"])["id"]
    db = sqlite3.connect(tmp_path / "test.db")
    db.execute("UPDATE quizzes SET file_sha256=NULL WHERE id=?", (qid,))  # as if uploaded before this feature
    db.commit()
    db.close()
    c2 = make_client()  # restart on the same database
    c2.player_keys.update(c.player_keys)  # same browser
    r = upload_txt(c2, data=DOC_A)
    assert r.status_code == 409 and r.json()["error"]["details"]["quiz_id"] == qid


def wait_regen(c, qid, timeout=5.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if not c.get(f"/api/quizzes/{qid}").json()["regenerating"]:
            return
        time.sleep(0.02)
    raise AssertionError("still regenerating")


def test_refused_uploads_do_not_use_upload_quota(make_client, fake_ai):
    c = make_client(UPLOAD_RATE_LIMIT="2/hour")
    assert upload_txt(c, data=DOC_A).status_code == 202
    assert upload_txt(c, data=DOC_A).status_code == 409  # duplicate: free
    c.post("/api/players", json={"username": "uploader"})
    bad = c.post("/api/quizzes", data={"username": "uploader"}, headers={"X-Player-Key": c.player_keys["uploader"]}, files={"file": ("x.exe", b"MZ\x00\x00", "application/octet-stream")})
    assert bad.status_code == 415  # wrong type: free
    assert upload_txt(c).status_code == 202  # the second of two
    assert upload_txt(c).status_code == 429


def test_job_that_fails_before_any_ai_call_gives_back_its_global_token(make_client, fake_ai):
    c = make_client(AI_JOBS_GLOBAL_LIMIT="1/hour")

    def too_short(*a, **k):
        raise fake_ai.QuizGenerationError("too_short", "tiny")

    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = too_short
    r = upload_txt(c)
    assert wait_quiz(c, r.json()["id"])["failure_code"] == "too_short"
    fake_ai.generate_quiz = real
    assert upload_txt(c).status_code == 202  # not locked out by a $0 failure


def test_fingerprint_ignores_punctuation_and_spacing():
    from app.worker import text_fingerprint
    a = text_fingerprint("The cell, membrane: controls\n what enters -- 42 times!")
    assert a == text_fingerprint("the CELL membrane controls what enters 42 times")
    assert a != text_fingerprint("the cell membrane controls what enters 43 times")



def test_default_is_one_quiz_in_progress_per_ip(make_client, fake_ai):
    from app.config import load_settings
    import os
    os.environ.pop("GENERATIONS_PER_IP", None)
    assert load_settings().generations_per_ip == 1
    assert load_settings().ai_jobs_rate == (20, 3600)
