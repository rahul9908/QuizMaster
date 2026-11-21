"""Real-time updates: writes mark what changed; /api/events tells open pages at once."""
from app import events
from conftest import ready_quiz, start, upload_txt


def test_writes_mark_the_views_they_change(client):
    v0 = events.snapshot()
    qid = ready_quiz(client)                                    # upload + generation -> library
    v1 = events.snapshot()
    assert v1["library"] > v0["library"]
    a = start(client, qid, "live_one").json()                   # starting an attempt changes no view
    assert events.snapshot() == events.snapshot() and events.snapshot()["boards"] == v1["boards"]
    tok = {"X-Attempt-Token": a["attempt_token"]}
    client.post(f"/api/attempts/{a['attempt_id']}/answers", json={"question_id": a["questions"][0]["id"], "selected_index": 0}, headers=tok)
    v2 = events.snapshot()
    assert v2["boards"] == v1["boards"] + 1 and v2["library"] == v1["library"]
    client.post(f"/api/attempts/{a['attempt_id']}/answers", json={"question_id": "nope", "selected_index": 0}, headers=tok)
    assert events.snapshot()["boards"] == v2["boards"]          # a refused write changes nothing


def test_channels_for_each_write():
    assert events.channels_for("GET", "/api/quizzes") == ()
    assert events.channels_for("POST", "/api/quizzes") == ("library",)
    assert events.channels_for("PATCH", "/api/quizzes/q1/settings") == ("library",)
    assert events.channels_for("POST", "/api/quizzes/q1/attempts") == ()
    assert events.channels_for("POST", "/api/quizzes/q1/retry-requests") == ()
    assert events.channels_for("POST", "/api/attempts/a1/finish") == ("boards",)
    assert events.channels_for("POST", "/api/attempts/a1/hint") == ()


# The stream itself is checked over real HTTP (curl / the browser suite): the test client can't close it.


def test_streams_per_ip_are_capped():
    c = events.Connections(per_ip=2)
    assert c.acquire("1.2.3.4") and c.acquire("1.2.3.4") and not c.acquire("1.2.3.4")
    assert c.acquire("5.6.7.8")  # other clients are unaffected
    c.release("1.2.3.4")
    assert c.acquire("1.2.3.4")
