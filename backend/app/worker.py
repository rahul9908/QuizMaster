"""Background quiz generation: bounded concurrency + bounded queue.

`ai` is the app.ai module, or None if it can't be imported.
Everything reads `worker.ai` at call time so tests can swap in a fake.
"""
import contextlib
import os
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from app import db, events

log = logging.getLogger("quizmaster.worker")

try:
    from app import ai  # noqa: F401
except Exception:  # missing or broken module: app still starts, health says stub
    log.exception("app.ai failed to import; generation disabled")
    ai = None

FAILURE_CODES = {
    "scanned", "encrypted", "corrupt", "empty", "too_short", "too_many_pages", "duplicate",
    "too_few_questions", "ai_unavailable", "budget_exhausted", "interrupted", "internal_error",
}


FREE_FAILURES = {"scanned", "encrypted", "corrupt", "empty", "too_short", "too_many_pages", "duplicate"}
# quiz id -> "reading" | "writing" while its job runs, for the upload progress bar.
# ponytail: in-memory (one backend process); move to a DB column if the backend ever runs several workers.
STAGE: dict[str, str] = {}
RETRYABLE ={"ai_unavailable", "too_few_questions", "interrupted", "internal_error", "budget_exhausted"}


class DuplicateDocument(Exception):
    """The extracted text matches another quiz's: stop before any AI call."""

    def __init__(self, original_id: str | None):
        super().__init__("duplicate document")
        self.original_id = original_id


def text_fingerprint(text: str) -> str:
    return hashlib.sha256(" ".join(re.findall(r"\w+", text.lower())).encode()).hexdigest()  # words only


def _spent(conn, quiz_id: str) -> float:
    """What the ledger says this quiz's AI calls have cost so far ($0 if the ledger isn't there yet)."""
    try:
        return conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_calls WHERE quiz_id=?", (quiz_id,)).fetchone()[0]
    except sqlite3.OperationalError:
        return 0.0


class Generator:
    def __init__(self, db_path: str, max_concurrent: int, queue_max: int, per_ip: int = 2, on_free_failure=None):
        self.db_path = db_path
        self.on_free_failure = on_free_failure  # on_free_failure(ip, free): a job failed; free = before any AI call
        self.capacity = max_concurrent + queue_max
        self.per_ip = per_ip
        self.pool = ThreadPoolExecutor(max_workers=max_concurrent, thread_name_prefix="gen")
        self.pending = 0  # running + queued
        self.by_ip = defaultdict(int)  # running + queued, per client IP
        self.lock = threading.Lock()

    def reserve(self, ip: str | None = None) -> str | None:
        """Take a queue slot. None = reserved; otherwise why not: 'full', or 'ip' when this IP
        already has `per_ip` jobs generating or waiting (one client can't fill the queue)."""
        with self.lock:
            if self.pending >= self.capacity:
                return "full"
            if ip and self.by_ip[ip] >= self.per_ip:
                return "ip"
            self.pending += 1
            if ip:
                self.by_ip[ip] += 1
            return None

    def try_reserve(self) -> bool:
        return self.reserve() is None

    def release(self, ip: str | None = None) -> None:
        with self.lock:
            self.pending -= 1
            if ip:
                self.by_ip[ip] -= 1
                if self.by_ip[ip] <= 0:
                    del self.by_ip[ip]

    def submit(self, quiz_id: str, path: str, source_type: str, regen: bool = False, ip: str | None = None):
        """Caller must hold a reservation from reserve(ip)."""
        return self.pool.submit(self._run, quiz_id, path, source_type, regen, ip)

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _run(self, quiz_id: str, path: str, source_type: str, regen: bool, ip: str | None = None) -> None:
        try:
            self._generate(quiz_id, path, source_type, regen, ip)
        finally:
            self.release(ip)

    def _generate(self, quiz_id: str, path: str, source_type: str, regen: bool = False, ip: str | None = None) -> None:
        conn = db.connect(self.db_path)
        original = None
        spent_before = _spent(conn, quiz_id)
        STAGE[quiz_id] = "reading"
        try:
            try:
                if ai is None:
                    raise RuntimeError("app.ai unavailable")
                row = conn.execute("SELECT source_filename FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
                if regen:  # ask for different passages than the current version uses
                    quotes = [r[0] for r in conn.execute(
                        "SELECT source_quote FROM questions WHERE quiz_id=? AND superseded=0", (quiz_id,))]
                    extra = {"phase": "edit", "avoid_quotes": quotes}
                else:  # new upload or retry: claim the text, so a renamed or re-saved copy costs nothing
                    def claim(doc):
                        fp = text_fingerprint(doc.text)
                        try:  # the unique index makes this atomic across concurrent workers
                            conn.execute("UPDATE quizzes SET text_sha256=? WHERE id=?", (fp, quiz_id))
                        except sqlite3.IntegrityError:
                            other = conn.execute("SELECT id, duplicate_of FROM quizzes WHERE text_sha256=?",
                                                 (fp,)).fetchone()
                            raise DuplicateDocument(other and (other["duplicate_of"] or other["id"]))
                        STAGE[quiz_id] = "writing"  # text read and checked: the AI call is next
                    extra = {"on_document": claim}
                quiz = ai.generate_quiz(quiz_id, path, source_type, filename=row[0] if row else None, **extra)
                _store(conn, quiz_id, quiz, regen)
                return
            except Exception as e:
                code, reason = _failure(e)
                original = getattr(e, "original_id", None)
                if code not in RETRYABLE and not regen:  # nothing can use the file again
                    with contextlib.suppress(OSError):
                        os.remove(path)
                if self.on_free_failure:
                    # free = failed before the AI, or every AI call failed without billing (provider down)
                    self.on_free_failure(ip, code in FREE_FAILURES or _spent(conn, quiz_id) <= spent_before)
                log.warning("quiz %s %s failed: %s (%s)", quiz_id, "regeneration" if regen else "generation",
                            code, type(e).__name__)
            with db.tx(conn):
                if regen:  # the old version stays live; just record why (not retryable: quiz is still ready)
                    conn.execute("UPDATE quizzes SET regenerating=0, last_regen_error=? WHERE id=?", (code, quiz_id))
                    db.notify(conn, quiz_id, "quiz_failed", data={"failure_code": code, "retryable": False})
                else:
                    conn.execute(
                        "UPDATE quizzes SET status='failed', failure_code=?, failure_reason=?, duplicate_of=? WHERE id=?",
                        (code, reason, original, quiz_id),
                    )
                    db.notify(conn, quiz_id, "quiz_failed", data={"failure_code": code, "retryable": code in RETRYABLE})
        finally:
            STAGE.pop(quiz_id, None)
            conn.close()
            events.bump("library", "boards")  # ready, failed or a new version: open pages update now


def _failure(e: Exception) -> tuple[str, str]:
    # Never pass raw exception text through: provider errors could leak details.
    if isinstance(e, DuplicateDocument):
        return "duplicate", "This document is already in the library."
    if ai is not None and isinstance(e, ai.BudgetExhausted):
        if getattr(ai, "budget_scope", lambda: "total")() == "daily":
            return "budget_exhausted", "Today's AI budget is used up. Retry tomorrow."
        return "budget_exhausted", "The AI budget is used up, so no new quizzes can be made."
    if ai is not None and isinstance(e, ai.QuizGenerationError):
        code = getattr(e, "failure_code", None)
        if code in FAILURE_CODES:
            return code, str(getattr(e, "reason", "") or "Quiz generation failed.")[:300]
    if ai is None:
        return "ai_unavailable", "Quiz generation failed. Please try again later."
    # Unexpected bug in generation: report it honestly, details stay in the server log.
    return "internal_error", "Something went wrong while making this quiz. Please re-upload."


def _store(conn, quiz_id: str, quiz, regen: bool = False) -> None:
    """Write the generated quiz and flip it to ready in one transaction.
    Regeneration supersedes the old rows in the same transaction (old attempts keep them)."""
    with db.tx(conn):
        if regen:
            conn.execute("UPDATE questions SET superseded=1 WHERE quiz_id=? AND superseded=0", (quiz_id,))
        for number, q in enumerate(quiz.questions, start=1):
            if len(q.options) != 4 or len(q.hints) != 3:
                raise ValueError("malformed question from generator")
            qid = "qn_" + secrets.token_hex(8)
            conn.execute(
                "INSERT INTO questions (id, quiz_id, number, text, options, correct_index, "
                "source_quote, source_location) VALUES (?,?,?,?,?,?,?,?)",
                (qid, quiz_id, number, q.text, json.dumps(q.options), int(q.correct_index),
                 q.source_quote, json.dumps(q.source_location)),
            )
            conn.executemany(
                "INSERT INTO hints (question_id, level, text) VALUES (?,?,?)",
                [(qid, level, h) for level, h in enumerate(q.hints, start=1)],
            )
        for persona_id, p in quiz.persona_lines.items():
            conn.execute(
                "INSERT OR REPLACE INTO persona_lines VALUES (?,?,?,?,?,?)",
                (quiz_id, persona_id, p.intro, json.dumps(p.correct_reactions),
                 json.dumps(p.incorrect_reactions), json.dumps(p.verdicts)),
            )
        title = (quiz.title or "").strip()[:120]
        conn.execute(
            "UPDATE quizzes SET status='ready', title=COALESCE(NULLIF(?, ''), title), "
            "version=version+?, regenerating=0, last_regen_error=NULL WHERE id=?",
            (title, int(regen), quiz_id),
        )
        db.notify(conn, quiz_id, "quiz_ready")
