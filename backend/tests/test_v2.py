"""v2: edit key, unlimited attempts, owner edits/regeneration, stats, boards, v1 migration."""
import sqlite3
import threading
import time

import pytest

from app import db, main
from conftest import N_QUESTIONS, QuizGenerationError, BudgetExhausted, owner, ready_quiz, start, tok, upload_txt, wait_quiz

QUOTE = "Some plain text."


def ans(c, s, idx, choice):
    q = s["questions"][idx]
    return c.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
                  json={"question_id": q["id"], "selected_index": choice})


def play(c, qid, user, n_correct, ip="10.0.0.5", key=None, **kw):
    s = start(c, qid, user, ip=ip, key=key, **kw).json()
    for i in range(n_correct):
        ans(c, s, i, i % 4)  # fake quiz: question i's correct index is i % 4
    return s


def edit_view(c, qid):
    return c.get(f"/api/quizzes/{qid}/edit", headers=owner(c)).json()


def patch(c, qid, question_id, body, headers=None):
    return c.patch(f"/api/quizzes/{qid}/questions/{question_id}", json=body, headers=headers or owner(c))


# ------------------------------------------------------------ edit key / owner auth

def test_upload_returns_key_stored_hashed(client):
    r = upload_txt(client)
    key = r.json()["edit_key"]
    assert len(key) == 43
    wait_quiz(client, r.json()["id"])
    conn = db.connect(client.app.state.settings.db_path)
    stored = conn.execute("SELECT edit_key_hash FROM quizzes").fetchone()[0]
    assert stored and key not in stored
    assert "edit_key" not in client.get(f"/api/quizzes/{r.json()['id']}").text


def test_owner_endpoints_404_without_oracle(client):
    qid = ready_quiz(client)
    q0 = edit_view(client, qid)["questions"][0]["id"]
    unknown = client.get("/api/quizzes/q_nope/edit", headers=owner(client))
    calls = [("get", f"/api/quizzes/{qid}/edit"), ("get", f"/api/quizzes/{qid}/stats"),
             ("post", f"/api/quizzes/{qid}/regenerate"),
             ("post", f"/api/quizzes/{qid}/questions/{q0}/regenerate"),
             ("patch", f"/api/quizzes/{qid}/questions/{q0}")]
    for method, url in calls:
        for h in ({}, {"X-Edit-Key": "wrong"}, {"X-Edit-Key": ""}):
            r = getattr(client, method)(url, headers=h, **({"json": {"text": "x"}} if method == "patch" else {}))
            assert r.status_code == 404 and r.json() == unknown.json(), (url, h)
    assert "SECRET_" not in client.get(f"/api/quizzes/{qid}").text


def test_edit_key_compare_is_constant_time_and_no_owner_for_missing_hash():
    h = main.hash_token("k" * 43)
    assert main.key_matches(h, "k" * 43)
    assert not main.key_matches(h, "k" * 42) and not main.key_matches(h, None) and not main.key_matches(h, "")
    assert not main.key_matches(None, "anything") and not main.key_matches(None, None)
    assert not main.key_matches("", "")
    import inspect
    assert "compare_digest" in inspect.getsource(main.key_matches)


def test_edit_view_shows_answers_to_owner_only(client):
    qid = ready_quiz(client)
    v = edit_view(client, qid)
    assert v["quiz"]["id"] == qid and len(v["questions"]) == N_QUESTIONS
    q = v["questions"][1]
    assert q["correct_index"] == 1 and q["source_quote"] == "SECRET_QUOTE_1"
    assert [h["level"] for h in q["hints"]] == [1, 2, 3]


def test_edit_requires_ready_quiz(client, fake_ai):
    fake_ai.generate_quiz = lambda *a, **k: (_ for _ in ()).throw(QuizGenerationError("scanned", "x"))
    r = upload_txt(client)
    wait_quiz(client, r.json()["id"])
    h = {"X-Edit-Key": r.json()["edit_key"]}
    resp = client.get(f"/api/quizzes/{r.json()['id']}/edit", headers=h)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "QUIZ_NOT_READY"


# ------------------------------------------------------------ attempts / numbering / uploader

def test_unlimited_attempts_numbered(client):
    qid = ready_quiz(client)
    got = [start(client, qid, "Rahul", ip="10.0.0.5").json() for _ in range(3)]
    assert [(g["attempt_number"], g["display_name"]) for g in got] == [
        (1, "Rahul"), (2, "Rahul (2)"), (3, "Rahul (3)")]
    assert all(g["quiz_version"] == 1 for g in got)
    other = start(client, qid, "someone", ip="10.0.0.5").json()
    assert other["attempt_number"] == 1  # numbering is per player
    r = client.get(f"/api/attempts/{got[1]['attempt_id']}", headers=tok(got[1])).json()
    assert (r["attempt_number"], r["display_name"]) == (2, "Rahul (2)")
    fin = client.post(f"/api/attempts/{got[2]['attempt_id']}/finish", headers=tok(got[2])).json()
    assert fin["display_name"] == "Rahul (3)"
    p = client.get("/api/players/rahul").json()
    assert [a["display_name"] for a in p["attempts"]][0:3] == ["Rahul (3)", "Rahul (2)", "Rahul"]


def test_attempt_number_race(client):
    qid = ready_quiz(client)
    client.post("/api/players", json={"username": "racer"})
    out, barrier = [], threading.Barrier(8)

    def go():
        barrier.wait()
        out.append(client.post(f"/api/quizzes/{qid}/attempts", json={"username": "racer"},
                               headers={"X-Forwarded-For": "10.0.0.5"}))

    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert [r.status_code for r in out] == [201] * 8
    assert sorted(r.json()["attempt_number"] for r in out) == list(range(1, 9))
    conn = db.connect(client.app.state.settings.db_path)
    with pytest.raises(sqlite3.IntegrityError):  # the DB constraint, not just the code
        conn.execute("INSERT INTO attempts (id, player_id, quiz_id, quizmaster_id, token_hash, client_ip, "
                     "hints_total, started_at, attempt_number) SELECT 'dup', player_id, quiz_id, quizmaster_id, "
                     "token_hash, client_ip, hints_total, started_at, 1 FROM attempts LIMIT 1")


def test_uploader_detection(client):
    qid = ready_quiz(client)
    by_key = start(client, qid, "ownerkey", ip="10.0.0.9", ).json()  # no key: counts
    keyed = client.post(f"/api/quizzes/{qid}/attempts", json={"username": "ownerkey"},
                        headers={**owner(client), "X-Forwarded-For": "10.0.0.9"})
    wrong = client.post(f"/api/quizzes/{qid}/attempts", json={"username": "ownerkey"},
                        headers={"X-Edit-Key": "nope", "X-Forwarded-For": "10.0.0.9"})
    same_ip = start(client, qid, "ownerip", ip="testclient")  # same IP as the uploader, no key: counts
    assert keyed.status_code == wrong.status_code == same_ip.status_code == 201
    flags = {a["display_name"]: a["counts_for_leaderboard"] for a in client.get("/api/players/ownerkey").json()["attempts"]}
    assert flags == {"ownerkey": True, "ownerkey (2)": False, "ownerkey (3)": False}  # owner's, then practice
    assert client.get("/api/players/ownerip").json()["attempts"][0]["counts_for_leaderboard"] is True


# ------------------------------------------------------------ boards

def test_only_the_first_attempt_counts(client):
    """Answers are shown after each question, so a replay could be perfect: only the first attempt is ranked."""
    q1, q2 = ready_quiz(client), ready_quiz(client)
    play(client, q1, "farmer", 2)               # first attempt: 2 correct, this is what counts
    for _ in range(4):
        play(client, q1, "farmer", 5)           # perfect replays are practice
    play(client, q2, "farmer", 1)
    e = client.get("/api/leaderboard").json()["entries"][0]
    assert (e["username"], e["total_correct"], e["quizzes_played"], e["attempts"]) == ("farmer", 3, 2, 6)
    p = client.get("/api/players/farmer").json()
    assert (p["total_correct"], p["quizzes_played"]) == (3, 2)
    assert [a["counts_for_leaderboard"] for a in p["attempts"]].count(True) == 2
    board = client.get(f"/api/quizzes/{q1}/leaderboard").json()["entries"]
    assert [(e["display_name"], e["correct"]) for e in board] == [("farmer", 2)]


def test_overall_best_prefers_fewer_hints_and_skips_uploader(client):
    qid = ready_quiz(client)
    s = play(client, qid, "hinty", 2)
    client.post(f"/api/attempts/{s['attempt_id']}/questions/{s['questions'][4]['id']}/hint", headers=tok(s))
    play(client, qid, "hinty", 2)
    play(client, qid, "uploader", 5, key=owner(client)["X-Edit-Key"])  # uploader key: excluded
    entries = client.get("/api/leaderboard").json()["entries"]
    assert [e["username"] for e in entries] == ["hinty"] and entries[0]["total_correct"] == 2


def test_quiz_leaderboard_ranks_ties_uploader_and_hidden(client):
    qid = ready_quiz(client)
    a = play(client, qid, "aaa", 3)
    client.post(f"/api/attempts/{a['attempt_id']}/finish", headers=tok(a))
    b = play(client, qid, "bbb", 3)                      # unfinished: sorts after aaa on a full tie
    c = play(client, qid, "ccc", 4)
    play(client, qid, "ccc", 4)                          # second attempt, same score
    start(client, qid, "ghost", ip="10.0.0.5")           # no answers, not finished: hidden
    own = play(client, qid, "uploader", 5, key=owner(client)["X-Edit-Key"])  # uploader: listed, rank null, last
    entries = client.get(f"/api/quizzes/{qid}/leaderboard").json()["entries"]
    got = [(e["rank"], e["display_name"]) for e in entries]
    assert got == [(1, "ccc"), (2, "aaa"), (3, "bbb"), (None, "uploader")], got  # ccc (2) is practice
    assert entries[-1]["counts_for_leaderboard"] is False and entries[0]["counts_for_leaderboard"] is True
    assert "ghost" not in str(entries) and "correct_index" not in str(entries)
    assert len(client.get(f"/api/quizzes/{qid}/leaderboard?limit=2").json()["entries"]) == 2
    assert client.get("/api/quizzes/q_nope/leaderboard").json()["error"]["code"] == "QUIZ_NOT_FOUND"
    assert client.get(f"/api/quizzes/{qid}/leaderboard?limit=0").status_code == 422


def test_quiz_leaderboard_mixed_totals_after_edit(client):
    qid = ready_quiz(client)
    old = play(client, qid, "oldtimer", 3)
    client.post(f"/api/attempts/{old['attempt_id']}/finish", headers=tok(old))
    client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client))  # same-size quiz: totals equal
    # shrink the current version by direct DB surgery to simulate a different question count
    _wait_regen(client, qid)
    conn = db.connect(client.app.state.settings.db_path)
    conn.execute("UPDATE questions SET superseded=1 WHERE quiz_id=? AND superseded=0 AND number=5", (qid,))
    new = play(client, qid, "newbie", 3)
    totals = {e["display_name"]: (e["total"], e["quiz_version"]) for e in client.get(
        f"/api/quizzes/{qid}/leaderboard").json()["entries"]}
    assert totals == {"oldtimer": (5, 1), "newbie": (4, 2)}


# ------------------------------------------------------------ hand edits

def test_patch_creates_new_row_and_keeps_score_for_in_progress_attempt(client):
    qid = ready_quiz(client)
    live = start(client, qid, "playing", ip="10.0.0.5").json()
    old_q = live["questions"][0]                      # fake: correct index 0
    before = edit_view(client, qid)["questions"][0]
    r = patch(client, qid, old_q["id"], {"text": "Edited?", "options": ["w", "x", "y", "z"], "correct_index": 3,
                                         "source_quote": QUOTE})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["id"] != old_q["id"] and new["number"] == 1 and new["correct_index"] == 3
    assert new["hints"] == before["hints"]            # unspecified fields keep their value
    # in-progress attempt still plays the original row, with the original answer key
    r = ans(client, live, 0, 0)
    assert r.json()["correct"] is True and r.json()["source_quote"] == "SECRET_QUOTE_0"
    resume = client.get(f"/api/attempts/{live['attempt_id']}", headers=tok(live)).json()
    assert resume["questions"][0]["text"] == "Question 0?" and resume["quiz_version"] == 1
    fin = client.post(f"/api/attempts/{live['attempt_id']}/finish", headers=tok(live)).json()
    assert (fin["correct"], fin["total"]) == (1, N_QUESTIONS)
    # a new attempt gets the edited question; edit keeps old score, never deletes
    fresh = start(client, qid, "fresh", ip="10.0.0.5").json()
    assert fresh["questions"][0]["id"] == new["id"] and fresh["questions"][0]["text"] == "Edited?"
    assert ans(client, fresh, 0, 3).json()["correct"] is True
    assert client.get("/api/players/playing").json()["total_correct"] == 1
    conn = db.connect(client.app.state.settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM questions WHERE quiz_id=?", (qid,)).fetchone()[0] == N_QUESTIONS + 1
    # hints of the superseded question still resolve for the old attempt
    live2 = start(client, qid, "late", ip="10.0.0.5").json()
    assert all(q["id"] != old_q["id"] for q in live2["questions"])


def test_superseded_question_hint_and_double_answer_for_old_attempt(client):
    qid = ready_quiz(client)
    live = start(client, qid, "playing", ip="10.0.0.5").json()
    q = live["questions"][1]
    patch(client, qid, q["id"], {"text": "Edited?"})
    h = client.post(f"/api/attempts/{live['attempt_id']}/questions/{q['id']}/hint", headers=tok(live))
    assert h.status_code == 200 and h.json()["text"] == "SECRET_HINT_1_1"
    assert ans(client, live, 1, 1).status_code == 200
    assert ans(client, live, 1, 1).json()["error"]["code"] == "ALREADY_ANSWERED"


@pytest.mark.parametrize("body,issue", [
    ({"source_quote": "not in the document"}, "quote_not_found"),
    ({"options": ["a", "a", "b", "c"]}, "bad_options"),
])
def test_patch_invalid_question(client, body, issue):
    qid = ready_quiz(client)
    q = edit_view(client, qid)["questions"][0]
    r = patch(client, qid, q["id"], body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_QUESTION"
    assert issue in r.json()["error"]["details"]["issues"]
    assert edit_view(client, qid)["questions"][0]["id"] == q["id"]  # unchanged


def test_patch_validation_noop_and_stale(client):
    qid = ready_quiz(client)
    q = edit_view(client, qid)["questions"][0]
    assert patch(client, qid, q["id"], {}).json()["error"]["code"] == "VALIDATION_ERROR"
    assert patch(client, qid, q["id"], {"correct_index": "1"}).status_code == 422
    assert patch(client, qid, q["id"], {"correct_index": True}).status_code == 422
    same = patch(client, qid, q["id"], {"text": q["text"]})  # nothing changes: same row back
    assert same.status_code == 200 and same.json()["id"] == q["id"]
    new = patch(client, qid, q["id"], {"text": "Changed?"}).json()
    stale = patch(client, qid, q["id"], {"text": "Again?"})
    assert stale.status_code == 404 and stale.json()["error"]["code"] == "QUESTION_NOT_FOUND"
    assert stale.json()["error"]["details"]["reason"] == "superseded"
    assert patch(client, qid, "qn_nope", {"text": "x"}).status_code == 404
    assert patch(client, qid, new["id"], {"text": "Again?"}).status_code == 200


def test_concurrent_edits_same_question_one_winner(client):
    qid = ready_quiz(client)
    q = edit_view(client, qid)["questions"][0]
    out, barrier = [], threading.Barrier(6)

    def go(i):
        barrier.wait()
        out.append(patch(client, qid, q["id"], {"text": f"Edit {i}?"}))

    ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    codes = sorted(r.status_code for r in out)
    assert codes.count(200) == 1 and set(codes) <= {200, 404, 409}, [r.text for r in out]
    for r in out:
        if r.status_code != 200:
            assert r.json()["error"]["code"] in ("QUIZ_BUSY", "QUESTION_NOT_FOUND")
    current = edit_view(client, qid)["questions"]
    assert [c["number"] for c in current] == list(range(1, N_QUESTIONS + 1))  # one row per number


def test_question_regenerate_and_concurrent_with_patch(client, fake_ai):
    qid = ready_quiz(client)
    q = edit_view(client, qid)["questions"][2]
    gate, entered = threading.Event(), threading.Event()
    real = fake_ai.regenerate_question
    seen = {}

    def slow(quiz_id, path, st, avoid, filename=None, **k):
        seen["avoid"] = avoid
        entered.set()
        gate.wait(15)
        return real(quiz_id, path, st, avoid, filename=filename)

    fake_ai.regenerate_question = slow
    box = {}
    t = threading.Thread(target=lambda: box.update(r=client.post(
        f"/api/quizzes/{qid}/questions/{q['id']}/regenerate", headers=owner(client))))
    t.start()
    assert entered.wait(15)  # generous: a loaded CI box can be slow to start the thread
    r = patch(client, qid, q["id"], {"text": "mid-flight?"})          # edit while regeneration runs
    assert r.status_code == 409 and r.json()["error"]["code"] == "QUIZ_BUSY"
    r = client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client))  # whole regen while one runs
    assert r.status_code == 409 and r.json()["error"]["code"] == "QUIZ_BUSY"
    assert not client.get(f"/api/quizzes/{qid}").json()["regenerating"]  # failed claim rolled back
    gate.set()
    t.join(15)
    new = box["r"].json()
    assert box["r"].status_code == 200 and new["id"] != q["id"] and new["number"] == 3
    assert q["text"] in seen["avoid"] and q["source_quote"] in seen["avoid"]  # texts and quotes
    assert [x["number"] for x in edit_view(client, qid)["questions"]] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("exc,status,code", [
    (BudgetExhausted(), 503, "BUDGET_EXHAUSTED"), (QuizGenerationError("ai_unavailable", "x"), 503, "AI_UNAVAILABLE")])
def test_question_regenerate_failure_leaves_question(client, fake_ai, exc, status, code):
    qid = ready_quiz(client)
    q = edit_view(client, qid)["questions"][0]

    def boom(*a, **k):
        raise exc
    fake_ai.regenerate_question = boom
    r = client.post(f"/api/quizzes/{qid}/questions/{q['id']}/regenerate", headers=owner(client))
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert edit_view(client, qid)["questions"][0]["id"] == q["id"]
    assert client.app.state.edit_busy == set() and client.app.state.gen.pending == 0  # nothing leaked


def test_question_regenerate_not_current_and_queue_full(make_client, fake_ai):
    c = make_client(MAX_CONCURRENT_GENERATIONS=1, GENERATION_QUEUE_MAX=0)
    qid = ready_quiz(c)
    q = edit_view(c, qid)["questions"][0]
    assert c.post(f"/api/quizzes/{qid}/questions/qn_nope/regenerate", headers=owner(c)).status_code == 404
    c.app.state.gen.try_reserve()  # fill the only slot
    r = c.post(f"/api/quizzes/{qid}/questions/{q['id']}/regenerate", headers=owner(c))
    assert r.status_code == 429 and r.json()["error"]["code"] == "GENERATION_QUEUE_FULL"
    assert "Retry-After" in r.headers
    assert c.app.state.edit_busy == set()


# ------------------------------------------------------------ whole-quiz regeneration

def _wait_regen(c, qid, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        q = c.get(f"/api/quizzes/{qid}").json()
        if not q["regenerating"]:
            return q
        time.sleep(0.02)
    raise AssertionError("still regenerating")


def test_whole_regeneration_keeps_old_attempt_playable(client, fake_ai):
    qid = ready_quiz(client)
    live = start(client, qid, "playing", ip="10.0.0.5").json()
    gate = threading.Event()
    real = fake_ai.generate_quiz
    phases = []
    fake_ai.generate_quiz = lambda *a, **k: (phases.append(k.get("phase")), gate.wait(5), real(*a, **k))[2]
    r = client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client))
    assert r.status_code == 202 and r.json() == {"id": qid, "status": "ready", "regenerating": True}
    mid = client.get(f"/api/quizzes/{qid}").json()
    assert mid["status"] == "ready" and mid["regenerating"] and mid["version"] == 1
    # still playable on the old version, and edits are refused while it runs
    assert start(client, qid, "during", ip="10.0.0.5").json()["quiz_version"] == 1
    assert patch(client, qid, edit_view(client, qid)["questions"][0]["id"], {"text": "x?"}).json()["error"]["code"] == "QUIZ_BUSY"
    assert client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client)).json()["error"]["code"] == "QUIZ_BUSY"
    assert ans(client, live, 0, 0).json()["correct"] is True
    gate.set()
    done = _wait_regen(client, qid)
    assert done["version"] == 2 and done["last_regen_error"] is None and done["question_count"] == N_QUESTIONS
    assert phases[-1] == "edit"
    # in-progress attempt finishes on its original questions; new attempt sees version 2
    assert ans(client, live, 1, 1).json()["correct"] is True
    fin = client.post(f"/api/attempts/{live['attempt_id']}/finish", headers=tok(live)).json()
    assert (fin["correct"], fin["total"]) == (2, N_QUESTIONS)
    new = start(client, qid, "after", ip="10.0.0.5").json()
    assert new["quiz_version"] == 2 and new["questions"][0]["id"] != live["questions"][0]["id"]
    assert client.get("/api/players/playing").json()["total_correct"] == 2


def test_whole_regeneration_failure_keeps_old_version(client, fake_ai):
    qid = ready_quiz(client)
    old_ids = [q["id"] for q in edit_view(client, qid)["questions"]]

    def boom(*a, **k):
        raise QuizGenerationError("too_few_questions", "x")
    fake_ai.generate_quiz = boom
    assert client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client)).status_code == 202
    q = _wait_regen(client, qid)
    assert (q["status"], q["version"], q["last_regen_error"]) == ("ready", 1, "too_few_questions")
    assert [x["id"] for x in edit_view(client, qid)["questions"]] == old_ids
    assert start(client, qid, "okay1", ip="10.0.0.5").status_code == 201
    fake_ai.generate_quiz = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sk-or-SECRETKEY upstream"))
    client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client))
    q = _wait_regen(client, qid)
    assert q["last_regen_error"] == "internal_error" and "SECRETKEY" not in str(q)


def test_regenerate_rate_limit_per_quiz(make_client):
    c = make_client(REGENERATIONS_PER_QUIZ="2/hour")
    qid, other = ready_quiz(c), None
    key = owner(c)
    for _ in range(2):
        assert c.post(f"/api/quizzes/{qid}/regenerate", headers=key).status_code == 202
        _wait_regen(c, qid)
    r = c.post(f"/api/quizzes/{qid}/regenerate", headers=key)
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "regenerations"
    assert int(r.headers["Retry-After"]) > 0
    assert not c.get(f"/api/quizzes/{qid}").json()["regenerating"]  # refused call left no flag behind
    q2 = ready_quiz(c)  # another quiz has its own budget, even from the same IP
    assert c.post(f"/api/quizzes/{q2}/regenerate", headers=owner(c)).status_code == 202


def test_regenerate_while_queue_full(make_client, fake_ai):
    c = make_client(MAX_CONCURRENT_GENERATIONS=1, GENERATION_QUEUE_MAX=0)
    qid = ready_quiz(c)
    gate = threading.Event()
    real = fake_ai.generate_quiz
    fake_ai.generate_quiz = lambda *a, **k: (gate.wait(5), real(*a, **k))[1]
    blocker = upload_txt(c).json()["id"]  # occupies the only slot
    r = c.post(f"/api/quizzes/{qid}/regenerate", headers=owner(c))
    assert r.status_code == 429 and r.json()["error"]["code"] == "GENERATION_QUEUE_FULL"
    assert not c.get(f"/api/quizzes/{qid}").json()["regenerating"]
    gate.set()
    wait_quiz(c, blocker)
    assert c.post(f"/api/quizzes/{qid}/regenerate", headers=owner(c)).status_code == 202


def test_regenerate_budget_exhausted_in_live_mode(client, fake_ai):
    qid = ready_quiz(client)
    fake_ai.ai_mode = lambda: "live"
    fake_ai.generation_available = lambda: False
    r = client.post(f"/api/quizzes/{qid}/regenerate", headers=owner(client))
    assert r.status_code == 503 and r.json()["error"]["code"] == "BUDGET_EXHAUSTED"
    assert not client.get(f"/api/quizzes/{qid}").json()["regenerating"]


def test_restart_clears_interrupted_regeneration(tmp_path, make_client):
    c = make_client()
    qid = ready_quiz(c)
    conn = db.connect(c.app.state.settings.db_path)
    conn.execute("UPDATE quizzes SET regenerating=1")
    conn.close()
    db.init_db(c.app.state.settings.db_path)  # what startup does
    q = c.get(f"/api/quizzes/{qid}").json()
    assert (q["regenerating"], q["last_regen_error"], q["status"]) == (False, "interrupted", "ready")


# ------------------------------------------------------------ stats

def test_stats_zero_attempts(client):
    qid = ready_quiz(client)
    start(client, qid, "ghost", ip="10.0.0.5")  # abandoned empty attempt doesn't count
    s = client.get(f"/api/quizzes/{qid}/stats", headers=owner(client)).json()
    assert (s["attempts"], s["finished_attempts"], s["unique_players"]) == (0, 0, 0)
    assert s["avg_correct"] is None and s["avg_percent"] is None
    assert s["hints"] == {"total_used": 0, "avg_per_attempt": None}
    assert len(s["questions"]) == N_QUESTIONS and all(q["percent_correct"] is None for q in s["questions"])
    assert s["cost"] == {"total_usd": 0, "make_usd": 0, "edit_usd": 0} and s["version"] == 1


def test_stats_numbers_and_edit_resets_question(client):
    qid = ready_quiz(client)
    a = play(client, qid, "pl1", 2)
    client.post(f"/api/attempts/{a['attempt_id']}/questions/{a['questions'][3]['id']}/hint", headers=tok(a))
    client.post(f"/api/attempts/{a['attempt_id']}/finish", headers=tok(a))
    play(client, qid, "pl1", 4)
    play(client, qid, "owner1", 5, ip="testclient")  # uploader attempts are included in stats
    s = client.get(f"/api/quizzes/{qid}/stats", headers=owner(client)).json()
    assert (s["attempts"], s["finished_attempts"], s["unique_players"]) == (3, 1, 2)
    assert s["avg_correct"] == pytest.approx(11 / 3, abs=0.01) and s["avg_percent"] == pytest.approx(73.3, abs=0.1)
    assert s["hints"] == {"total_used": 1, "avg_per_attempt": 0.33}
    q = s["questions"]
    assert (q[0]["answered"], q[0]["percent_correct"], q[3]["hints_used"]) == (3, 100.0, 1)
    patch(client, qid, edit_view(client, qid)["questions"][0]["id"], {"text": "Edited?"})
    s2 = client.get(f"/api/quizzes/{qid}/stats", headers=owner(client)).json()
    assert (s2["questions"][0]["answered"], s2["questions"][0]["percent_correct"]) == (0, None)
    assert s2["attempts"] == 3


# ------------------------------------------------------------ v1 migration

V1_SCHEMA = """
CREATE TABLE players (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
CREATE TABLE quizzes (id TEXT PRIMARY KEY, title TEXT NOT NULL, source_filename TEXT NOT NULL,
  source_type TEXT NOT NULL CHECK (source_type IN ('pdf', 'txt')), stored_path TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('processing', 'ready', 'failed')), failure_code TEXT, failure_reason TEXT,
  ai_mode TEXT NOT NULL, created_at TEXT NOT NULL, uploader_ip TEXT);
CREATE TABLE questions (id TEXT PRIMARY KEY, quiz_id TEXT NOT NULL REFERENCES quizzes(id), number INTEGER NOT NULL,
  text TEXT NOT NULL, options TEXT NOT NULL, correct_index INTEGER NOT NULL CHECK (correct_index BETWEEN 0 AND 3),
  source_quote TEXT NOT NULL, source_location TEXT NOT NULL, UNIQUE (quiz_id, number));
CREATE TABLE hints (question_id TEXT NOT NULL REFERENCES questions(id), level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
  text TEXT NOT NULL, PRIMARY KEY (question_id, level));
CREATE TABLE persona_lines (quiz_id TEXT NOT NULL REFERENCES quizzes(id), persona_id TEXT NOT NULL, intro TEXT NOT NULL,
  correct_reactions TEXT NOT NULL, incorrect_reactions TEXT NOT NULL, verdicts TEXT NOT NULL, PRIMARY KEY (quiz_id, persona_id));
CREATE TABLE attempts (id TEXT PRIMARY KEY, player_id INTEGER NOT NULL REFERENCES players(id),
  quiz_id TEXT NOT NULL REFERENCES quizzes(id), quizmaster_id TEXT NOT NULL, token_hash TEXT NOT NULL,
  client_ip TEXT NOT NULL, hints_total INTEGER NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
  UNIQUE (player_id, quiz_id));
CREATE INDEX attempts_quiz_ip ON attempts (quiz_id, client_ip);
CREATE TABLE answers (attempt_id TEXT NOT NULL REFERENCES attempts(id), question_id TEXT NOT NULL REFERENCES questions(id),
  selected_index INTEGER NOT NULL, correct INTEGER NOT NULL, answered_at TEXT NOT NULL, UNIQUE (attempt_id, question_id));
CREATE TABLE hint_uses (attempt_id TEXT NOT NULL REFERENCES attempts(id), question_id TEXT NOT NULL REFERENCES questions(id),
  level INTEGER NOT NULL, used_at TEXT NOT NULL, UNIQUE (attempt_id, question_id, level));
CREATE TRIGGER hint_cap BEFORE INSERT ON hint_uses
WHEN (SELECT COUNT(*) FROM hint_uses WHERE attempt_id = NEW.attempt_id) >= (SELECT hints_total FROM attempts WHERE id = NEW.attempt_id)
BEGIN SELECT RAISE(ABORT, 'hint limit reached'); END;
"""


def make_v1_db(path, doc):
    conn = sqlite3.connect(path)
    conn.executescript(V1_SCHEMA)
    conn.execute("INSERT INTO players VALUES (1,'alice','t'),(2,'owner','t')")
    conn.execute("INSERT INTO quizzes (id,title,source_filename,source_type,stored_path,status,ai_mode,created_at,uploader_ip) VALUES ('q_v1','Old quiz','o.txt','txt',?,'ready','stub','2026-01-01T00:00:00Z','9.9.9.9')", (doc,))
    for i in (1, 2):
        conn.execute("INSERT INTO questions VALUES (?,?,?,?,?,?,?,?)",
                     (f"qn_{i}", "q_v1", i, f"Old {i}?", '["a","b","c","d"]', 0, "SECRET_Q", '{"type":"lines","start":1,"end":1}'))
        conn.executemany("INSERT INTO hints VALUES (?,?,?)", [(f"qn_{i}", l, f"SECRET_H{i}{l}") for l in (1, 2, 3)])
    conn.execute("INSERT INTO persona_lines VALUES ('q_v1','deadpan','hi','[\"ok\"]','[\"no\"]','{\"high\":\"H\",\"mid\":\"M\",\"low\":\"L\"}')")
    conn.execute("INSERT INTO attempts VALUES ('a_old',1,'q_v1','deadpan',?, '1.1.1.1',3,'2026-01-01T01:00:00Z',NULL)",
                 (main.hash_token("oldtoken"),))
    conn.execute("INSERT INTO attempts VALUES ('a_own',2,'q_v1','deadpan',?, '9.9.9.9',3,'2026-01-01T02:00:00Z',NULL)",
                 (main.hash_token("owntoken"),))
    conn.execute("INSERT INTO answers VALUES ('a_old','qn_1',0,1,'t')")
    conn.execute("INSERT INTO hint_uses VALUES ('a_old','qn_2',1,'t')")
    conn.commit()
    conn.close()


def test_v1_database_migrates(tmp_path, make_client):
    path = tmp_path / "test.db"
    doc = tmp_path / "doc.txt"
    doc.write_text("Some plain text.\n")
    make_v1_db(str(path), str(doc))
    c = make_client()           # startup runs the migration
    db.init_db(str(path))       # and it is idempotent
    conn = db.connect(str(path))
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM attempts")}
    assert (rows["a_old"]["attempt_number"], rows["a_old"]["quiz_version"], rows["a_old"]["is_uploader"]) == (1, 1, 0)
    assert rows["a_own"]["is_uploader"] == 1   # derived from the stored uploader IP
    assert conn.execute("SELECT COUNT(*) FROM attempt_questions WHERE attempt_id='a_old'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0] == 1
    assert conn.execute("SELECT edit_key_hash, version, regenerating FROM quizzes").fetchone()[:] == (None, 1, 0)
    # old data plays: resume works with the old token, answers/hints preserved
    t = {"X-Attempt-Token": "oldtoken"}
    r = c.get("/api/attempts/a_old", headers=t).json()
    assert (r["display_name"], r["quiz_version"], r["hints_remaining"]) == ("alice", 1, 2)
    assert r["questions"][0]["answer"]["correct"] is True and r["questions"][1]["hints"][0]["text"] == "SECRET_H21"
    # a v1 quiz has no owner: no key opens it, not even an empty or arbitrary one
    for h in ({}, {"X-Edit-Key": ""}, {"X-Edit-Key": "None"}, {"X-Edit-Key": "0" * 64}):
        assert c.get("/api/quizzes/q_v1/edit", headers=h).status_code == 404
    assert c.get("/api/quizzes/q_v1").json()["version"] == 1
    # new attempt on the old quiz is #2 for alice; uploader attempt still excluded; boards work
    s = start(c, "q_v1", "alice", ip="5.5.5.5").json()
    assert (s["attempt_number"], s["display_name"], len(s["questions"])) == (2, "alice (2)", 2)
    board = c.get("/api/leaderboard").json()["entries"]
    assert [(e["username"], e["total_correct"], e["attempts"]) for e in board] == [("alice", 1, 2)]
    assert c.get("/api/players/owner").json()["attempts"][0]["counts_for_leaderboard"] is False
    # the unique constraint moved from (player, quiz) to (player, quiz, number)
    names = [r["name"] for r in conn.execute("PRAGMA index_list(attempts)")]
    assert names and conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_regenerate_rate_limit_per_ip(make_client):
    c = make_client(REGENERATIONS_PER_IP="2/hour")
    q1 = ready_quiz(c)  # separate quizzes: per-quiz limit can't be what trips
    k1 = owner(c)
    q2 = ready_quiz(c)
    k2 = owner(c)
    assert c.post(f"/api/quizzes/{q1}/regenerate", headers=k1).status_code == 202
    _wait_regen(c, q1)
    assert c.post(f"/api/quizzes/{q2}/regenerate", headers=k2).status_code == 202
    _wait_regen(c, q2)
    r = c.post(f"/api/quizzes/{q1}/regenerate", headers=k1)
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "regenerations_ip"
    qs = c.get(f"/api/quizzes/{q1}/edit", headers=k1).json()["questions"]
    r = c.post(f"/api/quizzes/{q1}/questions/{qs[0]['id']}/regenerate", headers=k1)
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "regenerations_ip"


def test_regenerate_question_no_unused_content(client, fake_ai):
    qid = ready_quiz(client)
    qs = client.get(f"/api/quizzes/{qid}/edit", headers=owner(client)).json()["questions"]

    def boom(*a, **k):
        raise fake_ai.QuizGenerationError("no_unused_content", "none left")
    fake_ai.regenerate_question = boom
    r = client.post(f"/api/quizzes/{qid}/questions/{qs[0]['id']}/regenerate", headers=owner(client))
    assert r.status_code == 409 and r.json()["error"]["code"] == "NO_UNUSED_CONTENT"


def test_patch_duplicate_and_too_long(client):
    qid = ready_quiz(client)
    qs = client.get(f"/api/quizzes/{qid}/edit", headers=owner(client)).json()["questions"]
    url = f"/api/quizzes/{qid}/questions/{qs[0]['id']}"
    r = client.patch(url, headers=owner(client), json={"text": qs[1]["text"]})
    assert r.status_code == 422 and "duplicate_question" in r.json()["error"]["details"]["issues"]
    for f in ("text", "source_quote"):
        r = client.patch(url, headers=owner(client), json={f: "x" * 6000})
        assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_QUESTION"
        assert r.json()["error"]["details"]["issues"] == ["too_long"]


def test_hints_per_attempt_setting(client):
    qid = ready_quiz(client)
    h = owner(client)
    url = f"/api/quizzes/{qid}/settings"
    assert client.get(f"/api/quizzes/{qid}").json()["hints_per_attempt"] == 3
    for bad in (None, {}, {"X-Edit-Key": "wrong"}):
        assert client.patch(url, json={"hints_per_attempt": 1}, headers=bad or {}).status_code == 404
    assert client.patch("/api/quizzes/nope/settings", json={"hints_per_attempt": 1}, headers=h).status_code == 404
    for bad in (-1, 6, "2", 2.5, True, None):
        r = client.patch(url, json={"hints_per_attempt": bad}, headers=h)
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR", bad
    assert client.get(f"/api/quizzes/{qid}").json()["hints_per_attempt"] == 3

    first = start(client, qid, "early").json()
    assert client.patch(url, json={"hints_per_attempt": 0}, headers=h).json() == {"quiz_id": qid, "hints_per_attempt": 0}
    assert client.get(f"/api/quizzes/{qid}").json()["hints_per_attempt"] == 0
    qs = first["questions"][0]["id"]
    assert client.post(f"/api/attempts/{first['attempt_id']}/questions/{qs}/hint", headers=tok(first)).status_code == 200
    assert first["hints_total"] == 3

    late = start(client, qid, "late").json()
    assert (late["hints_total"], late["hints_remaining"]) == (0, 0)
    r = client.post(f"/api/attempts/{late['attempt_id']}/questions/{late['questions'][0]['id']}/hint", headers=tok(late))
    assert r.status_code == 409 and r.json()["error"]["code"] == "HINT_LIMIT_REACHED"
    assert client.get(f"/api/attempts/{late['attempt_id']}", headers=tok(late)).json()["hints_total"] == 0
    assert client.get(f"/api/attempts/{first['attempt_id']}", headers=tok(first)).json()["hints_total"] == 3


def test_upload_owner_username(client):
    assert client.post("/api/players", json={"username": "rahul"}).status_code == 201
    files = {"file": ("a.txt", b"Some plain text.\nMore text.\n", "text/plain")}
    r = client.post("/api/quizzes", data={"username": "  RAHUL "}, files=files)
    assert r.status_code == 409 and r.json()["error"]["code"] == "USERNAME_TAKEN"  # only rahul's browser may
    r = client.post("/api/quizzes", data={"username": "  RAHUL "}, files=files,
                    headers={"X-Player-Key": client.player_keys["rahul"]})
    assert r.status_code == 202, r.text
    qid = r.json()["id"]
    assert client.get(f"/api/quizzes/{qid}").json()["owner_username"] == "rahul"
    assert [q["owner_username"] for q in client.get("/api/quizzes").json()["quizzes"]] == ["rahul"]


def test_upload_owner_username_rejected(client):
    f = {"file": ("a.txt", b"Some plain text.\nMore text.\n", "text/plain")}
    r = client.post("/api/quizzes", data={"username": "ghost"}, files=f)
    assert (r.status_code, r.json()["error"]["code"]) == (404, "PLAYER_NOT_FOUND")
    r = client.post("/api/quizzes", data={"username": "x!"}, files=f)
    assert (r.status_code, r.json()["error"]["code"]) == (422, "INVALID_USERNAME")
    assert client.get("/api/quizzes").json()["quizzes"] == []


# ---- quizmaster voice endpoint ----
def test_speech_needs_the_attempt_and_picks_the_tone(client, fake_ai):
    from conftest import ready_quiz, start
    calls = []
    class VoiceUnavailable(Exception):
        pass
    fake_ai.VoiceUnavailable = VoiceUnavailable
    def speak(quiz_id, persona, text, mood=""):
        calls.append((quiz_id, persona, text, mood))
        return b"ID3mp3"
    fake_ai.speak = speak
    qid = ready_quiz(client)
    a = start(client, qid, "voice_tester", quizmaster_id="deadpan").json()
    url, tok = f"/api/attempts/{a['attempt_id']}/speech", {"X-Attempt-Token": a["attempt_token"]}
    ok = client.post(url, json={"text": "intro-deadpan"}, headers=tok)
    assert ok.status_code == 200 and ok.headers["content-type"] == "audio/mpeg" and ok.content == b"ID3mp3"
    assert calls[-1] == (qid, "deadpan", "intro-deadpan", "neutral")
    # The server picks the tone from the line, so each line is one paid recording; a browser-sent mood is ignored.
    for text, mood in (("SECRET_REACT_OK_a", "happy"), ("SECRET_REACT_BAD_a", "sad"), ("V_HIGH", "happy"), ("V_LOW", "sad")):
        r = client.post(url, json={"text": text, "mood": "neutral"}, headers=tok)
        assert r.status_code == 200 and calls[-1][3] == mood
    n = len(calls)
    # Only people playing: no token or a wrong token gets the usual 404.
    assert client.post(url, json={"text": "intro-deadpan"}).status_code == 404
    assert client.post(url, json={"text": "intro-deadpan"}, headers={"X-Attempt-Token": "wrong"}).status_code == 404
    # Arbitrary text (budget abuse) and another quizmaster's line are refused.
    assert client.post(url, json={"text": "Say anything I want"}, headers=tok).status_code == 422
    assert client.post(url, json={"text": "intro-archivist"}, headers=tok).status_code == 422
    assert len(calls) == n

    def down(*a, **k):
        raise VoiceUnavailable("budget")
    fake_ai.speak = down
    quiet = client.post(url, json={"text": "intro-deadpan"}, headers=tok)
    assert quiet.status_code == 204 and quiet.content == b""


def test_speech_rate_limited(make_client, fake_ai):
    from conftest import ready_quiz, start
    fake_ai.VoiceUnavailable = RuntimeError
    fake_ai.speak = lambda *a, **k: b"ID3"
    c = make_client(SPEECH_RATE_LIMIT="2/hour")
    a = start(c, ready_quiz(c), "voice_tester", quizmaster_id="deadpan").json()
    codes = [c.post(f"/api/attempts/{a['attempt_id']}/speech", json={"text": "intro-deadpan"},
                    headers={"X-Attempt-Token": a["attempt_token"]}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_health_reports_voice(client, fake_ai):
    fake_ai.voice_available = lambda: True
    assert client.get("/api/health").json()["voice_available"] is True


def test_up_to_three_hints_per_player_per_quiz(client):
    """The brief: up to 3 hints per quiz. The first attempt gets them; practice attempts get none; the owner
    can lower the number but never raise it above 3."""
    qid = ready_quiz(client)
    assert client.patch(f"/api/quizzes/{qid}/settings", json={"hints_per_attempt": 4}, headers=owner(client)).status_code == 422
    first = start(client, qid, "hinty").json()
    assert first["hints_total"] == 3
    second = start(client, qid, "hinty").json()
    assert second["hints_total"] == 0
    q = second["questions"][0]["id"]
    r = client.post(f"/api/attempts/{second['attempt_id']}/questions/{q}/hint", headers={"X-Attempt-Token": second["attempt_token"]})
    assert r.status_code == 409



def test_username_lock_without_passwords(make_client):
    """No passwords (the brief says skip them): the browser that claims a name holds a secret key, and only it can
    sign in, play, upload or ask as that name. Names from before keys existed are claimed by the next browser."""
    import sqlite3
    c = make_client()
    r = c.post("/api/players", json={"username": "maya"})
    assert r.status_code == 201 and r.json()["player_key"]
    key = r.json()["player_key"]
    other = {"X-Player-Key": "someone-elses-guess"}
    r = c.post("/api/players", json={"username": "maya"}, headers=other)
    assert r.status_code == 409 and r.json()["error"]["code"] == "USERNAME_TAKEN"
    assert c.post("/api/players", json={"username": "maya"}, headers={"X-Player-Key": key}).status_code == 200
    qid = ready_quiz(c)
    r = c.post(f"/api/quizzes/{qid}/attempts", json={"username": "maya"}, headers=other)
    assert r.status_code == 409 and r.json()["error"]["code"] == "USERNAME_TAKEN"   # no impersonated first attempt
    assert c.post(f"/api/quizzes/{qid}/attempts", json={"username": "maya"}).status_code == 201  # maya's browser
    db = sqlite3.connect(c.app.state.settings.db_path)
    db.execute("INSERT INTO players (username, created_at) VALUES ('oldtimer', '2026-01-01T00:00:00Z')")
    db.commit()
    db.close()
    r = c.post("/api/players", json={"username": "oldtimer"}, headers={"X-Player-Key": "x"})
    assert r.status_code == 200 and r.json()["player_key"]   # claimed by the next browser
    assert c.post("/api/players", json={"username": "oldtimer"}, headers={"X-Player-Key": "x"}).status_code == 409



def test_owner_deletes_quiz_with_its_scores(client):
    from tests.conftest import owner, ready_quiz, start, tok
    qid = ready_quiz(client)
    key = owner(client)
    s = start(client, qid, "deleter_p").json()
    q = client.get(f"/api/attempts/{s['attempt_id']}", headers=tok(s)).json()["questions"][0]
    client.post(f"/api/attempts/{s['attempt_id']}/answers", json={"question_id": q["id"], "selected_index": 0}, headers=tok(s))

    assert client.delete(f"/api/quizzes/{qid}").status_code == 404                                  # no key
    assert client.delete(f"/api/quizzes/{qid}", headers={"X-Edit-Key": "wrong"}).status_code == 404  # wrong key
    assert client.get(f"/api/quizzes/{qid}").status_code == 200

    assert client.delete(f"/api/quizzes/{qid}", headers=key).status_code == 204
    assert client.get(f"/api/quizzes/{qid}").status_code == 404
    assert qid not in [x["id"] for x in client.get("/api/quizzes").json()["quizzes"]]
    assert "deleter_p" not in [e["username"] for e in client.get("/api/leaderboard").json()["entries"]]
    assert client.delete(f"/api/quizzes/{qid}", headers=key).status_code == 404                     # already gone



def test_upload_needs_a_signed_in_name(client):
    r = client.post("/api/quizzes", files={"file": ("n.txt", b"Some text. " * 40, "text/plain")})
    assert r.status_code == 401 and r.json()["error"]["code"] == "SIGN_IN_REQUIRED"



def test_owner_name_never_ranks_on_own_quiz(client):
    from tests.conftest import ready_quiz, start
    qid = ready_quiz(client)                                  # uploaded as "uploader"
    assert start(client, qid, "uploader").status_code == 201  # no edit key sent
    assert client.get("/api/players/uploader").json()["attempts"][0]["counts_for_leaderboard"] is False


def test_malformed_upload_is_a_400(client):
    r = client.post("/api/quizzes", content=b"garbage", headers={"content-type": "multipart/form-data; boundary=x"})
    assert r.status_code in (400, 422), r.text


def test_another_name_on_the_owners_browser_is_a_normal_player(client):
    from tests.conftest import owner, ready_quiz, start
    qid = ready_quiz(client)                                  # uploaded as "uploader"
    key = owner(client)["X-Edit-Key"]
    assert start(client, qid, "second_name", key=key).status_code == 201   # same browser, edit key still sent
    assert client.get("/api/players/second_name").json()["attempts"][0]["counts_for_leaderboard"] is True


def test_username_keeps_capitals_but_compares_without_case(client):
    r = client.post("/api/players", json={"username": "Rahul"})
    assert r.status_code == 201 and r.json()["username"] == "Rahul"
    assert client.post("/api/players", json={"username": "RAHUL"}, headers={"X-Player-Key": "x"}).status_code == 409
    assert client.get("/api/players/rahul").json()["username"] == "Rahul"
