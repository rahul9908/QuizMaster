"""Background quiz generation: bounded concurrency + bounded queue.

`ai` is the app.ai module (owned by ai-agent), or None if it can't be imported.
Everything reads `worker.ai` at call time so tests can swap in a fake.
"""
import json
import logging
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

from app import db

log = logging.getLogger("quizmaster.worker")

try:
    from app import ai  # noqa: F401
except Exception:  # missing or broken module: app still starts, health says stub
    log.exception("app.ai failed to import; generation disabled")
    ai = None

FAILURE_CODES = {
    "scanned", "encrypted", "corrupt", "empty", "too_many_pages",
    "too_few_questions", "ai_unavailable", "budget_exhausted", "interrupted", "internal_error",
}


RETRYABLE = {"ai_unavailable", "too_few_questions", "interrupted", "internal_error", "budget_exhausted"}


class Generator:
    def __init__(self, db_path: str, max_concurrent: int, queue_max: int):
        self.db_path = db_path
        self.capacity = max_concurrent + queue_max
        self.pool = ThreadPoolExecutor(max_workers=max_concurrent, thread_name_prefix="gen")
        self.pending = 0  # running + queued
        self.lock = threading.Lock()

    def try_reserve(self) -> bool:
        with self.lock:
            if self.pending >= self.capacity:
                return False
            self.pending += 1
            return True

    def release(self) -> None:
        with self.lock:
            self.pending -= 1

    def submit(self, quiz_id: str, path: str, source_type: str, regen: bool = False):
        """Caller must hold a reservation from try_reserve()."""
        return self.pool.submit(self._run, quiz_id, path, source_type, regen)

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _run(self, quiz_id: str, path: str, source_type: str, regen: bool) -> None:
        try:
            self._generate(quiz_id, path, source_type, regen)
        finally:
            self.release()

    def _generate(self, quiz_id: str, path: str, source_type: str, regen: bool = False) -> None:
        conn = db.connect(self.db_path)
        try:
            try:
                if ai is None:
                    raise RuntimeError("app.ai unavailable")
                row = conn.execute("SELECT source_filename FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
                extra = {}
                if regen:  # ask for different passages than the current version uses
                    quotes = [r[0] for r in conn.execute(
                        "SELECT source_quote FROM questions WHERE quiz_id=? AND superseded=0", (quiz_id,))]
                    extra = {"phase": "edit", "avoid_quotes": quotes}
                quiz = ai.generate_quiz(quiz_id, path, source_type, filename=row[0] if row else None, **extra)
                _store(conn, quiz_id, quiz, regen)
                return
            except Exception as e:
                code, reason = _failure(e)
                log.warning("quiz %s %s failed: %s (%s)", quiz_id, "regeneration" if regen else "generation",
                            code, type(e).__name__)
            with db.tx(conn):
                if regen:  # the old version stays live; just record why (not retryable: quiz is still ready)
                    conn.execute("UPDATE quizzes SET regenerating=0, last_regen_error=? WHERE id=?", (code, quiz_id))
                    db.notify(conn, quiz_id, "quiz_failed", data={"failure_code": code, "retryable": False})
                else:
                    conn.execute(
                        "UPDATE quizzes SET status='failed', failure_code=?, failure_reason=? WHERE id=?",
                        (code, reason, quiz_id),
                    )
                    db.notify(conn, quiz_id, "quiz_failed", data={"failure_code": code, "retryable": code in RETRYABLE})
        finally:
            conn.close()


def _failure(e: Exception) -> tuple[str, str]:
    # Never pass raw exception text through: provider errors could leak details.
    if ai is not None and isinstance(e, ai.BudgetExhausted):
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
