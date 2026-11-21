"""SQLite schema and connection helpers (stdlib sqlite3)."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

QUESTIONS_DDL = """CREATE TABLE {t} (
    id              TEXT PRIMARY KEY,
    quiz_id         TEXT NOT NULL REFERENCES quizzes(id),
    number          INTEGER NOT NULL,
    text            TEXT NOT NULL,
    options         TEXT NOT NULL,          -- JSON list of 4 strings
    correct_index   INTEGER NOT NULL CHECK (correct_index BETWEEN 0 AND 3),
    source_quote    TEXT NOT NULL,
    source_location TEXT NOT NULL,          -- JSON object
    superseded      INTEGER NOT NULL DEFAULT 0 CHECK (superseded IN (0, 1))  -- rows are immutable
)"""
ATTEMPTS_DDL = """CREATE TABLE {t} (
    id            TEXT PRIMARY KEY,
    player_id     INTEGER NOT NULL REFERENCES players(id),
    quiz_id       TEXT NOT NULL REFERENCES quizzes(id),
    quizmaster_id TEXT NOT NULL,
    token_hash    TEXT NOT NULL,
    client_ip     TEXT NOT NULL,
    hints_total   INTEGER NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    quiz_version  INTEGER NOT NULL DEFAULT 1,
    is_uploader   INTEGER NOT NULL DEFAULT 0,
    UNIQUE (player_id, quiz_id, attempt_number)
)"""

CHAT_DDL = """CREATE TABLE IF NOT EXISTS chat_messages (  -- the quizmaster's replies after a quiz (the player's text isn't kept)
    id         INTEGER PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES attempts(id),
    reply      TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('answer', 'off_topic', 'unavailable', 'pending')),
    created_at TEXT NOT NULL,
    counted    INTEGER NOT NULL DEFAULT 1  -- 1 = a paid call (or one in flight): uses the per-attempt cap
);"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    id          INTEGER PRIMARY KEY,
    username    TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL,
    key_hash    TEXT                    -- the browser that claimed the name holds the key; NULL = not claimed yet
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
    uploader_ip     TEXT,
    edit_key_hash   TEXT,                   -- NULL for v1 quizzes: no owner
    version         INTEGER NOT NULL DEFAULT 1,
    regenerating    INTEGER NOT NULL DEFAULT 0,
    last_regen_error TEXT,
    hints_per_attempt INTEGER NOT NULL DEFAULT 3 CHECK (hints_per_attempt BETWEEN 0 AND 5),
    owner_username  TEXT,                   -- NULL: anonymous or pre-feature quiz
    file_sha256     TEXT,                   -- uploaded bytes: an identical file is refused at upload
    text_sha256     TEXT,                   -- extracted text: a re-saved copy stops before any AI call
    duplicate_of    TEXT                    -- set when this upload failed as a copy of that quiz
);
CREATE UNIQUE INDEX IF NOT EXISTS quizzes_file_sha ON quizzes (file_sha256) WHERE file_sha256 IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS quizzes_text_sha ON quizzes (text_sha256) WHERE text_sha256 IS NOT NULL;
{QUESTIONS_DDL}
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
{ATTEMPTS_DDL}
CREATE TABLE IF NOT EXISTS attempt_questions (  -- the attempt's own question snapshot
    attempt_id  TEXT NOT NULL REFERENCES attempts(id),
    question_id TEXT NOT NULL REFERENCES questions(id),
    PRIMARY KEY (attempt_id, question_id)
);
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
CREATE UNIQUE INDEX IF NOT EXISTS questions_current ON questions (quiz_id, number) WHERE superseded = 0;
CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id    TEXT NOT NULL REFERENCES quizzes(id),
    type       TEXT NOT NULL,
    username   TEXT,
    data       TEXT NOT NULL DEFAULT '{}',  -- JSON object
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notifications_quiz ON notifications (quiz_id, id);
{CHAT_DDL}
CREATE INDEX IF NOT EXISTS chat_attempt ON chat_messages (attempt_id);
CREATE UNIQUE INDEX IF NOT EXISTS players_username_nocase ON players(username COLLATE NOCASE);
"""
SCHEMA = SCHEMA.replace("{QUESTIONS_DDL}", QUESTIONS_DDL.format(t="IF NOT EXISTS questions") + ";").replace("{ATTEMPTS_DDL}", ATTEMPTS_DDL.format(t="IF NOT EXISTS attempts") + ";").replace("{CHAT_DDL}", CHAT_DDL)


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


def notify(conn, quiz_id: str, type_: str, username=None, data=None) -> None:
    """Insert a notification row; call inside the caller's transaction."""
    conn.execute("INSERT INTO notifications (quiz_id, type, username, data, created_at) VALUES (?,?,?,?,?)",
                 (quiz_id, type_, username, json.dumps(data or {}), now()))


def _cols(conn, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn, default_hints: int) -> None:
    """Bring a v1 database up to the current shape. No-op on fresh or current DBs."""
    if _cols(conn, "players"):  # names compare without case; capitals are kept for display
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS players_username_nocase ON players(username COLLATE NOCASE)")
    if not _cols(conn, "quizzes"):
        return
    conn.execute("PRAGMA foreign_keys = OFF")  # must be set outside a transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP TRIGGER IF EXISTS hint_cap")  # recreated by SCHEMA; blocks table renames
        for col, ddl in (("owner_username", "TEXT"), ("uploader_ip", "TEXT"),("edit_key_hash", "TEXT"),
                         ("file_sha256", "TEXT"), ("text_sha256", "TEXT"), ("duplicate_of", "TEXT"),
                         ("version", "INTEGER NOT NULL DEFAULT 1"),
                         ("regenerating", "INTEGER NOT NULL DEFAULT 0"), ("last_regen_error", "TEXT"),
                         ("hints_per_attempt", f"INTEGER NOT NULL DEFAULT {int(default_hints)}")):
            if col not in _cols(conn, "quizzes"):
                conn.execute(f"ALTER TABLE quizzes ADD COLUMN {col} {ddl}")
        # SQLite can't drop a UNIQUE constraint, so v1 tables are rebuilt (12-step procedure).
        if _cols(conn, "questions") and "superseded" not in _cols(conn, "questions"):
            conn.execute(QUESTIONS_DDL.format(t="questions_new"))
            conn.execute("INSERT INTO questions_new (id, quiz_id, number, text, options, correct_index, "
                         "source_quote, source_location) SELECT id, quiz_id, number, text, options, "
                         "correct_index, source_quote, source_location FROM questions")
            conn.execute("DROP TABLE questions")
            conn.execute("ALTER TABLE questions_new RENAME TO questions")
        if _cols(conn, "attempts") and "attempt_number" not in _cols(conn, "attempts"):
            conn.execute(ATTEMPTS_DDL.format(t="attempts_new"))
            conn.execute(  # existing attempts become #1; uploader flag derived from the stored IPs
                "INSERT INTO attempts_new (id, player_id, quiz_id, quizmaster_id, token_hash, client_ip, "
                "hints_total, started_at, finished_at, attempt_number, quiz_version, is_uploader) "
                "SELECT a.id, a.player_id, a.quiz_id, a.quizmaster_id, a.token_hash, a.client_ip, "
                "a.hints_total, a.started_at, a.finished_at, 1, 1, "
                "CASE WHEN q.uploader_ip IS NOT NULL AND q.uploader_ip = a.client_ip THEN 1 ELSE 0 END "
                "FROM attempts a JOIN quizzes q ON q.id = a.quiz_id")
            conn.execute("DROP TABLE attempts")
            conn.execute("ALTER TABLE attempts_new RENAME TO attempts")
        if _cols(conn, "players") and "key_hash" not in _cols(conn, "players"):
            conn.execute("ALTER TABLE players ADD COLUMN key_hash TEXT")
        # First chat version: no `counted` column and no 'pending' kind. Rebuild it (SQLite can't change a CHECK).
        if _cols(conn, "chat_messages") and "counted" not in _cols(conn, "chat_messages"):
            conn.execute("ALTER TABLE chat_messages RENAME TO chat_messages_old")
            conn.execute("DROP INDEX IF EXISTS chat_attempt")
            conn.execute(CHAT_DDL)
            conn.execute("INSERT INTO chat_messages (id, attempt_id, reply, kind, created_at, counted) "
                         "SELECT id, attempt_id, reply, kind, created_at, kind = 'answer' FROM chat_messages_old")
            conn.execute("DROP TABLE chat_messages_old")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def init_db(path: str, default_hints: int = 3) -> None:
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        _migrate(conn, default_hints)
        conn.executescript(SCHEMA)
        conn.execute(  # v1 attempts played the then-current questions (nothing was superseded yet)
            "INSERT INTO attempt_questions (attempt_id, question_id) SELECT a.id, q.id FROM attempts a "
            "JOIN questions q ON q.quiz_id = a.quiz_id AND q.superseded = 0 "
            "WHERE a.id NOT IN (SELECT attempt_id FROM attempt_questions)")
        conn.execute(
            "INSERT INTO notifications (quiz_id, type, data, created_at) SELECT id, 'quiz_failed', "
            "'{\"failure_code\": \"interrupted\", \"retryable\": true}', ? FROM quizzes WHERE status = 'processing'",
            (now(),))
        conn.execute(
            "UPDATE quizzes SET status = 'failed', failure_code = 'interrupted', "
            "failure_reason = 'interrupted, please re-upload' WHERE status = 'processing'"
        )
        conn.execute(  # a regeneration cut off by a restart: old version stays live
            "UPDATE quizzes SET regenerating = 0, last_regen_error = 'interrupted' WHERE regenerating = 1")
        # Quizzes from before duplicate detection: fingerprint their stored files once.
        for qid, stored in conn.execute("SELECT id, stored_path FROM quizzes "
                                        "WHERE file_sha256 IS NULL AND duplicate_of IS NULL").fetchall():
            try:
                with open(stored, "rb") as f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
                conn.execute("UPDATE quizzes SET file_sha256 = ? WHERE id = ?", (digest, qid))
            except (OSError, sqlite3.IntegrityError):
                pass  # file gone, or an older copy of the same file already holds this fingerprint
    finally:
        conn.close()
