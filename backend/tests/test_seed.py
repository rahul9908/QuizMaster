"""Base quizzes: export -> import round trip, empty-DB-only seeding, playable and ownerless."""
import json
import sqlite3

from app import seed
from conftest import owner, ready_quiz, start, tok

SECRET_KEYS = {"edit_key_hash", "key_hash", "token_hash", "client_ip", "uploader_ip", "stored_path", "edit_key"}


def _walk(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield k
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)


def _exported(make_client, tmp_path):
    src = make_client()
    qid = ready_quiz(src)
    s = start(src, qid, "someone").json()  # an attempt and an answer must not leak into the file
    src.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
             json={"question_id": s["questions"][0]["id"], "selected_index": 0})
    data = seed.export(str(tmp_path / "test.db"))
    f = tmp_path / "seed.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    return qid, data, str(f)


def _seeded(make_client, tmp_path, f, name="seeded"):
    return make_client(DB_PATH=tmp_path / f"{name}.db", UPLOAD_DIR=tmp_path / name, SEED_FILE=f)


def test_export_has_no_secrets_or_per_browser_data(make_client, tmp_path):
    qid, data, f = _exported(make_client, tmp_path)
    assert [q["id"] for q in data["quizzes"]] == [qid]
    q = data["quizzes"][0]
    assert not SECRET_KEYS & set(_walk(data)) and "attempts" not in q and "answers" not in q
    assert len(q["questions"]) == 5 and q["questions"][0]["hints"] and q["persona_lines"] and q["passages"]
    assert "someone" not in open(f, encoding="utf-8").read()


def test_round_trip_is_playable_and_ownerless(make_client, tmp_path):
    qid, data, f = _exported(make_client, tmp_path)
    c = _seeded(make_client, tmp_path, f)
    listed = c.get("/api/quizzes").json()
    assert [x["id"] for x in listed["quizzes"]] == [qid] and listed["quizzes"][0]["status"] == "ready"
    # Same display label as the source (the uploader's name), but no player row: the name stays unclaimed.
    con = sqlite3.connect(tmp_path / "seeded.db")
    assert con.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM chat_passages WHERE quiz_id=?", (qid,)).fetchone()[0] > 0
    assert con.execute("SELECT edit_key_hash FROM quizzes").fetchone()[0] is None
    # Play it, including as the label's name: ranked like anyone (nobody owns a seeded quiz).
    for name in ("uploader", "newbie"):
        s = start(c, qid, name).json()
        assert "SECRET_QUOTE" not in json.dumps(s)
        r = c.post(f"/api/attempts/{s['attempt_id']}/answers", headers=tok(s),
                   json={"question_id": s["questions"][0]["id"], "selected_index": 0}).json()
        assert r["correct"] is True and r["source_quote"] == "SECRET_QUOTE_0"
        c.post(f"/api/attempts/{s['attempt_id']}/finish", headers=tok(s))
    board = c.get(f"/api/quizzes/{qid}/leaderboard").json()["entries"]
    assert {e["username"] for e in board} == {"uploader", "newbie"}
    # No edit key opens it: every owner endpoint answers like an unknown quiz.
    for key in ("", "x", data["quizzes"][0]["file_sha256"] or "y"):
        h = {"X-Edit-Key": key}
        assert c.get(f"/api/quizzes/{qid}/edit", headers=h).status_code == 404
        assert c.delete(f"/api/quizzes/{qid}", headers=h).status_code == 404
        assert c.post(f"/api/quizzes/{qid}/regenerate", headers=h).status_code == 404


def test_seeding_skipped_when_db_not_empty_and_never_twice(make_client, tmp_path):
    qid, data, f = _exported(make_client, tmp_path)
    db = str(tmp_path / "seeded.db")
    from app import db as dbm
    dbm.init_db(db)
    assert seed.seed_if_empty(db, f) == 1
    assert seed.seed_if_empty(db, f) == 0  # second start: nothing happens
    other = str(tmp_path / "busy.db")  # a DB that already has a quiz keeps only its own
    c = make_client(DB_PATH=other, UPLOAD_DIR=tmp_path / "u2", SEED_FILE="")
    mine = ready_quiz(c)
    dbm.init_db(other)
    assert seed.seed_if_empty(other, f) == 0
    ids = [r[0] for r in sqlite3.connect(other).execute("SELECT id FROM quizzes")]
    assert ids == [mine]


def test_missing_or_empty_seed_setting_is_fine(make_client, tmp_path):
    assert _seeded(make_client, tmp_path, str(tmp_path / "nope.json")).get("/api/quizzes").json()["quizzes"] == []
    assert _seeded(make_client, tmp_path, "", "b").get("/api/health").status_code == 200
