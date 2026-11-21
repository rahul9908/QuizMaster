"""Call ledger + per-provider budget guard (SQLite, shared DB, own tables).

remaining = min(local budget - spent - reserved,
                provider-reported remaining - spent since that report - reserved)
A call reserves its worst-case cost atomically (BEGIN IMMEDIATE) before it runs and is
settled to the provider-reported cost afterwards, so concurrent calls can't overshoot.
"""
import os
import sqlite3
import logging
import time
from datetime import datetime, timezone

from .models import BudgetExhausted

PROVIDERS = ("openrouter", "xai")
_DEFAULT_BUDGET = {"openrouter": "1.50", "xai": "1.50"}
_DB: str | None = None
log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_calls(
  id INTEGER PRIMARY KEY, provider TEXT NOT NULL, quiz_id TEXT, phase TEXT NOT NULL CHECK(phase IN ('make','edit','play')),
  model TEXT, tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0, cost_source TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ai_calls_quiz ON ai_calls(quiz_id);
CREATE TABLE IF NOT EXISTS ai_reservations(
  id INTEGER PRIMARY KEY, provider TEXT NOT NULL, quiz_id TEXT, phase TEXT NOT NULL, model TEXT,
  amount_usd REAL NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_provider_state(
  provider TEXT PRIMARY KEY, reported_remaining_usd REAL, spent_at_fetch REAL NOT NULL, fetched_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ai_quizzes(
  quiz_id TEXT PRIMARY KEY, ai_mode TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _conn() -> sqlite3.Connection:
    if not _DB:
        raise RuntimeError("app.ai.init(db_path) was not called")
    c = sqlite3.connect(_DB, timeout=30, isolation_level=None)
    c.execute("PRAGMA busy_timeout=30000")
    return c


def init(db_path: str) -> None:
    global _DB
    _DB = db_path
    c = _conn()
    try:
        c.execute("PRAGMA journal_mode=WAL")
        old = c.execute("SELECT sql FROM sqlite_master WHERE name='ai_calls'").fetchone()
        if old and "'edit'" not in old[0]:  # pre-v2 ledger: widen the phase CHECK, keep the rows
            c.executescript("ALTER TABLE ai_calls RENAME TO ai_calls_old;" + _SCHEMA.split("CREATE INDEX")[0]
                            + "INSERT INTO ai_calls SELECT * FROM ai_calls_old; DROP TABLE ai_calls_old;")
        c.executescript(_SCHEMA)
        # Reservations left by a crash: the call may have been billed, so book the worst case.
        # Assumes a single backend process owns the ledger; with several workers, reservations must be scoped per process.
        c.execute("BEGIN IMMEDIATE")
        c.execute("""INSERT INTO ai_calls(provider,quiz_id,phase,model,cost_usd,cost_source,status,created_at)
                     SELECT provider,quiz_id,phase,model,amount_usd,'reserved_estimate','interrupted',created_at
                     FROM ai_reservations""")
        c.execute("DELETE FROM ai_reservations")
        c.execute("UPDATE ai_quizzes SET status='interrupted' WHERE status='processing'")
        c.execute("COMMIT")
    finally:
        c.close()


def budget_usd(provider: str) -> float:
    return float(os.environ.get(f"{provider.upper()}_BUDGET_USD", _DEFAULT_BUDGET[provider]))


def safety_margin() -> float:
    return float(os.environ.get("AI_BUDGET_SAFETY_USD", "0.01"))


def daily_share() -> float:
    """Optional share of each provider's budget that may be spent per UTC day (AI_DAILY_BUDGET_SHARE).
    Off by default (1): the only limit is the budget the user set. 0 = no spending; junk or negative =
    0.25 with a warning (a cap was explicitly requested, so it is never silently dropped)."""
    raw = os.environ.get("AI_DAILY_BUDGET_SHARE", "").strip() or "1"
    try:
        share = float(raw)
    except ValueError:
        share = -1.0
    if not share >= 0:  # junk, negative, or NaN
        log.warning("AI_DAILY_BUDGET_SHARE=%r is not a number from 0 up; using 0.25", raw)
        return 0.25
    return min(share, 1.0)


def chat_share() -> float:
    """Share of the openrouter budget the post-quiz chat may spend per UTC day (CHAT_BUDGET_SHARE)."""
    raw = os.environ.get("CHAT_BUDGET_SHARE", "0.1")
    try:
        share = float(raw)
    except ValueError:
        share = -1.0
    if not share >= 0:
        log.warning("CHAT_BUDGET_SHARE=%r is not a number from 0 up; using 0.1", raw)
        return 0.1
    return min(share, 1.0)


def _state(c: sqlite3.Connection, provider: str) -> dict:
    spent = c.execute("SELECT COALESCE(SUM(cost_usd),0) FROM ai_calls WHERE provider=?", (provider,)).fetchone()[0]
    reserved = c.execute("SELECT COALESCE(SUM(amount_usd),0) FROM ai_reservations WHERE provider=?",
                         (provider,)).fetchone()[0]
    budget = budget_usd(provider)
    remaining = budget - spent - reserved
    reported = None
    row = c.execute("SELECT reported_remaining_usd, spent_at_fetch FROM ai_provider_state WHERE provider=?",
                    (provider,)).fetchone()
    if row and row[0] is not None:
        reported = row[0]
        remaining = min(remaining, reported - (spent - row[1]) - reserved)
    midnight = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    today = c.execute("SELECT COALESCE(SUM(cost_usd),0) FROM ai_calls WHERE provider=? AND created_at>=?",
                      (provider, midnight)).fetchone()[0]
    scope, daily, total_left = "total", None, remaining
    if daily_share() < 1:
        daily = budget * daily_share()
        if daily - today - reserved < remaining:
            remaining, scope = daily - today - reserved, "daily"
    # round away float dust (0.1 * 10 != 1.0) so the guard doesn't refuse an exactly-fitting call
    return {"spent": spent, "reserved": reserved, "budget": budget, "reported": reported,
            "remaining": round(remaining, 9), "total_remaining": round(total_left, 9), "scope": scope, "daily_limit": daily, "spent_today": today}


def scope(provider: str, amount: float = 0.0) -> str:
    """'daily' only when today's cap blocks the next call (`amount`) and the total budget would still allow it:
    then "try again tomorrow" is true. Otherwise 'total'."""
    c = _conn()
    try:
        st = _state(c, provider)
        fits_total = round(amount + safety_margin(), 9) <= st["total_remaining"]
        return "daily" if st["scope"] == "daily" and fits_total else "total"
    finally:
        c.close()


def reserve(provider: str, quiz_id: str | None, phase: str, model: str, amount: float,
            play_share: float | None = None, free: bool = False) -> int:
    """Atomically hold `amount` (worst case) or raise BudgetExhausted. `play_share` also caps today's
    'play' spend (ledger rows + open play reservations) at that share of the provider's budget.
    `free`: the caller has proven the call's worst case is exactly $0 (free model); it skips both guards."""
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        st = _state(c, provider)
        if free and amount == 0:
            play_share = None
        elif round(amount + safety_margin(), 9) > st["remaining"]:
            c.execute("ROLLBACK")
            raise BudgetExhausted(provider)
        if play_share is not None:
            midnight = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
            used = c.execute("SELECT COALESCE(SUM(cost_usd),0) FROM ai_calls WHERE provider=? AND phase='play' "
                             "AND created_at>=?", (provider, midnight)).fetchone()[0]
            used += c.execute("SELECT COALESCE(SUM(amount_usd),0) FROM ai_reservations WHERE provider=? "
                              "AND phase='play'", (provider,)).fetchone()[0]
            if round(amount + used, 9) > round(st["budget"] * play_share, 9):
                c.execute("ROLLBACK")
                raise BudgetExhausted(provider, "Today's chat budget is used up.")
        rid = c.execute("""INSERT INTO ai_reservations(provider,quiz_id,phase,model,amount_usd,created_at)
                           VALUES(?,?,?,?,?,?)""", (provider, quiz_id, phase, model, amount, _now())).lastrowid
        c.execute("COMMIT")
        return rid
    finally:
        c.close()


def settle(reservation_id: int, *, tokens_in: int, tokens_out: int, cost: float, cost_source: str,
           status: str) -> None:
    """Replace the reservation with the actual ledger row, in one transaction."""
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT provider,quiz_id,phase,model FROM ai_reservations WHERE id=?",
                        (reservation_id,)).fetchone()
        if row:
            c.execute("DELETE FROM ai_reservations WHERE id=?", (reservation_id,))
            c.execute("""INSERT INTO ai_calls(provider,quiz_id,phase,model,tokens_in,tokens_out,cost_usd,
                         cost_source,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                      (*row, tokens_in, tokens_out, cost, cost_source, status, _now()))
        c.execute("COMMIT")
    finally:
        c.close()


def can_afford(provider: str, amount: float) -> bool:
    c = _conn()
    try:
        return amount + safety_margin() <= _state(c, provider)["remaining"]
    finally:
        c.close()


def set_provider_remaining(provider: str, remaining: float | None) -> None:
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        spent = c.execute("SELECT COALESCE(SUM(cost_usd),0) FROM ai_calls WHERE provider=?", (provider,)).fetchone()[0]
        c.execute("""INSERT INTO ai_provider_state(provider,reported_remaining_usd,spent_at_fetch,fetched_at)
                     VALUES(?,?,?,?) ON CONFLICT(provider) DO UPDATE SET reported_remaining_usd=excluded.reported_remaining_usd,
                     spent_at_fetch=excluded.spent_at_fetch, fetched_at=excluded.fetched_at""",
                  (provider, remaining, spent, time.time()))
        c.execute("COMMIT")
    finally:
        c.close()


def provider_fetched_at(provider: str) -> float:
    c = _conn()
    try:
        row = c.execute("SELECT fetched_at FROM ai_provider_state WHERE provider=?", (provider,)).fetchone()
        return row[0] if row else 0.0
    finally:
        c.close()


def record_quiz(quiz_id: str, mode: str, status: str) -> None:
    c = _conn()
    try:
        c.execute("""INSERT INTO ai_quizzes(quiz_id,ai_mode,status,created_at) VALUES(?,?,?,?)
                     ON CONFLICT(quiz_id) DO UPDATE SET ai_mode=excluded.ai_mode, status=excluded.status""",
                  (quiz_id, mode, status, _now()))
    finally:
        c.close()


def _phase(c, quiz_id: str, phase: str) -> dict:
    by = {p: 0.0 for p in PROVIDERS}
    calls = 0
    for prov, n, total in c.execute("""SELECT provider, COUNT(*), COALESCE(SUM(cost_usd),0) FROM ai_calls
                                       WHERE quiz_id=? AND phase=? GROUP BY provider""", (quiz_id, phase)):
        by[prov] = round(total, 6)
        calls += n
    return {"total_usd": round(sum(by.values()), 6), "calls": calls, "by_provider": by}


def quiz_cost(quiz_id: str, default_mode: str) -> dict:
    c = _conn()
    try:
        row = c.execute("SELECT ai_mode FROM ai_quizzes WHERE quiz_id=?", (quiz_id,)).fetchone()
        make, edit, play = (_phase(c, quiz_id, p) for p in ("make", "edit", "play"))
    finally:
        c.close()
    return {"ai_mode": row[0] if row else default_mode, "make": make, "edit": edit, "play": play,
            "total_usd": round(make["total_usd"] + edit["total_usd"] + play["total_usd"], 6)}


def quiz_breakdown() -> dict:
    """quiz_id -> what its AI work used, from the ledger: cost per phase (make / edit / play), calls, failed
    calls, tokens in and out (OpenRouter), voice characters (xAI) and the models used."""
    c = _conn()
    try:
        rows = c.execute("""SELECT quiz_id, phase, provider, COUNT(*), SUM(status != 'ok'), COALESCE(SUM(tokens_in), 0),
                            COALESCE(SUM(tokens_out), 0), COALESCE(SUM(cost_usd), 0), GROUP_CONCAT(DISTINCT model)
                            FROM ai_calls WHERE quiz_id IS NOT NULL GROUP BY quiz_id, phase, provider""").fetchall()
    finally:
        c.close()
    out = {}
    for qid, phase, provider, calls, failed, tin, tout, cost, models in rows:
        q = out.setdefault(qid, {"make_usd": 0.0, "edit_usd": 0.0, "play_usd": 0.0, "total_usd": 0.0, "calls": 0,
                                 "failed_calls": 0, "tokens_in": 0, "tokens_out": 0, "voice_chars": 0, "models": set()})
        q[f"{phase}_usd"] += cost
        q["total_usd"] += cost
        q["calls"] += calls
        q["failed_calls"] += failed or 0
        if provider == "xai":
            q["voice_chars"] += tin
        else:
            q["tokens_in"] += tin
            q["tokens_out"] += tout
        q["models"].update(m for m in (models or "").split(",") if m)
    for q in out.values():
        for k in ("make_usd", "edit_usd", "play_usd", "total_usd"):
            q[k] = round(q[k], 6)
        q["models"] = sorted(q["models"])
    return out


def costs_summary(mode: str, worst_case: dict) -> dict:
    """worst_case: provider -> worst-case cost of the next unit of work (used for `blocked`).
    quizzes_made = quizzes generated successfully (any mode); avg_make_usd = mean make cost of
    the successful live ones (0 when none)."""
    c = _conn()
    try:
        providers = []
        for p in PROVIDERS:
            st = _state(c, p)
            providers.append({
                "provider": p,
                "spent_usd": round(st["spent"], 6),
                "budget_usd": st["budget"],
                "provider_reported_remaining_usd": None if st["reported"] is None else round(st["reported"], 6),
                "remaining_usd": round(max(st["remaining"], 0.0), 6),
                "daily_limit_usd": None if st["daily_limit"] is None else round(st["daily_limit"], 6),
                "spent_today_usd": round(st["spent_today"], 6),
                "blocked": worst_case.get(p, 0.0) + safety_margin() > st["remaining"],
            })
        made = c.execute("SELECT COUNT(*) FROM ai_quizzes WHERE status='ready'").fetchone()[0]
        avg = c.execute("""SELECT AVG(t) FROM (SELECT COALESCE((SELECT SUM(cost_usd) FROM ai_calls a
                           WHERE a.quiz_id=q.quiz_id AND a.phase='make'),0) AS t
                           FROM ai_quizzes q WHERE q.status='ready' AND q.ai_mode='live')""").fetchone()[0]
    finally:
        c.close()
    return {"ai_mode": mode, "providers": providers, "quizzes_made": made, "avg_make_usd": round(avg or 0.0, 6)}
