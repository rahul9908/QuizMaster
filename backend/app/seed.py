"""Base quizzes: export the READY quizzes of a database to JSON, and import that file into an empty one.

    python -m app.seed export <out.json | ->   [--db /data/quizmaster.db]

The file holds only public quiz content (questions, hints, quizmaster lines, the document's chat passages).
No edit keys, player keys, attempts, answers, IPs, cost ledger or uploaded files. Seeded quizzes have no owner key,
so nobody can edit or delete them; owner_username is a display label (no player row, so no name can be claimed).
"""
import argparse
import json
import logging
import os
import sqlite3
import sys

from . import db

log = logging.getLogger(__name__)
FORMAT = 1
QUIZ_COLS = ("id", "title", "source_filename", "source_type", "ai_mode", "created_at", "version",
             "hints_per_attempt", "owner_username", "file_sha256", "text_sha256")


def _passages(c, q) -> list:
    """[first, last, text] chunks the chat searches: the stored index, or built from the stored file."""
    try:
        if c.execute("SELECT 1 FROM chat_indexed WHERE quiz_id=?", (q["id"],)).fetchone():
            return [list(r) for r in c.execute("SELECT first, last, text FROM chat_passages WHERE quiz_id=? "
                                               "ORDER BY rowid", (q["id"],))]
    except sqlite3.OperationalError:
        pass  # chat tables never created
    from .ai import chat, ingest
    doc = ingest.load(q["stored_path"], q["source_type"])
    return [list(p) for p in chat._passages(doc._nums, doc.parts)]


def export(db_path: str) -> dict:
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        quizzes = []
        for q in c.execute("SELECT * FROM quizzes WHERE status='ready' ORDER BY created_at, id").fetchall():
            qs = []
            for r in c.execute("SELECT * FROM questions WHERE quiz_id=? AND superseded=0 ORDER BY number", (q["id"],)):
                hints = [h[0] for h in c.execute("SELECT text FROM hints WHERE question_id=? ORDER BY level", (r["id"],))]
                qs.append({"id": r["id"], "number": r["number"], "text": r["text"], "options": json.loads(r["options"]),
                           "correct_index": r["correct_index"], "source_quote": r["source_quote"],
                           "source_location": json.loads(r["source_location"]), "hints": hints})
            lines = [{"persona_id": p["persona_id"], "intro": p["intro"],
                      "correct_reactions": json.loads(p["correct_reactions"]),
                      "incorrect_reactions": json.loads(p["incorrect_reactions"]),
                      "verdicts": json.loads(p["verdicts"])}
                     for p in c.execute("SELECT * FROM persona_lines WHERE quiz_id=?", (q["id"],))]
            quizzes.append({**{k: q[k] for k in QUIZ_COLS}, "questions": qs, "persona_lines": lines,
                            "passages": _passages(c, q)})
        return {"format": FORMAT, "quizzes": quizzes}
    finally:
        c.close()


def seed_if_empty(db_path: str, seed_file: str) -> int:
    """Import seed_file when the quizzes table is empty. One transaction; the emptiness check runs inside it,
    so it can't run twice or onto a DB that already has quizzes. Returns the number of quizzes added."""
    if not seed_file or not os.path.isfile(seed_file):
        return 0
    with open(seed_file, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("format") != FORMAT:
        raise ValueError(f"unsupported seed format {data.get('format')!r}")
    from .ai import chat
    conn = db.connect(db_path)
    try:
        conn.executescript(chat._SCHEMA)  # the chat index tables (no-op when they exist)
        with db.tx(conn):
            if conn.execute("SELECT 1 FROM quizzes LIMIT 1").fetchone():
                return 0
            for q in data["quizzes"]:
                conn.execute(  # stored_path "": no file; chat uses the passages below; owner key NULL: nobody can edit
                    "INSERT INTO quizzes (id, title, source_filename, source_type, stored_path, status, ai_mode, "
                    "created_at, version, hints_per_attempt, owner_username, file_sha256, text_sha256) "
                    "VALUES (?,?,?,?,'','ready',?,?,?,?,?,?,?)",
                    (q["id"], q["title"], q["source_filename"], q["source_type"], q["ai_mode"], q["created_at"],
                     q["version"], q["hints_per_attempt"], q["owner_username"], q["file_sha256"], q["text_sha256"]))
                for r in q["questions"]:
                    conn.execute("INSERT INTO questions (id, quiz_id, number, text, options, correct_index, "
                                 "source_quote, source_location) VALUES (?,?,?,?,?,?,?,?)",
                                 (r["id"], q["id"], r["number"], r["text"], json.dumps(r["options"]),
                                  r["correct_index"], r["source_quote"], json.dumps(r["source_location"])))
                    conn.executemany("INSERT INTO hints (question_id, level, text) VALUES (?,?,?)",
                                     [(r["id"], i, t) for i, t in enumerate(r["hints"], 1)])
                for p in q["persona_lines"]:
                    conn.execute("INSERT INTO persona_lines VALUES (?,?,?,?,?,?)",
                                 (q["id"], p["persona_id"], p["intro"], json.dumps(p["correct_reactions"]),
                                  json.dumps(p["incorrect_reactions"]), json.dumps(p["verdicts"])))
                conn.executemany("INSERT INTO chat_passages(text, quiz_id, first, last) VALUES (?,?,?,?)",
                                 [(t, q["id"], a, b) for a, b, t in q["passages"]])
                conn.execute("INSERT INTO chat_indexed(quiz_id) VALUES (?)", (q["id"],))
            return len(data["quizzes"])
    finally:
        conn.close()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.seed")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export", help="write every ready quiz to a JSON file ('-' = stdout)")
    ex.add_argument("out")
    ex.add_argument("--db", default=os.environ.get("DB_PATH", "/data/quizmaster.db"))
    a = ap.parse_args(argv)
    text = json.dumps(export(a.db), ensure_ascii=False, indent=1) + "\n"
    if a.out == "-":
        sys.stdout.buffer.write(text.encode("utf-8"))
    else:
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)


if __name__ == "__main__":
    main()
