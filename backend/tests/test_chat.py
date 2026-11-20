"""POST /api/attempts/{id}/chat: only after finishing, capped, calm when the AI is down."""
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from conftest import BudgetExhausted, QuizGenerationError, ready_quiz, start

LINES = {p: {"off_topic": f"{p} nudge", "unavailable": f"{p} away", "limit": f"{p} done", "lead": "Doc"}
         for p in ("archivist", "quizbeard", "deadpan")}


def setup(c, fake_ai, finish=True):
    calls = []

    def chat_reply(quiz_id, persona, path, source_type, message, question=None, results=None):
        calls.append({"persona": persona, "message": message, "question": question})
        calls[-1]["results"] = results
        if "france" in message.lower():
            return {"reply": "Not in this document.", "kind": "off_topic", "sources": []}
        return {"reply": f"Answer to {message}", "kind": "answer", "sources": [{"type": "lines", "start": 1, "end": 2}]}

    fake_ai.chat_reply, fake_ai.CHAT_LINES = chat_reply, LINES
    a = start(c, ready_quiz(c), "chat_tester", quizmaster_id="quizbeard").json()
    h = {"X-Attempt-Token": a["attempt_token"]}
    if finish:
        assert c.post(f"/api/attempts/{a['attempt_id']}/finish", headers=h).status_code == 200
    return a, h, calls


def test_chat_opens_only_after_finishing(client, fake_ai):
    a, h, calls = setup(client, fake_ai, finish=False)
    url = f"/api/attempts/{a['attempt_id']}/chat"
    r = client.post(url, json={"message": "What is question 1 about?"}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "ATTEMPT_NOT_FINISHED" and calls == []
    assert client.post(url, json={"message": "hi"}, headers={"X-Attempt-Token": "wrong"}).status_code == 404


def test_chat_answers_and_counts_only_unpaid_nudges_free(make_client, fake_ai):
    c = make_client(CHAT_MESSAGES_PER_ATTEMPT="2")
    a, h, calls = setup(c, fake_ai)
    url = f"/api/attempts/{a['attempt_id']}/chat"
    first = c.post(url, json={"message": "What do ribosomes do?"}, headers=h).json()
    assert first["kind"] == "answer" and first["remaining"] == 1 and first["reply_id"] >= 1
    assert {k: calls[-1][k] for k in ("persona", "message", "question")} == {
        "persona": "quizbeard", "message": "What do ribosomes do?", "question": None}
    nudge = c.post(url, json={"message": "Capital of France?"}, headers=h).json()
    assert nudge["kind"] == "off_topic" and nudge["remaining"] == 1  # a nudge costs nothing and doesn't count
    q = c.get(f"/api/attempts/{a['attempt_id']}", headers=h).json()["questions"][0]
    explain = c.post(url, json={"message": "Explain question 1", "question_id": q["id"]}, headers=h).json()
    assert explain["remaining"] == 0 and calls[-1]["question"]["number"] == 1
    assert calls[-1]["question"]["chosen"] is None  # finished without answering
    done = c.post(url, json={"message": "One more?"}, headers=h)
    err = done.json()["error"]
    assert done.status_code == 429 and err["details"]["limit"] == "chat_attempt" and err["details"]["reply"] == "quizbeard done"
    assert c.post(url, json={"message": "   "}, headers=h).status_code in (422, 429)


def test_chat_stays_calm_when_the_ai_is_down(client, fake_ai):
    a, h, _ = setup(client, fake_ai)

    def down(*args, **kw):
        raise QuizGenerationError("ai_unavailable", "provider down")

    fake_ai.chat_reply = down
    r = client.post(f"/api/attempts/{a['attempt_id']}/chat", json={"message": "What do ribosomes do?"}, headers=h)
    body = r.json()
    assert r.status_code == 200 and body["kind"] == "unavailable" and body["reply"] == "quizbeard away"
    assert body["remaining"] == 9  # the provider may have billed it, so it counts


def test_chat_rate_limited_per_ip(make_client, fake_ai):
    c = make_client(CHAT_RATE_LIMIT="2/hour")
    a, h, _ = setup(c, fake_ai)
    url = f"/api/attempts/{a['attempt_id']}/chat"
    codes = [c.post(url, json={"message": f"Question {i} about ribosomes"}, headers=h).status_code for i in range(3)]
    assert codes == [200, 200, 429]


def test_chat_replies_use_the_browser_voice_by_default(client, fake_ai):
    a, h, _ = setup(client, fake_ai)
    fake_ai.VoiceUnavailable = RuntimeError
    fake_ai.speak = lambda *args, **kw: (_ for _ in ()).throw(AssertionError("xAI must not be called"))
    rid = client.post(f"/api/attempts/{a['attempt_id']}/chat", json={"message": "What do ribosomes do?"},
                      headers=h).json()["reply_id"]
    assert client.post(f"/api/attempts/{a['attempt_id']}/speech", json={"reply_id": rid}, headers=h).status_code == 204


def test_chat_reply_can_be_spoken_by_id_only_for_its_attempt(make_client, fake_ai):
    client = make_client(XAI_CHAT_VOICE="1")
    a, h, _ = setup(client, fake_ai)
    spoken = []
    fake_ai.VoiceUnavailable = RuntimeError
    fake_ai.speak = lambda quiz_id, persona, text, mood="": spoken.append((persona, text, mood)) or b"ID3"
    rid = client.post(f"/api/attempts/{a['attempt_id']}/chat", json={"message": "What do ribosomes do?"},
                      headers=h).json()["reply_id"]
    r = client.post(f"/api/attempts/{a['attempt_id']}/speech", json={"reply_id": rid}, headers=h)
    assert r.status_code == 200 and spoken == [("quizbeard", "Answer to What do ribosomes do?", "neutral")]
    other = start(client, ready_quiz(client), "someone_else").json()
    r = client.post(f"/api/attempts/{other['attempt_id']}/speech", json={"reply_id": rid},
                    headers={"X-Attempt-Token": other["attempt_token"]})
    assert r.status_code == 422 and len(spoken) == 1


def post(c, a, h, msg="What do ribosomes do?"):
    return c.post(f"/api/attempts/{a['attempt_id']}/chat", json={"message": msg}, headers=h)


def test_concurrent_chat_requests_cannot_exceed_the_cap(make_client, fake_ai):
    c = make_client(CHAT_MESSAGES_PER_ATTEMPT="2")
    a, h, calls = setup(c, fake_ai)
    inner = fake_ai.chat_reply

    def slow(*args, **kw):
        time.sleep(0.3)
        return inner(*args, **kw)

    fake_ai.chat_reply = slow
    with ThreadPoolExecutor(10) as pool:
        codes = sorted(pool.map(lambda i: post(c, a, h, f"Question {i}").status_code, range(10)))
    assert codes == [200, 200] + [429] * 8 and len(calls) == 2


def test_paid_off_topic_reply_counts(make_client, fake_ai):
    c = make_client(CHAT_MESSAGES_PER_ATTEMPT="2")
    a, h, calls = setup(c, fake_ai)
    fake_ai.chat_reply = lambda *args, **kw: {"reply": "No.", "kind": "off_topic", "sources": [], "paid": True}
    assert post(c, a, h).json()["remaining"] == 1
    assert post(c, a, h).json()["remaining"] == 0
    assert post(c, a, h).status_code == 429


def test_budget_refusal_does_not_count(client, fake_ai):
    a, h, _ = setup(client, fake_ai)

    def refuse(*args, **kw):
        raise BudgetExhausted()

    fake_ai.chat_reply = refuse
    body = post(client, a, h).json()
    assert body["kind"] == "unavailable" and body["remaining"] == 10


def test_rejected_reply_still_counts(client, fake_ai):
    a, h, _ = setup(client, fake_ai)

    def rejected(*args, **kw):
        raise QuizGenerationError("ai_unavailable", "reply rejected")

    fake_ai.chat_reply = rejected
    assert post(client, a, h).json()["remaining"] == 9


def test_unexpected_error_does_not_leave_a_pending_row(make_client, fake_ai, tmp_path):
    c = make_client()
    a, h, _ = setup(c, fake_ai)

    def boom(*args, **kw):
        raise RuntimeError("bug")

    fake_ai.chat_reply = boom
    assert post(c, a, h).status_code == 500
    db = sqlite3.connect(tmp_path / "test.db")
    assert db.execute("SELECT kind, counted FROM chat_messages").fetchall() == [("unavailable", 0)]


def test_pending_row_cannot_be_spoken(make_client, fake_ai, tmp_path):
    c = make_client(XAI_CHAT_VOICE="1")  # with chat voice on, a pending row is still refused
    a, h, _ = setup(c, fake_ai)
    spoken = []
    fake_ai.VoiceUnavailable = RuntimeError
    fake_ai.speak = lambda *args, **kw: spoken.append(args) or b"ID3"
    db = sqlite3.connect(tmp_path / "test.db")
    rid = db.execute("INSERT INTO chat_messages (attempt_id, reply, kind, created_at) VALUES (?, '', 'pending', 'x')",
                     (a["attempt_id"],)).lastrowid
    db.commit()
    r = c.post(f"/api/attempts/{a['attempt_id']}/speech", json={"reply_id": rid}, headers=h)
    assert r.status_code == 422 and spoken == []


def test_chat_gets_the_attempts_own_results(client, fake_ai):
    a = start(client, ready_quiz(client), "results_tester").json()
    h = {"X-Attempt-Token": a["attempt_token"]}
    qs = client.get(f"/api/attempts/{a['attempt_id']}", headers=h).json()["questions"]
    seen = []
    fake_ai.CHAT_LINES = LINES
    fake_ai.chat_reply = lambda *args, results=None, **kw: seen.append(results) or {
        "reply": "ok", "kind": "answer", "sources": []}
    # fake quiz: question i (0-based) has correct_index i % 4; answer #1 right, #2 wrong, leave the rest
    for q, pick in ((qs[0], 0), (qs[1], 3)):
        client.post(f"/api/attempts/{a['attempt_id']}/answers", headers=h,
                    json={"question_id": q["id"], "selected_index": pick})
    client.post(f"/api/attempts/{a['attempt_id']}/finish", headers=h)
    assert post(client, a, h, "Where did I go wrong?").status_code == 200
    r = seen[0]
    assert [x["number"] for x in r] == [1, 2, 3, 4, 5]
    assert r[0]["is_correct"] and r[0]["chosen"] == r[0]["correct"] == "opt00"
    assert not r[1]["is_correct"] and r[1]["chosen"] == "opt13" and r[1]["correct"] == "opt11"
    assert r[2]["chosen"] is None and r[2]["is_correct"] is False
    assert r[1]["quote"] == "SECRET_QUOTE_1" and r[1]["location"] == {"type": "lines", "start": 1, "end": 2}


def test_first_version_chat_table_is_migrated(make_client, fake_ai, tmp_path):
    """A database made by the first chat version (no `counted`, no 'pending') keeps working after an upgrade."""
    import sqlite3
    c = make_client()
    a, h, _ = setup(c, fake_ai)
    db = sqlite3.connect(tmp_path / "test.db")
    db.executescript("""DROP TABLE chat_messages;
        CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id),
            reply TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('answer', 'off_topic', 'unavailable')),
            created_at TEXT NOT NULL);""")
    db.execute("INSERT INTO chat_messages (attempt_id, reply, kind, created_at) VALUES (?, 'old', 'answer', 'x')",
               (a["attempt_id"],))
    db.commit()
    db.close()
    c2 = make_client()  # restart on the same database
    fake_ai.chat_reply, fake_ai.CHAT_LINES = (lambda *args, **kw: {"reply": "ok", "kind": "answer", "sources": []}), LINES
    r = c2.post(f"/api/attempts/{a['attempt_id']}/chat", json={"message": "What do ribosomes do?"}, headers=h)
    assert r.status_code == 200 and r.json()["remaining"] == 8  # the old answer still counts
