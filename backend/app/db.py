"""SQLite schema and connection helpers (stdlib sqlite3)."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    id          INTEGER PRIMARY KEY,
    username    TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quizzes (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    source_filename TEXT NOT NULL,
    source_type     TEXT NOT NULL CHECK (source_type IN ('pdf', 'txt')),
    stored_path     TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('processing', 'ready', 'failed')),
    failure_code    TEXT,
    failure_reason  TEXT,
    ai_mode         TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    uploader_ip     TEXT
);
CREATE TABLE IF NOT EXISTS questions (
    id              TEXT PRIMARY KEY,
    quiz_id         TEXT NOT NULL REFERENCES quizzes(id),
    number          INTEGER NOT NULL,
    text            TEXT NOT NULL,
    options         TEXT NOT NULL,          -- JSON list of 4 strings
    correct_index   INTEGER NOT NULL CHECK (correct_index BETWEEN 0 AND 3),
    source_quote    TEXT NOT NULL,
    source_location TEXT NOT NULL,          -- JSON object
    UNIQUE (quiz_id, number)
);
CREATE TABLE IF NOT EXISTS hints (
    question_id TEXT NOT NULL REFERENCES questions(id),
    level       INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
    text        TEXT NOT NULL,
    PRIMARY KEY (question_id, level)
);
CREATE TABLE IF NOT EXISTS persona_lines (
    quiz_id             TEXT NOT NULL REFERENCES quizzes(id),
    persona_id          TEXT NOT NULL,
    intro               TEXT NOT NULL,
    correct_reactions   TEXT NOT NULL,      -- JSON list
    incorrect_reactions TEXT NOT NULL,      -- JSON list
    verdicts            TEXT NOT NULL,      -- JSON {"high","mid","low"}
    PRIMARY KEY (quiz_id, persona_id)
);
CREATE TABLE IF NOT EXISTS attempts (
    id            TEXT PRIMARY KEY,
    player_id     INTEGER NOT NULL REFERENCES players(id),
    quiz_id       TEXT NOT NULL REFERENCES quizzes(id),
    quizmaster_id TEXT NOT NULL,
    token_hash    TEXT NOT NULL,
    client_ip     TEXT NOT NULL,
    hints_total   INTEGER NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    UNIQUE (player_id, quiz_id)
);
CREATE INDEX IF NOT EXISTS attempts_quiz_ip ON attempts (quiz_id, client_ip);
CREATE TABLE IF NOT EXISTS answers (
    attempt_id     TEXT NOT NULL REFERENCES attempts(id),
    question_id    TEXT NOT NULL REFERENCES questions(id),
    selected_index INTEGER NOT NULL CHECK (selected_index BETWEEN 0 AND 3),
    correct        INTEGER NOT NULL CHECK (correct IN (0, 1)),
    answered_at    TEXT NOT NULL,
    UNIQUE (attempt_id, question_id)
);
CREATE TABLE IF NOT EXISTS hint_uses (
    attempt_id  TEXT NOT NULL REFERENCES attempts(id),
    question_id TEXT NOT NULL REFERENCES questions(id),
    level       INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
    used_at     TEXT NOT NULL,
    UNIQUE (attempt_id, question_id, level)
);
-- The per-quiz hint cap lives in the DB, not just the app: the attempt row
-- stores its cap (HINTS_PER_QUIZ at start time) and this trigger aborts any
-- insert beyond it, whatever the code path.
CREATE TRIGGER IF NOT EXISTS hint_cap BEFORE INSERT ON hint_uses
WHEN (SELECT COUNT(*) FROM hint_uses WHERE attempt_id = NEW.attempt_id)
     >= (SELECT hints_total FROM attempts WHERE id = NEW.attempt_id)
BEGIN
    SELECT RAISE(ABORT, 'hint limit reached');
END;
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str) -> sqlite3.Connection:
    # Autocommit mode; writes go through tx() which takes the write lock up front.
    conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE: serializes writers so read-check-insert sequences are atomic."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init_db(path: str) -> None:
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(quizzes)")}
        if "uploader_ip" not in cols:  # migrate pre-uploader_ip databases
            conn.execute("ALTER TABLE quizzes ADD COLUMN uploader_ip TEXT")
        conn.execute(
            "UPDATE quizzes SET status = 'failed', failure_code = 'interrupted', "
            "failure_reason = 'interrupted, please re-upload' WHERE status = 'processing'"
        )
    finally:
        conn.close()
