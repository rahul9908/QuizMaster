from conftest import QuizGenerationError, ready_quiz, start, tok, upload_txt, wait_quiz, DOC
from test_retry import failed_quiz


def query(c, pairs, since=None):
    return c.post("/api/notifications/query", json={
        "quizzes": [{"quiz_id": q, "edit_key": k} for q, k in pairs], "since_id": since})


def play(c, qid, name, key=None):
    a = start(c, qid, name, key=key).json()
    c.post(f"/api/attempts/{a['attempt_id']}/answers", headers=tok(a),
           json={"question_id": a["questions"][0]["id"], "selected_index": 0})
    assert c.post(f"/api/attempts/{a['attempt_id']}/finish", headers=tok(a)).status_code == 200


def test_ready_and_attempt_finished_exclude_uploader(client):
    qid = ready_quiz(client)
    key = client.last_edit_key
    play(client, qid, "alice")
    play(client, qid, "uploader", key=key)  # uploader attempt: no notification
    r = query(client, [(qid, key)])
    assert r.status_code == 200
    ns = r.json()["notifications"]
    assert [n["type"] for n in ns] == ["attempt_finished", "quiz_ready"]  # newest first
    n = ns[0]
    assert n["quiz_title"] and n["username"] == "alice"
    assert n["data"] == {"username": "alice", "display_name": "alice", "correct": 1, "total": 5}
    assert ns[1]["data"] == {} and r.json()["latest_id"] == n["id"]


def test_wrong_key_returns_nothing(client):
    qid = ready_quiz(client)
    for k in ("wrong", ""):
        r = query(client, [(qid, k), ("q_nope", "x")])
        assert r.status_code == 200 and r.json() == {"notifications": [], "latest_id": 0}


def test_failed_notification_and_retry_requests(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai)
    key = h["X-Edit-Key"]
    assert client.post("/api/players", json={"username": "bob"}).status_code == 201
    url = f"/api/quizzes/{qid}/retry-requests"
    assert client.post(url, json={"username": "nobody"}).json()["error"]["code"] == "PLAYER_NOT_FOUND"
    r = client.post(url, json={"username": " BOB "})
    assert r.status_code == 201 and r.json() == {"requested": True, "already": False}
    r = client.post(url, json={"username": "bob"})
    assert r.status_code == 200 and r.json() == {"requested": True, "already": True}
    ns = query(client, [(qid, key)]).json()["notifications"]
    assert [n["type"] for n in ns] == ["retry_requested", "quiz_failed"]
    assert ns[0]["data"] == {"username": "bob"} and ns[1]["data"] == {"failure_code": "ai_unavailable", "retryable": True}
    # retry -> ready; after a new failure the same player may ask again
    assert client.post(f"/api/quizzes/{qid}/retry", headers=h).status_code == 202
    assert wait_quiz(client, qid)["status"] == "ready"
    assert query(client, [(qid, key)]).json()["notifications"][0]["type"] == "quiz_ready"
    assert client.post(url, json={"username": "bob"}).status_code == 409  # ready now


def test_retry_request_again_after_new_failure(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai)
    client.post("/api/players", json={"username": "bob"})
    url = f"/api/quizzes/{qid}/retry-requests"
    assert client.post(url, json={"username": "bob"}).status_code == 201
    fake_ai.generate_quiz = lambda *a, **k: (_ for _ in ()).throw(QuizGenerationError("ai_unavailable", "x"))
    client.post(f"/api/quizzes/{qid}/retry", headers=h)
    assert wait_quiz(client, qid)["status"] == "failed"
    assert client.post(url, json={"username": "bob"}).status_code == 201


def test_retry_request_not_retryable(client, fake_ai):
    client.post("/api/players", json={"username": "bob"})
    qid, _ = failed_quiz(client, fake_ai, "scanned")
    r = client.post(f"/api/quizzes/{qid}/retry-requests", json={"username": "bob"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "QUIZ_NOT_RETRYABLE"
    ready = ready_quiz(client)
    assert client.post(f"/api/quizzes/{ready}/retry-requests", json={"username": "bob"}).status_code == 409
    assert client.post("/api/quizzes/q_nope/retry-requests", json={"username": "bob"}).status_code == 404
    assert client.post(f"/api/quizzes/{qid}/retry-requests", json={"username": "x"}).status_code == 422


def test_non_retryable_failure_flag(client, fake_ai):
    qid, h = failed_quiz(client, fake_ai, "scanned")
    n = query(client, [(qid, h["X-Edit-Key"])]).json()["notifications"][0]
    assert n["type"] == "quiz_failed" and n["data"] == {"failure_code": "scanned", "retryable": False}


def test_since_id_paging_and_limits(client):
    qid = ready_quiz(client)
    key = client.last_edit_key
    first = query(client, [(qid, key)]).json()["latest_id"]
    assert query(client, [(qid, key)], since=first).json() == {"notifications": [], "latest_id": first}
    play(client, qid, "alice")
    r = query(client, [(qid, key)], since=first).json()
    assert [n["type"] for n in r["notifications"]] == ["attempt_finished"] and r["latest_id"] > first
    assert query(client, [(qid, key)] * 51).status_code == 422
    assert query(client, [(qid, key)] * 50).status_code == 200
    assert client.post("/api/notifications/query", json={"quizzes": "x"}).status_code == 422
    assert query(client, [(qid, key)], since=-1).status_code == 422


def test_other_quizzes_isolated(client):
    a = ready_quiz(client)
    ka = client.last_edit_key
    b = ready_quiz(client)
    kb = client.last_edit_key
    assert {n["quiz_id"] for n in query(client, [(a, ka), (b, "bad")]).json()["notifications"]} == {a}
    assert {n["quiz_id"] for n in query(client, [(a, ka), (b, kb)]).json()["notifications"]} == {a, b}


def test_rate_limits(make_client, fake_ai):
    c = make_client(NOTIFICATIONS_RATE_LIMIT="2/hour", RETRY_REQUEST_RATE_LIMIT="2/hour")
    assert query(c, []).status_code == 200 and query(c, []).status_code == 200
    r = query(c, [])
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "notifications"
    c.post("/api/players", json={"username": "bob"})
    for _ in range(2):
        c.post("/api/quizzes/q_x/retry-requests", json={"username": "bob"})
    r = c.post("/api/quizzes/q_x/retry-requests", json={"username": "bob"})
    assert r.status_code == 429 and r.json()["error"]["details"]["limit"] == "retry_requests"
