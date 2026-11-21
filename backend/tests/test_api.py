import json
import sqlite3
import threading
import time

import pytest

from app import db, worker
from conftest import N_QUESTIONS, QuizGenerationError, ready_quiz, start, tok, upload_txt, wait_quiz

SECRET_KEYS = {"correct_index", "source_quote", "hints", "reaction", "correct", "answer"}


def keys(obj):
    if isinstance(obj, dict):
        return set(obj) | set().union(*(keys(v) for v in obj.values()))
    if isinstance(obj, list):
        return set().union(*(keys(v) for v in obj)) if obj else set()
    return set()


def assert_no_secrets(resp):
    text = resp.text
    assert "SECRET_" not in text, text
    assert not keys(resp.json()) & {"correct_index", "source_quote", "reaction", "correct"}, text


# ------------------------------------------------------------ basics

def test_health_stub(client):
    assert client.get("/api/health").json() == {"status": "ok", "ai_mode": "stub", "generation_available": True,
                                                 "voice_available": False, "upload_max_mb": 50.0, "max_pdf_pages": 1500}


def test_health_reports_the_upload_limits(make_client):
    h = make_client(UPLOAD_MAX_MB="25", MAX_PDF_PAGES="500").get("/api/health").json()
    assert (h["upload_max_mb"], h["max_pdf_pages"]) == (25.0, 500)


def test_health_without_ai_module(client, monkeypatch):
    monkeypatch.setattr(worker, "ai", None)
    assert client.get("/api/health").json()["ai_mode"] == "stub"
    assert client.get("/api/quizmasters").json()["error"]["code"] == "AI_UNAVAILABLE"


def test_quizmasters(client):
    body = client.get("/api/quizmasters").json()
    assert body["default"] == "deadpan" and len(body["quizmasters"]) == 3


def test_error_format(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    r = client.post("/api/players", json={})
    assert r.status_code == 422 and r.json()["error"]["details"]["fields"][0]["field"] == "username"
    r = client.post("/api/players", content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("raw,expected", [
    ("  Rahul_01 ", "Rahul_01"),     # capitals kept for display
    ("ＲＡＨＵＬ", "RAHUL"),          # fullwidth -> NFKC
    ("MiXeD-Name", "MiXeD-Name"),
])
def test_username_normalization(client, raw, expected):
    r = client.post("/api/players", json={"username": raw})
    assert r.status_code == 201 and r.json()["username"] == expected
    again = client.post("/api/players", json={"username": expected.lower()})  # same player, any capitals
    assert again.status_code == 200 and again.json()["username"] == expected


@pytest.mark.parametrize("raw,issue", [
    ("ab", "too_short"), ("a" * 21, "too_long"), ("bad name", "bad_characters"),
    ("rаhul", "bad_characters"),  # Cyrillic a: homoglyph blocked
])
def test_username_rejected(client, raw, issue):
    r = client.post("/api/players", json={"username": raw})
    assert r.status_code == 422 and r.json()["error"] == {
        "code": "INVALID_USERNAME", "message": r.json()["error"]["message"], "details": {"issue": issue}}


# ------------------------------------------------------------ uploads

def test_upload_rejections(make_client):
    c = make_client(UPLOAD_MAX_MB="0.01", UPLOAD_RATE_LIMIT="100/hour")
    r = upload_txt(c, name="x.exe")
    assert r.status_code == 415 and r.json()["error"]["details"]["reason"] == "bad_extension"
    c.post("/api/players", json={"username": "uploader"})
    r = c.post("/api/quizzes", data={"username": "uploader"}, headers={"X-Player-Key": c.player_keys["uploader"]}, files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 400 and r.json()["error"]["details"]["reason"] == "bad_content"
    r = upload_txt(c, data=b"")
    assert r.status_code == 400 and r.json()["error"]["details"]["reason"] == "empty"
    r = upload_txt(c, data=b"\x00\x01binary")
    assert r.status_code == 400 and r.json()["error"]["details"]["reason"] == "bad_content"
    r = upload_txt(c, data=b"a" * 200_000)  # over 0.01 MB (and over the multipart slack)
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"
    r = upload_txt(c, data=b"a" * 20_000)   # over the file cap but within body slack: streaming check
    assert r.status_code == 413
    assert c.get("/api/quizzes").json()["quizzes"] == []


def test_upload_ok_and_sanitized_name(client):
    r = upload_txt(client, name="../../etc/<b>notes</b>.txt")
    assert r.status_code == 202 and r.json()["status"] == "processing"
    q = wait_quiz(client, r.json()["id"])
    assert q["status"] == "ready" and q["question_count"] == N_QUESTIONS
    assert "/" not in q["source_filename"] and "<" not in q["source_filename"]
    assert q["location_type"] == "lines" and q["title"] == "Fake Quiz"


def test_upload_rate_limit(make_client):
    c = make_client(UPLOAD_RATE_LIMIT="2/hour")
    assert upload_txt(c).status_code == 202
    assert upload_txt(c).status_code == 202
    r = upload_txt(c)
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "uploads"
    assert int(r.headers["Retry-After"]) > 0
    assert upload_txt(c, ip="10.9.9.9").status_code == 202  # other IP unaffected


def test_generation_queue_full(make_client, fake_ai):
    gate = threading.Event()
    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = lambda *a, **k: (gate.wait(5), real(*a, **k))[1]
    c = make_client(MAX_CONCURRENT_GENERATIONS=1, GENERATION_QUEUE_MAX=1, UPLOAD_RATE_LIMIT="100/hour")
    ids = [upload_txt(c).json()["id"] for _ in range(2)]
    r = upload_txt(c)
    assert r.status_code == 429 and r.json()["error"]["code"] == "GENERATION_QUEUE_FULL"
    gate.set()
    assert all(wait_quiz(c, i)["status"] == "ready" for i in ids)
    assert upload_txt(c).status_code == 202  # slots freed


def test_generation_failures_are_clean(client, fake_ai):
    def boom(*a, **k):
        raise QuizGenerationError("scanned", "This PDF has no text layer.")
    fake_ai.generate_quiz = boom
    q = wait_quiz(client, upload_txt(client).json()["id"])
    assert (q["status"], q["failure_code"]) == ("failed", "scanned")

    def leak(*a, **k):
        raise RuntimeError("provider said: sk-or-v1-SECRETKEY 500 upstream")
    fake_ai.generate_quiz = leak
    q = wait_quiz(client, upload_txt(client).json()["id"])
    assert q["failure_code"] == "internal_error" and "SECRETKEY" not in json.dumps(q)


def test_interrupted_quiz_recovery(tmp_path, make_client):
    path = str(tmp_path / "test.db")
    db.init_db(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO quizzes (id, title, source_filename, source_type, stored_path, status, "
                 "ai_mode, created_at) VALUES ('q_old','t','t.txt','txt','/x','processing','stub',?)", (db.now(),))
    conn.close()
    c = make_client()
    q = c.get("/api/quizzes/q_old").json()
    assert (q["status"], q["failure_code"], q["failure_reason"]) == (
        "failed", "interrupted", "interrupted, please re-upload")


def test_quiz_not_ready(client, fake_ai):
    fake_ai.generate_quiz = lambda *a, **k: time.sleep(2)
    qid = upload_txt(client).json()["id"]
    r = start(client, qid, "player1")
    assert r.status_code == 409 and r.json()["error"]["details"]["status"] == "processing"


# ------------------------------------------------------------ secrecy

def test_answer_secrecy_before_answering(client):
    qid = ready_quiz(client)
    assert_no_secrets(client.get(f"/api/quizzes/{qid}"))
    assert_no_secrets(client.get("/api/quizzes"))
    r = start(client, qid, "alice")
    assert r.status_code == 201
    assert_no_secrets(r)
    assert r.json()["quizmaster"] == {"id": "deadpan", "name": "Professor Deadpan", "intro": "intro-deadpan"}
    res = client.get(f"/api/attempts/{r.json()['attempt_id']}", headers=tok(r.json()))
    assert "SECRET_" not in res.text
    assert all(q["answer"] is None and q["hints"] == [] for q in res.json()["questions"])


def test_answer_reveals_only_that_question(client):
    qid = ready_quiz(client)
    s = start(client, qid, "alice", quizmaster_id="quizbeard").json()
    q0 = s["questions"][0]
    r = client.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
                    json={"question_id": q0["id"], "selected_index": 0})
    body = r.json()
    assert r.status_code == 200 and body["correct"] is True and body["source_quote"] == "SECRET_QUOTE_0"
    assert body["reaction"].startswith("SECRET_REACT_OK")
    res = client.get(f"/api/attempts/{s['attempt_id']}", headers=tok(s)).text
    assert "SECRET_QUOTE_0" in res and "SECRET_QUOTE_1" not in res


def test_hint_secrecy(client):
    qid = ready_quiz(client)
    s = start(client, qid, "alice").json()
    q1 = s["questions"][1]
    r = client.post(f"/api/attempts/{s['attempt_id']}/questions/{q1['id']}/hint", headers=tok(s))
    assert r.json() == {"question_id": q1["id"], "level": 1, "text": "SECRET_HINT_1_1", "hints_remaining": 2}
    assert "SECRET_HINT_1_2" not in r.text and "SECRET_QUOTE" not in r.text
    res = client.get(f"/api/attempts/{s['attempt_id']}", headers=tok(s))
    assert res.json()["questions"][1]["hints"] == [{"level": 1, "text": "SECRET_HINT_1_1"}]
    assert res.json()["hints_remaining"] == 2
    hidden = [h for h in ("SECRET_HINT_1_2", "SECRET_HINT_1_3", "SECRET_HINT_0_1", "SECRET_QUOTE") if h in res.text]
    assert hidden == []
    r = client.post(f"/api/attempts/{s['attempt_id']}/questions/{q1['id']}/hint", headers=tok(s))
    assert r.json()["level"] == 2 and r.json()["text"] == "SECRET_HINT_1_2"


def test_hint_after_answer_rejected(client):
    s = start(client, ready_quiz(client), "alice").json()
    q = s["questions"][0]
    client.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s), json={"question_id": q["id"], "selected_index": 2})
    r = client.post(f"/api/attempts/{s['attempt_id']}/questions/{q['id']}/hint", headers=tok(s))
    assert r.status_code == 409 and r.json()["error"]["code"] == "QUESTION_ALREADY_ANSWERED"


def test_hint_cap_under_concurrency(client):
    s = start(client, ready_quiz(client), "alice").json()
    qids = [q["id"] for q in s["questions"]]
    results, barrier = [], threading.Barrier(10)

    def go(i):
        barrier.wait()
        results.append(client.post(f"/api/attempts/{s['attempt_id']}/questions/{qids[i % len(qids)]}/hint",
                                   headers=tok(s)))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    codes = sorted(r.status_code for r in results)
    assert codes == [200] * 3 + [409] * 7, [r.text for r in results]
    assert {r.json()["error"]["code"] for r in results if r.status_code == 409} == {"HINT_LIMIT_REACHED"}
    assert client.get(f"/api/attempts/{s['attempt_id']}", headers=tok(s)).json()["hints_remaining"] == 0


def test_hint_cap_enforced_by_db(client):
    s = start(client, ready_quiz(client), "alice").json()
    conn = db.connect(client.app.state.settings.db_path)
    for i, q in enumerate(s["questions"][:3]):
        conn.execute("INSERT INTO hint_uses VALUES (?,?,1,?)", (s["attempt_id"], q["id"], db.now()))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO hint_uses VALUES (?,?,1,?)", (s["attempt_id"], s["questions"][3]["id"], db.now()))


# ------------------------------------------------------------ scoring / attempts

def test_replay_cannot_inflate_score(client):
    qid = ready_quiz(client)
    s = start(client, qid, "alice", ip="10.0.0.5").json()
    url = f"/api/attempts/{s['attempt_id']}"
    q0, q1 = s["questions"][0], s["questions"][1]
    assert client.post(url + "/answers", headers=tok(s), json={"question_id": q0["id"], "selected_index": 0}).json()["correct"]
    r = client.post(url + "/answers", headers=tok(s), json={"question_id": q0["id"], "selected_index": 0})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALREADY_ANSWERED"
    # client-sent correctness/score is ignored
    r = client.post(url + "/answers", headers=tok(s),
                    json={"question_id": q1["id"], "selected_index": 0, "correct": True, "score": 99})
    assert r.json()["correct"] is False
    fin = client.post(url + "/finish", headers=tok(s)).json()
    assert (fin["correct"], fin["total"], fin["verdict"]) == (1, N_QUESTIONS, "V_LOW")
    assert client.post(url + "/finish", headers=tok(s)).json() == fin  # idempotent
    r = client.post(url + "/answers", headers=tok(s), json={"question_id": s["questions"][2]["id"], "selected_index": 2})
    assert r.json()["error"]["code"] == "ATTEMPT_FINISHED"
    assert client.get("/api/players/ALICE").json()["total_correct"] == 1


def test_selected_index_validated(client):
    s = start(client, ready_quiz(client), "alice").json()
    for bad in (4, -1, "1", True):
        r = client.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
                        json={"question_id": s["questions"][0]["id"], "selected_index": bad})
        assert r.status_code == 422, bad






def test_wrong_token_is_404(client):
    s = start(client, ready_quiz(client), "alice").json()
    aid, qn = s["attempt_id"], s["questions"][0]["id"]
    unknown = client.get("/api/attempts/a_doesnotexist", headers=tok(s))
    for r in (
        client.get(f"/api/attempts/{aid}", headers={"X-Attempt-Token": "wrong"}),
        client.get(f"/api/attempts/{aid}"),
        client.post(f"/api/attempts/{aid}/answers", headers={"X-Attempt-Token": "x"}, json={"question_id": qn, "selected_index": 0}),
        client.post(f"/api/attempts/{aid}/questions/{qn}/hint", headers={"X-Attempt-Token": "x"}),
        client.post(f"/api/attempts/{aid}/finish"),
    ):
        assert r.status_code == 404 and r.json() == unknown.json()
    assert unknown.json()["error"]["code"] == "ATTEMPT_NOT_FOUND"


def test_unknown_quizmaster(client):
    r = start(client, ready_quiz(client), "alice", quizmaster_id="villain")
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_leaderboard_ordering(make_client):
    c = make_client()
    q1, q2 = ready_quiz(c), ready_quiz(c)

    def play(quiz, user, n_correct):
        s = start(c, quiz, user, ip="10.0.0.5").json()  # not the uploader's IP
        for q in s["questions"][:n_correct]:
            c.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
                   json={"question_id": q["id"], "selected_index": (q["number"] - 1) % 4})

    play(q1, "carol", 3)               # 3 correct, 1 quiz
    play(q1, "bob", 2); play(q2, "bob", 1)   # 3 correct, 2 quizzes
    play(q1, "alice", 3)               # ties carol
    play(q1, "dave", 0)
    c.post("/api/players", json={"username": "nobody"})  # no attempts: not listed
    entries = c.get("/api/leaderboard").json()["entries"]
    assert [(e["rank"], e["username"], e["total_correct"], e["quizzes_played"]) for e in entries] == [
        (1, "alice", 3, 1), (1, "carol", 3, 1), (3, "bob", 3, 2), (4, "dave", 0, 1)]
    assert len(c.get("/api/leaderboard?limit=2").json()["entries"]) == 2
    assert c.get("/api/leaderboard?limit=0").status_code == 422
    p = c.get("/api/players/bob").json()
    assert (p["total_correct"], p["quizzes_played"], len(p["attempts"])) == (3, 2, 2)


def test_player_create_rate_limit(make_client):
    c = make_client(PLAYER_CREATE_RATE_LIMIT="2/hour")
    assert c.post("/api/players", json={"username": "one"}).status_code == 201
    assert c.post("/api/players", json={"username": "two"}).status_code == 201
    assert c.post("/api/players", json={"username": "one"}).status_code == 200  # existing: not limited
    r = c.post("/api/players", json={"username": "three"})
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "players"


def test_attempt_start_rate_limit(make_client):
    c = make_client(ATTEMPT_START_RATE_LIMIT="2/hour")
    qid = ready_quiz(c)
    codes = [start(c, qid, "rlimit", quizmaster_id="quizbeard") for _ in range(3)]
    assert [r.status_code for r in codes[:2]] == [201, 201]
    assert codes[2].status_code == 429 and codes[2].json()["error"]["details"]["limit"] == "attempt_starts"


def test_costs(client):
    qid = ready_quiz(client)
    assert client.get(f"/api/quizzes/{qid}/cost").json()["quiz_id"] == qid
    assert client.get("/api/quizzes/q_nope/cost").json()["error"]["code"] == "QUIZ_NOT_FOUND"
    assert client.get("/api/costs").status_code == 200


def test_stalled_upload_times_out_without_holding_a_slot(make_client):
    import asyncio
    c = make_client(UPLOAD_TIMEOUT_S="0.5", MAX_CONCURRENT_GENERATIONS=1, GENERATION_QUEUE_MAX=0,
                    UPLOAD_RATE_LIMIT="100/hour")
    sent = []

    async def stalled():
        boundary = "b0undary"
        nl = chr(13) + chr(10)
        head = (f"--{boundary}{nl}Content-Disposition: form-data; name='file'; filename='a.txt'{nl}"
                f"Content-Type: text/plain{nl}{nl}hello").encode()
        msgs = [{"type": "http.request", "body": head, "more_body": True}]

        async def receive():
            if msgs:
                return msgs.pop()
            await asyncio.sleep(3600)  # client never sends the rest

        async def send(m):
            sent.append(m)

        scope = {"type": "http", "method": "POST", "path": "/api/quizzes", "raw_path": b"/api/quizzes",
                 "query_string": b"", "root_path": "", "scheme": "http", "http_version": "1.1",
                 "server": ("test", 80), "client": ("10.1.1.1", 1234),
                 "headers": [(b"content-type", f"multipart/form-data; boundary={boundary}".encode())]}
        await c.app(scope, receive, send)

    t = threading.Thread(target=asyncio.run, args=(stalled(),))
    t.start()
    time.sleep(0.1)
    assert upload_txt(c).status_code == 202  # the only slot is free while the body stalls
    t.join(5)
    start_msg = next(m for m in sent if m["type"] == "http.response.start")
    body = json.loads(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))
    assert start_msg["status"] == 408 and body["error"]["code"] == "REQUEST_TIMEOUT"


def test_queue_full_after_receive_leaves_no_row_or_file(make_client, fake_ai, tmp_path):
    gate = threading.Event()
    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = lambda *a, **k: (gate.wait(5), real(*a, **k))[1]
    c = make_client(MAX_CONCURRENT_GENERATIONS=1, GENERATION_QUEUE_MAX=0, UPLOAD_RATE_LIMIT="100/hour")
    first = upload_txt(c).json()["id"]
    assert upload_txt(c).status_code == 429
    gate.set()
    assert [q["id"] for q in c.get("/api/quizzes").json()["quizzes"]] == [first]
    assert len(list((tmp_path / "uploads").iterdir())) == 1


def test_uploader_key_attempts_excluded_from_leaderboard(make_client):
    c = make_client()
    r = upload_txt(c, ip="10.7.7.7")
    qid = wait_quiz(c, r.json()["id"])["id"]
    for user, ip, key in (("uploader", "10.7.7.7", r.json()["edit_key"]), ("guest", "10.7.7.7", None)):
        s = start(c, qid, user, ip=ip, key=key).json()
        q = s["questions"][0]
        c.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
               json={"question_id": q["id"], "selected_index": 0})
    assert [e["username"] for e in c.get("/api/leaderboard").json()["entries"]] == ["guest"]
    p = c.get("/api/players/uploader").json()
    assert p["total_correct"] == 0 and p["attempts"][0]["counts_for_leaderboard"] is False
    assert p["attempts"][0]["correct"] == 1 and p["attempts"][0]["attempt_id"].startswith("a_")
    assert c.get("/api/players/guest").json()["attempts"][0]["counts_for_leaderboard"] is True



def test_cost_page_lists_every_quiz(client, fake_ai):
    fake_ai.cost_breakdown = lambda: {}
    qid = ready_quiz(client)
    fake_ai.cost_breakdown = lambda: {qid: {"make_usd": 0.004, "edit_usd": 0.0, "play_usd": 0.001, "total_usd": 0.005,
                                            "calls": 2, "failed_calls": 0, "tokens_in": 900, "tokens_out": 8000,
                                            "voice_chars": 0, "models": ["m"]}}
    other = ready_quiz(client)
    d = client.get("/api/costs/quizzes").json()
    assert "summary" in d and [q["id"] for q in d["quizzes"]] == [other, qid]   # newest first
    row = {q["id"]: q for q in d["quizzes"]}
    assert row[qid]["total_usd"] == 0.005 and row[qid]["title"] and row[other]["calls"] == 0  # no AI work yet: $0
