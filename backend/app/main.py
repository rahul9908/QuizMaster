"""The Quizmaster API. Contract: docs/api.md. Run: uvicorn --factory app.main:create_app"""
import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import socket
import sqlite3
import threading
import time
import unicodedata
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager, suppress
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StrictInt
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import db, events, seed, worker
from app.config import Settings, load_settings

log = logging.getLogger("quizmaster")

MULTIPART_SLACK = 64 * 1024  # multipart framing allowance on top of UPLOAD_MAX_MB


# ---------------------------------------------------------------- errors

class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Optional[dict] = None,
                 retry_after: Optional[int] = None):
        self.status, self.code, self.message = status, code, message
        self.details = dict(details or {})
        self.headers = {}
        if retry_after is not None:
            self.details["retry_after_seconds"] = retry_after
            self.headers["Retry-After"] = str(retry_after)


def _err(status: int, code: str, message: str, details: Optional[dict] = None, headers=None):
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return JSONResponse(body, status_code=status, headers=headers)


def too_large(max_mb: float) -> ApiError:
    return ApiError(413, "FILE_TOO_LARGE", f"File is larger than {max_mb:g} MB.")


# ---------------------------------------------------------------- rate limits / client ip

class RateLimiter:
    """In-memory sliding window per key.
    Held in process memory and reset on restart: move it to a shared store (Redis or the database)
    before running more than one worker."""

    def __init__(self):
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int, name: str) -> None:
        self.hit_many((key, limit, window, name))

    def refund(self, key: str) -> None:
        """Give back the newest token of a key (a job that failed before spending anything)."""
        with self.lock:
            if self.hits[key]:
                self.hits[key].pop()

    def hit_many(self, *limits: tuple[str, int, int, str], count: bool = True) -> None:
        """All or nothing: if any limit is full, none of them counts this request.
        count=False only checks (a request that may still be refused)."""
        now = time.monotonic()
        with self.lock:
            for key, limit, window, name in limits:
                q = self.hits[key]
                while q and q[0] <= now - window:
                    q.popleft()
                if len(q) >= limit:
                    wait = max(1, math.ceil(q[0] + window - now))
                    raise ApiError(429, "RATE_LIMITED", "Too many requests. Try again later.",
                                   {"limit": name}, retry_after=wait)
            for key, *_ in limits if count else ():
                self.hits[key].append(now)


@lru_cache(maxsize=8)
def _trusted_ips(entries: tuple[str, ...], _bucket: int) -> frozenset[str]:
    """Proxy entries may be hostnames (e.g. compose service 'frontend'); re-resolved every 30 s."""
    ips = set(entries)
    for host in entries:
        try:
            ips.update(info[4][0] for info in socket.getaddrinfo(host, None))
        except OSError:
            pass
    return frozenset(ips)


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    proxies = request.app.state.settings.trusted_proxies
    if proxies and peer in _trusted_ips(proxies, int(time.time() // 30)):
        xff = request.headers.get("x-forwarded-for", "")
        # The trusted proxy appends the real peer last; earlier entries are client-controlled.
        last = xff.split(",")[-1].strip()
        if last:
            return last
    return peer


# ---------------------------------------------------------------- helpers

USERNAME_RE = re.compile(r"[A-Za-z0-9_-]+")


def normalize_username(raw: str) -> str:
    # Capitals are kept as typed for display ("Rahul"), but names compare without case (COLLATE NOCASE), so
    # "rahul" and "RAHUL" are the same player and nobody can pose as someone else with different capitals.
    name = unicodedata.normalize("NFKC", raw).strip()
    issue = ("too_short" if len(name) < 3 else "too_long" if len(name) > 20
             else None if USERNAME_RE.fullmatch(name) else "bad_characters")
    if issue:
        raise ApiError(422, "INVALID_USERNAME",
                       "Usernames are 3-20 characters: letters, digits, _ or -.", {"issue": issue})
    return name


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def require_ai():
    if worker.ai is None:
        raise ApiError(503, "AI_UNAVAILABLE", "The quiz generator is unavailable right now.")
    return worker.ai


def budget_exhausted(ai) -> ApiError:
    daily = getattr(ai, "budget_scope", lambda: "total")() == "daily"
    return ApiError(503, "BUDGET_EXHAUSTED",
                    "Today's AI budget is used up. Try again tomorrow." if daily
                    else "The AI budget is used up; no new work can be started.",
                    {"provider": "openrouter", "scope": "daily" if daily else "total"})


def require_generation(ai) -> None:
    if ai.ai_mode() == "live" and not ai.generation_available():
        raise budget_exhausted(ai)


# Spend limits. Uploads, retries and whole-quiz regenerations all make a full quiz, so they share
# one per-IP budget; every AI job also counts toward one limit across all IPs.
def upload_limits(s: Settings, ip: str) -> list:
    return [(f"upload:{ip}", *s.upload_rate, "uploads"), (f"upload_day:{ip}", *s.upload_daily_rate, "uploads_daily")]


def _refund_failed(st, ip: Optional[str], free: bool) -> None:
    """A quiz that failed before any AI call (too short, scanned, duplicate...) gives back the player's upload
    quota and the app-wide AI job token, up to 30 such refunds per IP a day. A failure after the AI was called
    cost money, so it keeps counting everywhere: a document built to fail can't loop paid calls.
    ponytail: refunds the newest token of each key, not this job's exact one; same count either way."""
    if not free:
        return
    st.limiter.refund("ai_jobs")
    if ip:
        try:
            st.limiter.hit(f"failed_refund:{ip}", 30, 86400, "failed_refunds")
        except ApiError:
            return
        for key, *_ in upload_limits(st.settings, ip):
            st.limiter.refund(key)


def regen_limits(s: Settings, quiz_id: str, ip: str) -> list:
    return [(f"regen:{quiz_id}", *s.regen_rate, "regenerations"), (f"regen_ip:{ip}", *s.regen_ip_rate, "regenerations_ip"),
            (f"regen_day:{ip}", *s.regen_ip_daily_rate, "regenerations_daily")]


def ai_job_limit(s: Settings) -> tuple:
    return ("ai_jobs", *s.ai_jobs_rate, "ai_jobs")


def reserve_slot(gen, ip: str) -> None:
    why = gen.reserve(ip)
    if why == "ip":
        raise ApiError(429, "TOO_MANY_IN_PROGRESS", "You already have quizzes being made. Wait for one to finish.",
                       retry_after=30)
    if why:
        raise ApiError(429, "GENERATION_QUEUE_FULL", "Too many quizzes are being made. Try again shortly.",
                       retry_after=30)


def duplicate_document(conn, row) -> ApiError:
    """409 naming the quiz that already has this document (its original, if it is itself a copy)."""
    if row["duplicate_of"]:
        row = conn.execute("SELECT id, title, status, duplicate_of FROM quizzes WHERE id=?",
                           (row["duplicate_of"],)).fetchone() or row
    return ApiError(409, "DUPLICATE_DOCUMENT", "This document is already in the library.",
                    {"quiz_id": row["id"], "title": row["title"], "status": row["status"]})


def get_db(request: Request):
    conn = db.connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def persona_meta(persona_id: str) -> dict:
    return next(p for p in require_ai().PERSONAS if p["id"] == persona_id)


def persona_lines(conn, quiz_id: str, persona_id: str) -> dict:
    row = conn.execute("SELECT * FROM persona_lines WHERE quiz_id=? AND persona_id=?",
                       (quiz_id, persona_id)).fetchone()
    if not row:
        return {"intro": "", "correct_reactions": [], "incorrect_reactions": [], "verdicts": {}}
    return {"intro": row["intro"], "correct_reactions": json.loads(row["correct_reactions"]),
            "incorrect_reactions": json.loads(row["incorrect_reactions"]),
            "verdicts": json.loads(row["verdicts"])}


def pick_reaction(lines: dict, correct: bool, number: int) -> str:
    pool = lines["correct_reactions" if correct else "incorrect_reactions"]
    return pool[(number - 1) % len(pool)] if pool else ""


def load_attempt(conn, attempt_id: str, token: Optional[str]):
    row = conn.execute(
        "SELECT a.*, p.username FROM attempts a JOIN players p ON p.id = a.player_id WHERE a.id=?",
        (attempt_id,)).fetchone()
    expected = row["token_hash"] if row else "0" * 64
    ok = hmac.compare_digest(expected, hash_token(token or ""))
    if not row or not ok:  # same answer for unknown id and bad token: no existence oracle
        raise ApiError(404, "ATTEMPT_NOT_FOUND", "Attempt not found.")
    return row


def load_question(conn, attempt, question_id: str):
    # Only the attempt's own snapshot: a superseded question stays answerable for attempts that have it.
    q = conn.execute("SELECT q.* FROM questions q JOIN attempt_questions aq ON aq.question_id=q.id "
                     "WHERE aq.attempt_id=? AND q.id=?", (attempt["id"], question_id)).fetchone()
    if not q:
        raise ApiError(404, "QUESTION_NOT_FOUND", "Question not found in this quiz.")
    return q


def require_open(attempt):
    if attempt["finished_at"]:
        raise ApiError(409, "ATTEMPT_FINISHED", "This attempt is already finished.")


def hints_used(conn, attempt_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM hint_uses WHERE attempt_id=?", (attempt_id,)).fetchone()[0]


def question_out(q) -> dict:
    return {"id": q["id"], "number": q["number"], "text": q["text"],
            "options": json.loads(q["options"]), "source_location": json.loads(q["source_location"])}


RETRYABLE = worker.RETRYABLE

QUIZ_SELECT = ("SELECT q.*, CASE WHEN q.status='ready' THEN "
               "(SELECT COUNT(*) FROM questions WHERE quiz_id=q.id AND superseded=0) ELSE 0 END AS question_count "
               "FROM quizzes q")


def quiz_out(row) -> dict:
    return {k: row[k] for k in ("id", "title", "source_filename", "source_type", "status",
                                "failure_code", "failure_reason", "question_count", "ai_mode",
                                "created_at", "version", "last_regen_error", "hints_per_attempt",
                                "owner_username", "duplicate_of")} | {
        "location_type": "page" if row["source_type"] == "pdf" else "lines",
        "regenerating": bool(row["regenerating"]),
        # processing only: "queued" (waiting for a free worker), "reading" the document, "writing" questions
        "stage": worker.STAGE.get(row["id"], "queued") if row["status"] == "processing" else None,
        "retryable": row["status"] == "failed" and row["failure_code"] in RETRYABLE}


def display_name(username: str, number: int) -> str:
    return username if number == 1 else f"{username} ({number})"


def key_matches(stored_hash: Optional[str], key: Optional[str]) -> bool:
    """Timing-safe edit-key check. Always compares, so a missing hash/key costs the same."""
    same = hmac.compare_digest(stored_hash or "0" * 64, hash_token(key or ""))
    return bool(same and stored_hash and key)


def require_owner(conn, quiz_id: str, key: Optional[str]):
    """Quiz row (with question_count) for the key holder. Same 404 as an unknown quiz: no oracle."""
    row = conn.execute(QUIZ_SELECT + " WHERE q.id=?", (quiz_id,)).fetchone()
    if not key_matches(row["edit_key_hash"] if row else None, key):
        raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
    return row


def require_ready(row):
    if row["status"] != "ready":
        raise ApiError(409, "QUIZ_NOT_READY", "This quiz can't be edited yet.", {"status": row["status"]})


def sniff_ok(path: str, ext: str) -> bool:
    with open(path, "rb") as f:
        data = f.read()
    if ext == "pdf":
        return b"%PDF-" in data[:1024]
    if b"\x00" in data:
        return False
    for enc in ("utf-8-sig", os.environ.get("TEXT_FALLBACK_ENCODING", "cp1252")):
        try:
            data.decode(enc)
            return True
        except UnicodeDecodeError:
            pass
    return False


def clean_filename(filename: str, ext: str) -> str:
    base = re.split(r"[\\/]", unicodedata.normalize("NFKC", filename))[-1]
    return re.sub(r"[^\w .()-]", "_", base).strip()[:100] or f"document.{ext}"


# ---------------------------------------------------------------- models

class HealthOut(BaseModel):
    status: str
    ai_mode: str
    generation_available: bool
    voice_available: bool = False
    upload_max_mb: float = 10      # the upload limits, so the page can show them next to the upload box
    max_pdf_pages: int = 2000


class Quizmaster(BaseModel):
    id: str
    name: str
    tagline: str


class QuizmastersOut(BaseModel):
    quizmasters: list[Quizmaster]
    default: str


class PlayerIn(BaseModel):
    username: str = Field(max_length=200)


class PlayerOut(BaseModel):
    username: str
    created_at: str
    player_key: Optional[str] = None  # returned once, when this browser claims the name


class PlayerAttempt(BaseModel):
    attempt_id: str
    attempt_number: int
    display_name: str
    counts_for_leaderboard: bool
    is_uploader: bool = False  # the player's own quiz (not ranked); otherwise not counted = practice
    quiz_id: str
    quiz_title: str
    correct: int
    total: int
    hints_used: int
    finished: bool
    started_at: str


class PlayerDetail(BaseModel):
    username: str
    total_correct: int
    quizzes_played: int
    attempts: list[PlayerAttempt]


class UploadOut(BaseModel):
    id: str
    status: str
    edit_key: str


class RegenOut(BaseModel):
    id: str
    status: str
    regenerating: bool


class QuizOut(BaseModel):
    id: str
    title: str
    source_filename: str
    source_type: str
    location_type: str
    status: str
    failure_code: Optional[str]
    failure_reason: Optional[str]
    question_count: int
    ai_mode: str
    version: int
    regenerating: bool
    last_regen_error: Optional[str]
    hints_per_attempt: int
    owner_username: Optional[str] = None
    duplicate_of: Optional[str] = None
    created_at: str
    retryable: bool


class RetryOut(BaseModel):
    id: str
    status: str


class RetryRequestOut(BaseModel):
    requested: bool
    already: bool


class QuizKey(BaseModel):
    quiz_id: str = Field(max_length=50)
    edit_key: str = Field(max_length=200)


class NotificationsIn(BaseModel):
    quizzes: list[QuizKey] = Field(max_length=50)
    since_id: Optional[StrictInt] = Field(default=None, ge=0, le=2**62)


class NotificationOut(BaseModel):
    id: int
    quiz_id: str
    quiz_title: str
    type: str
    username: Optional[str]
    data: dict
    created_at: str


class NotificationsOut(BaseModel):
    notifications: list[NotificationOut]
    latest_id: int


class SpeechIn(BaseModel):
    text: Optional[str] = Field(default=None, min_length=1, max_length=400)  # one of the quizmaster's lines
    reply_id: Optional[int] = Field(default=None, ge=1)  # or one of its chat replies to this attempt


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=300)
    question_id: Optional[str] = Field(default=None, max_length=40)  # "explain question N"


class ChatOut(BaseModel):
    reply: str
    kind: str  # answer | off_topic | unavailable
    sources: list[dict]
    reply_id: int
    remaining: int


class SettingsIn(BaseModel):
    hints_per_attempt: StrictInt = Field(ge=0, le=3)  # the brief: up to 3 hints per quiz


class SettingsOut(BaseModel):
    quiz_id: str
    hints_per_attempt: int


class QuizList(BaseModel):
    quizzes: list[QuizOut]


class AttemptIn(BaseModel):
    username: str = Field(max_length=200)
    quizmaster_id: Optional[str] = Field(default=None, max_length=50)


class QuizmasterIntro(BaseModel):
    id: str
    name: str
    intro: str


class QuestionOut(BaseModel):
    id: str
    number: int
    text: str
    options: list[str]
    source_location: dict


class AttemptStartOut(BaseModel):
    attempt_id: str
    attempt_token: str
    quiz_id: str
    attempt_number: int
    display_name: str
    quiz_version: int
    quizmaster: QuizmasterIntro
    hints_total: int
    hints_remaining: int
    questions: list[QuestionOut]


class HintOut(BaseModel):
    level: int
    text: str


class AnswerResult(BaseModel):
    selected_index: int
    correct: bool
    correct_index: int
    source_quote: str
    reaction: str


class ResumeQuestion(QuestionOut):
    hints: list[HintOut]
    answer: Optional[AnswerResult]


class ResumeOut(BaseModel):
    attempt_id: str
    quiz_id: str
    username: str
    attempt_number: int
    display_name: str
    quiz_version: int
    finished: bool
    quizmaster: QuizmasterIntro
    hints_total: int
    hints_remaining: int
    questions: list[ResumeQuestion]


class AnswerIn(BaseModel):
    question_id: str = Field(max_length=50)
    selected_index: StrictInt = Field(ge=0, le=3)


class AnswerOut(BaseModel):
    question_id: str
    selected_index: int
    correct: bool
    correct_index: int
    source_quote: str
    source_location: dict
    reaction: str
    answered_count: int
    question_count: int


class HintSpentOut(BaseModel):
    question_id: str
    level: int
    text: str
    hints_remaining: int


class FinishOut(BaseModel):
    attempt_id: str
    quiz_id: str
    correct: int
    total: int
    hints_used: int
    display_name: str
    verdict: str
    finished_at: str


class LeaderEntry(BaseModel):
    rank: int
    username: str
    total_correct: int
    quizzes_played: int
    attempts: int


class LeaderboardOut(BaseModel):
    entries: list[LeaderEntry]


class QuizLeaderEntry(BaseModel):
    rank: Optional[int]
    display_name: str
    username: str
    attempt_number: int
    correct: int
    total: int
    hints_used: int
    finished_at: Optional[str]
    quiz_version: int
    counts_for_leaderboard: bool


class QuizLeaderboardOut(BaseModel):
    entries: list[QuizLeaderEntry]


class QuestionFull(BaseModel):
    id: str
    number: int
    text: str
    options: list[str]
    correct_index: int
    source_quote: str
    source_location: dict
    hints: list[HintOut]


class EditOut(BaseModel):
    quiz: QuizOut
    questions: list[QuestionFull]


class QuestionPatch(BaseModel):
    text: Optional[str] = Field(default=None, max_length=1000)
    options: Optional[list[str]] = Field(default=None, max_length=10)
    correct_index: Optional[StrictInt] = None
    hints: Optional[list[str]] = Field(default=None, max_length=10)
    source_quote: Optional[str] = Field(default=None, max_length=5000)


# ---------------------------------------------------------------- routes

api = APIRouter(prefix="/api")
Token = Header(default=None, alias="X-Attempt-Token")
EditKey = Header(default=None, alias="X-Edit-Key")


@api.get("/health", response_model=HealthOut)
def health(request: Request):
    limits = {"upload_max_mb": request.app.state.settings.upload_max_mb,
              "max_pdf_pages": int(os.environ.get("MAX_PDF_PAGES", "2000"))}
    ai = worker.ai
    if ai is None:
        return {"status": "ok", "ai_mode": "stub", "generation_available": False, "voice_available": False, **limits}
    voice = bool(getattr(ai, "voice_available", lambda: False)())
    return {"status": "ok", "ai_mode": ai.ai_mode(), "generation_available": bool(ai.generation_available()),
            "voice_available": voice, **limits}


@api.get("/quizmasters", response_model=QuizmastersOut)
def quizmasters():
    ai = require_ai()
    return {"quizmasters": ai.PERSONAS, "default": ai.DEFAULT_PERSONA}


PlayerKey = Header(default=None, alias="X-Player-Key")


def name_taken() -> ApiError:
    return ApiError(409, "USERNAME_TAKEN", "That username belongs to another player. Pick a different one.")


def require_player(conn, name: str, key: Optional[str]):
    """The player row, if this request may act as `name`: the name was claimed with this key, or it was made
    before names had keys. Usernames have no passwords (the brief says to skip them); the browser that
    claims a name holds a secret key instead, so no one else can play, upload or ask as that name."""
    row = conn.execute("SELECT id, username, key_hash FROM players WHERE username=? COLLATE NOCASE", (name,)).fetchone()
    if not row:
        raise ApiError(404, "PLAYER_NOT_FOUND", "No player with that username.")
    if row["key_hash"] is not None and not key_matches(row["key_hash"], key):
        raise name_taken()
    return row


@api.post("/players", response_model=PlayerOut, status_code=201)
def create_player(body: PlayerIn, request: Request, conn=Depends(get_db), key: Optional[str] = PlayerKey):
    """Claim a username (201, with a new `player_key`) or sign back in with it (200, the stored key must match).
    A name from before keys existed is claimed by the next browser that uses it."""
    name = normalize_username(body.username)
    row = conn.execute("SELECT username, created_at, key_hash FROM players WHERE username=? COLLATE NOCASE", (name,)).fetchone()
    if row and row["key_hash"] is not None:
        if not key_matches(row["key_hash"], key):
            raise name_taken()
        return JSONResponse({"username": row["username"], "created_at": row["created_at"]}, status_code=200)
    new_key = secrets.token_urlsafe(32)
    if row:  # made before names had keys: this browser claims it
        claimed = conn.execute("UPDATE players SET key_hash=? WHERE username=? COLLATE NOCASE AND key_hash IS NULL",
                               (hash_token(new_key), name)).rowcount == 1
        if not claimed:
            raise name_taken()
        return JSONResponse({"username": row["username"], "created_at": row["created_at"], "player_key": new_key},
                            status_code=200)
    s: Settings = request.app.state.settings
    request.app.state.limiter.hit(f"player:{client_ip(request)}", *s.player_create_rate, "players")
    created = conn.execute("INSERT OR IGNORE INTO players (username, created_at, key_hash) VALUES (?, ?, ?)",
                           (name, db.now(), hash_token(new_key))).rowcount == 1
    if not created:  # someone claimed it a moment ago
        raise name_taken()
    row = conn.execute("SELECT username, created_at FROM players WHERE username=? COLLATE NOCASE", (name,)).fetchone()
    return {**dict(row), "player_key": new_key}


ATTEMPT_ROWS = (
    "SELECT a.id AS attempt_id, a.quiz_id, a.player_id, p.username, qz.title AS quiz_title, "
    "a.attempt_number, a.quiz_version, a.started_at, a.finished_at, a.is_uploader, "
    "(SELECT COUNT(*) FROM answers WHERE attempt_id=a.id AND correct=1) AS correct, "
    "(SELECT COUNT(*) FROM answers WHERE attempt_id=a.id) AS answered, "
    "(SELECT COUNT(*) FROM attempt_questions WHERE attempt_id=a.id) AS total, "
    "(SELECT COUNT(*) FROM hint_uses WHERE attempt_id=a.id) AS hints_used "
    "FROM attempts a JOIN players p ON p.id=a.player_id JOIN quizzes qz ON qz.id=a.quiz_id")


def attempt_rows(conn, where: str = "", args: tuple = ()) -> list:
    return conn.execute(ATTEMPT_ROWS + where, args).fetchall()


def ranked(r) -> bool:
    """Only a player's first attempt at a quiz is ranked; later ones are practice. The answers are shown after
    each question, so counting the best attempt would let anyone replay for a perfect score. The first attempt
    *started* counts (finished or not), so abandoning a peek and starting over doesn't help either."""
    return not r["is_uploader"] and r["attempt_number"] == 1


def first_per_quiz(rows) -> dict:
    """{(player_id, quiz_id): the ranked attempt}."""
    return {(r["player_id"], r["quiz_id"]): r for r in rows if ranked(r)}


def totals(rows) -> dict:
    """player_id -> overall figures. Computed in Python over all attempts, which is adequate at this
    scale; move to SQL window functions if attempts reach the hundreds of thousands."""
    out = {}
    for (pid, _), r in first_per_quiz(rows).items():
        t = out.setdefault(pid, {"username": r["username"], "total_correct": 0, "quizzes_played": 0, "attempts": 0})
        t["total_correct"] += r["correct"]
        t["quizzes_played"] += 1
    for r in rows:
        if not r["is_uploader"]:
            out[r["player_id"]]["attempts"] += 1
    return out


@api.get("/players/{username}", response_model=PlayerDetail)
def get_player(username: str, conn=Depends(get_db)):
    name = normalize_username(username)
    player = conn.execute("SELECT id, username FROM players WHERE username=? COLLATE NOCASE", (name,)).fetchone()
    if not player:
        raise ApiError(404, "PLAYER_NOT_FOUND", "No player with that username.")
    rows = attempt_rows(conn, " WHERE a.player_id=?", (player["id"],))
    t = totals(rows).get(player["id"], {"total_correct": 0, "quizzes_played": 0})
    name = player["username"]  # as first typed
    attempts = [{**dict(r), "display_name": display_name(name, r["attempt_number"]),
                 "finished": r["finished_at"] is not None, "counts_for_leaderboard": ranked(r)}
                for r in sorted(rows, key=lambda r: (r["started_at"], r["attempt_number"]), reverse=True)]
    return {"username": name, "total_correct": t["total_correct"], "quizzes_played": t["quizzes_played"],
            "attempts": attempts}


@api.post("/quizzes", response_model=UploadOut, status_code=202)
async def upload_quiz(request: Request):
    s: Settings = request.app.state.settings
    ip = client_ip(request)
    request.app.state.limiter.hit_many(*upload_limits(s, ip), count=False)  # counted only once accepted
    ai = require_ai()
    require_generation(ai)
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > s.upload_max_bytes + MULTIPART_SLACK:
        raise too_large(s.upload_max_mb)
    try:  # a stalled body must not hold a worker or a queue slot
        async with asyncio.timeout(s.upload_timeout_s):
            upload_name, path, ext, owner, digest = await _receive_upload(request, s)
    except TimeoutError:
        raise ApiError(408, "REQUEST_TIMEOUT", "The upload took too long. Try again.")
    gen: worker.Generator = request.app.state.gen
    reserved = False
    conn = db.connect(s.db_path)
    try:
        same = "SELECT id, title, status, duplicate_of FROM quizzes WHERE file_sha256=?"
        if row := conn.execute(same, (digest,)).fetchone():  # identical file: point to it, spend nothing
            raise duplicate_document(conn, row)
        # Queue slot reserved only once the file is fully received, validated and new.
        reserve_slot(gen, ip)
        reserved = True
        request.app.state.limiter.hit_many(*upload_limits(s, ip), ai_job_limit(s))
        quiz_id = os.path.basename(path).rsplit(".", 1)[0]
        name = clean_filename(upload_name, ext)
        edit_key = secrets.token_urlsafe(32)  # shown once; only the hash is stored
        try:
            conn.execute(
                "INSERT INTO quizzes (id, title, source_filename, source_type, stored_path, status, "
                "ai_mode, created_at, uploader_ip, edit_key_hash, hints_per_attempt, owner_username, file_sha256) "
                "VALUES (?,?,?,?,?, 'processing', ?, ?, ?, ?, ?, ?, ?)",
                (quiz_id, name, name, ext, path, ai.ai_mode(), db.now(), ip, hash_token(edit_key),
                 s.hints_per_quiz, owner, digest))
        except sqlite3.IntegrityError:  # the same file arrived twice at once: the other one won
            row = conn.execute(same, (digest,)).fetchone()
            if not row:
                raise
            raise duplicate_document(conn, row)
        gen.submit(quiz_id, path, ext, ip=ip)
    except BaseException:
        if reserved:
            gen.release(ip)
        with suppress(FileNotFoundError):
            os.remove(path)
        raise
    finally:
        conn.close()
    return {"id": quiz_id, "status": "processing", "edit_key": edit_key}


async def _receive_upload(request: Request, s: Settings):
    """Receive + validate the file; returns (client filename, stored path, ext, owner, sha256). No DB row yet."""
    try:
        form = await request.form(max_files=1, max_fields=2)
    except (ValueError, KeyError, AssertionError) as e:
        raise ApiError(400, "BAD_REQUEST", "The upload could not be read.") from e
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        raise ApiError(422, "VALIDATION_ERROR", "Send one file in the 'file' field.",
                       {"fields": [{"field": "file", "issue": "required"}]})
    raw_owner = form.get("username")
    if not isinstance(raw_owner, str) or not raw_owner.strip():  # quizzes are made from a signed-in name
        raise ApiError(401, "SIGN_IN_REQUIRED", "Sign in with a username to upload a quiz.")
    if True:  # must be this browser's own player
        owner = normalize_username(raw_owner)
        conn = db.connect(s.db_path)
        try:
            owner = require_player(conn, owner, request.headers.get("x-player-key"))["username"]
        finally:
            conn.close()
    ext = upload.filename.rsplit(".", 1)[-1].lower() if "." in upload.filename else ""
    if ext not in s.allowed_extensions:
        raise ApiError(415, "FILE_REJECTED", "Only PDF and .txt files are supported.",
                       {"reason": "bad_extension"})
    path = os.path.join(s.upload_dir, f"{new_id('q')}.{ext}")  # server-generated name only
    size = 0
    digest = hashlib.sha256()
    try:
        with open(path, "wb") as out:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > s.upload_max_bytes:
                    raise too_large(s.upload_max_mb)
                digest.update(chunk)
                out.write(chunk)
        if size == 0:
            raise ApiError(400, "FILE_REJECTED", "The file is empty.", {"reason": "empty"})
        if not sniff_ok(path, ext):
            raise ApiError(400, "FILE_REJECTED", "The file's contents don't match its type.",
                           {"reason": "bad_content"})
    except BaseException:
        with suppress(FileNotFoundError):
            os.remove(path)
        raise
    return upload.filename, path, ext, owner, digest.hexdigest()


@api.get("/quizzes", response_model=QuizList)
def list_quizzes(conn=Depends(get_db)):
    rows = conn.execute(QUIZ_SELECT + " ORDER BY q.created_at DESC, q.rowid DESC").fetchall()
    return {"quizzes": [quiz_out(r) for r in rows]}


@api.get("/quizzes/{quiz_id}", response_model=QuizOut)
def get_quiz(quiz_id: str, conn=Depends(get_db)):
    row = conn.execute(QUIZ_SELECT + " WHERE q.id=?", (quiz_id,)).fetchone()
    if not row:
        raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
    return quiz_out(row)


@api.post("/quizzes/{quiz_id}/attempts", response_model=AttemptStartOut, status_code=201)
def start_attempt(quiz_id: str, body: AttemptIn, request: Request, conn=Depends(get_db),
                  edit_key: Optional[str] = EditKey, player_key: Optional[str] = PlayerKey):
    s: Settings = request.app.state.settings
    ai = require_ai()
    persona_id = body.quizmaster_id or ai.DEFAULT_PERSONA
    if persona_id not in {p["id"] for p in ai.PERSONAS}:
        raise ApiError(422, "VALIDATION_ERROR", "Unknown quizmaster.",
                       {"fields": [{"field": "quizmaster_id", "issue": "unknown"}]})
    name = normalize_username(body.username)
    ip = client_ip(request)
    request.app.state.limiter.hit(f"attempt:{ip}", *s.attempt_start_rate, "attempt_starts")
    token = secrets.token_urlsafe(32)
    attempt_id = new_id("a")
    with db.tx(conn):  # BEGIN IMMEDIATE: number allocation and question snapshot can't race a swap
        player = require_player(conn, name, player_key)
        quiz = conn.execute("SELECT status, version, edit_key_hash, hints_per_attempt, owner_username FROM quizzes WHERE id=?",
                            (quiz_id,)).fetchone()
        if not quiz:
            raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
        if quiz["status"] != "ready":
            raise ApiError(409, "QUIZ_NOT_READY", "This quiz can't be played yet.", {"status": quiz["status"]})
        number = conn.execute("SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM attempts "
                              "WHERE player_id=? AND quiz_id=?", (player["id"], quiz_id)).fetchone()[0]
        # The owner is the name that uploaded it; another name on the same browser plays (and ranks) normally.
        # Quizzes from before uploads needed a name fall back to the edit key.
        name = player["username"]  # the stored capitals, whatever was typed this time
        # Seeded base quizzes have a label but no key: nobody owns them, so every name ranks.
        is_uploader = (quiz["owner_username"].casefold() == name.casefold() if quiz["owner_username"] and quiz["edit_key_hash"]
                       else key_matches(quiz["edit_key_hash"], edit_key))
        # "Up to 3 hints per quiz": the first attempt gets the quiz's hints (never more than 3); practice
        # attempts get none (the answers were already shown in the first one).
        hints = min(3, quiz["hints_per_attempt"]) if number == 1 else 0
        conn.execute(
            "INSERT INTO attempts (id, player_id, quiz_id, quizmaster_id, token_hash, client_ip, "
            "hints_total, started_at, attempt_number, quiz_version, is_uploader) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (attempt_id, player["id"], quiz_id, persona_id, hash_token(token), ip,
             hints, db.now(), number, quiz["version"], int(is_uploader)))
        questions = conn.execute("SELECT * FROM questions WHERE quiz_id=? AND superseded=0 ORDER BY number",
                                 (quiz_id,)).fetchall()
        conn.executemany("INSERT INTO attempt_questions (attempt_id, question_id) VALUES (?,?)",
                         [(attempt_id, q["id"]) for q in questions])
    meta = persona_meta(persona_id)
    return {
        "attempt_id": attempt_id, "attempt_token": token, "quiz_id": quiz_id,
        "attempt_number": number, "display_name": display_name(name, number), "quiz_version": quiz["version"],
        "quizmaster": {"id": persona_id, "name": meta["name"],
                       "intro": persona_lines(conn, quiz_id, persona_id)["intro"]},
        "hints_total": hints, "hints_remaining": hints,
        "questions": [question_out(q) for q in questions],
    }


@api.get("/attempts/{attempt_id}", response_model=ResumeOut)
def resume_attempt(attempt_id: str, token: Optional[str] = Token, conn=Depends(get_db)):
    a = load_attempt(conn, attempt_id, token)
    lines = persona_lines(conn, a["quiz_id"], a["quizmaster_id"])
    answers = {r["question_id"]: r for r in conn.execute(
        "SELECT * FROM answers WHERE attempt_id=?", (attempt_id,))}
    spent = defaultdict(list)
    for r in conn.execute(
            "SELECT h.question_id, h.level, h.text FROM hint_uses u JOIN hints h "
            "ON h.question_id=u.question_id AND h.level=u.level WHERE u.attempt_id=? ORDER BY h.level",
            (attempt_id,)):
        spent[r["question_id"]].append({"level": r["level"], "text": r["text"]})
    questions = []
    for q in conn.execute("SELECT q.* FROM questions q JOIN attempt_questions aq ON aq.question_id=q.id "
                          "WHERE aq.attempt_id=? ORDER BY q.number", (attempt_id,)):
        ans = answers.get(q["id"])
        questions.append(question_out(q) | {
            "hints": spent[q["id"]],
            "answer": None if not ans else {
                "selected_index": ans["selected_index"], "correct": bool(ans["correct"]),
                "correct_index": q["correct_index"], "source_quote": q["source_quote"],
                "reaction": pick_reaction(lines, bool(ans["correct"]), q["number"])},
        })
    return {
        "attempt_id": attempt_id, "quiz_id": a["quiz_id"], "username": a["username"],
        "attempt_number": a["attempt_number"], "display_name": display_name(a["username"], a["attempt_number"]),
        "quiz_version": a["quiz_version"],
        "finished": a["finished_at"] is not None,
        "quizmaster": {"id": a["quizmaster_id"], "name": persona_meta(a["quizmaster_id"])["name"],
                       "intro": lines["intro"]},
        "hints_total": a["hints_total"],
        "hints_remaining": a["hints_total"] - hints_used(conn, attempt_id),
        "questions": questions,
    }


def snapshot_total(conn, attempt_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM attempt_questions WHERE attempt_id=?", (attempt_id,)).fetchone()[0]


@api.post("/attempts/{attempt_id}/answers", response_model=AnswerOut)
def answer(attempt_id: str, body: AnswerIn, token: Optional[str] = Token, conn=Depends(get_db)):
    with db.tx(conn):
        a = load_attempt(conn, attempt_id, token)
        require_open(a)
        q = load_question(conn, a, body.question_id)
        correct = body.selected_index == q["correct_index"]  # server decides; body extras ignored
        try:
            conn.execute(
                "INSERT INTO answers (attempt_id, question_id, selected_index, correct, answered_at) "
                "VALUES (?,?,?,?,?)", (attempt_id, q["id"], body.selected_index, int(correct), db.now()))
        except sqlite3.IntegrityError:
            raise ApiError(409, "ALREADY_ANSWERED", "You already answered this question.")
        answered = conn.execute("SELECT COUNT(*) FROM answers WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
        total = snapshot_total(conn, attempt_id)
    lines = persona_lines(conn, a["quiz_id"], a["quizmaster_id"])
    return {
        "question_id": q["id"], "selected_index": body.selected_index, "correct": correct,
        "correct_index": q["correct_index"], "source_quote": q["source_quote"],
        "source_location": json.loads(q["source_location"]),
        "reaction": pick_reaction(lines, correct, q["number"]),
        "answered_count": answered, "question_count": total,
    }


@api.post("/attempts/{attempt_id}/questions/{question_id}/hint", response_model=HintSpentOut)
def hint(attempt_id: str, question_id: str, token: Optional[str] = Token, conn=Depends(get_db)):
    limit_err = ApiError(409, "HINT_LIMIT_REACHED", "You have used all your hints for this quiz.")
    with db.tx(conn):  # spend + reveal in one transaction
        a = load_attempt(conn, attempt_id, token)
        require_open(a)
        q = load_question(conn, a, question_id)
        if conn.execute("SELECT 1 FROM answers WHERE attempt_id=? AND question_id=?",
                        (attempt_id, q["id"])).fetchone():
            raise ApiError(409, "QUESTION_ALREADY_ANSWERED", "That question is already answered.")
        used = hints_used(conn, attempt_id)
        level = conn.execute("SELECT COUNT(*) FROM hint_uses WHERE attempt_id=? AND question_id=?",
                             (attempt_id, q["id"])).fetchone()[0] + 1
        if used >= a["hints_total"] or level > 3:
            raise limit_err
        try:  # the hint_cap trigger and UNIQUE back this up at the DB level
            conn.execute("INSERT INTO hint_uses (attempt_id, question_id, level, used_at) VALUES (?,?,?,?)",
                         (attempt_id, q["id"], level, db.now()))
        except sqlite3.IntegrityError:
            raise limit_err
        text = conn.execute("SELECT text FROM hints WHERE question_id=? AND level=?",
                            (q["id"], level)).fetchone()["text"]
    return {"question_id": q["id"], "level": level, "text": text,
            "hints_remaining": a["hints_total"] - used - 1}


@api.post("/attempts/{attempt_id}/finish", response_model=FinishOut)
def finish(attempt_id: str, token: Optional[str] = Token, conn=Depends(get_db)):
    with db.tx(conn):
        a = load_attempt(conn, attempt_id, token)
        finished_at = a["finished_at"] or db.now()
        won = conn.execute("UPDATE attempts SET finished_at=? WHERE id=? AND finished_at IS NULL",
                           (finished_at, attempt_id)).rowcount == 1
        if won and not a["is_uploader"]:  # first finish only; the owner's own plays aren't news
            db.notify(conn, a["quiz_id"], "attempt_finished", a["username"], {
                "username": a["username"], "display_name": display_name(a["username"], a["attempt_number"]),
                "correct": conn.execute("SELECT COUNT(*) FROM answers WHERE attempt_id=? AND correct=1",
                                        (attempt_id,)).fetchone()[0],
                "total": snapshot_total(conn, attempt_id)})
    correct = conn.execute("SELECT COUNT(*) FROM answers WHERE attempt_id=? AND correct=1",
                           (attempt_id,)).fetchone()[0]
    total = snapshot_total(conn, attempt_id)
    ratio = correct / total if total else 0
    tier = "high" if ratio >= 0.8 else "mid" if ratio >= 0.5 else "low"
    verdict = persona_lines(conn, a["quiz_id"], a["quizmaster_id"])["verdicts"].get(tier, "")
    return {"attempt_id": attempt_id, "quiz_id": a["quiz_id"], "correct": correct, "total": total,
            "hints_used": hints_used(conn, attempt_id), "verdict": verdict, "finished_at": finished_at,
            "display_name": display_name(a["username"], a["attempt_number"])}


def with_ranks(items: list, key) -> None:
    """Competition ranking (1,1,3): ties on key() share the first position."""
    for i, it in enumerate(items):
        it["rank"] = items[i - 1]["rank"] if i and key(items[i - 1]) == key(it) else i + 1


@api.get("/quizzes/{quiz_id}/leaderboard", response_model=QuizLeaderboardOut)
def quiz_leaderboard(quiz_id: str, limit: int = Query(50, ge=1, le=100), conn=Depends(get_db)):
    if not conn.execute("SELECT 1 FROM quizzes WHERE id=?", (quiz_id,)).fetchone():
        raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
    rows = [r for r in attempt_rows(conn, " WHERE a.quiz_id=?", (quiz_id,))
            if r["answered"] or r["finished_at"]]  # empty abandoned attempts stay hidden
    # unfinished sorts after finished on a full tie; each row keeps its own total (edits can change it)
    def key(r):
        return (-r["correct"], r["hints_used"], r["finished_at"] is None, r["finished_at"] or "")
    counted = sorted((r for r in rows if ranked(r)), key=key)  # one row per player: their first attempt
    owners = sorted((r for r in rows if r["is_uploader"]), key=key)
    entries = [{**dict(r), "display_name": display_name(r["username"], r["attempt_number"]),
                "finished_at": r["finished_at"], "counts_for_leaderboard": True, "_k": key(r)} for r in counted]
    with_ranks(entries, lambda e: e["_k"])
    entries += [{**dict(r), "display_name": display_name(r["username"], r["attempt_number"]),
                 "rank": None, "counts_for_leaderboard": False} for r in owners]
    return {"entries": entries[:limit]}


@api.get("/leaderboard", response_model=LeaderboardOut)
def leaderboard(limit: int = Query(50, ge=1, le=100), conn=Depends(get_db)):
    entries = sorted(totals(attempt_rows(conn)).values(),
                     key=lambda t: (-t["total_correct"], t["quizzes_played"], t["username"]))
    with_ranks(entries, lambda t: (t["total_correct"], t["quizzes_played"]))
    return {"entries": entries[:limit]}


@api.get("/quizzes/{quiz_id}/cost")
def quiz_cost(quiz_id: str, conn=Depends(get_db)):
    if not conn.execute("SELECT 1 FROM quizzes WHERE id=?", (quiz_id,)).fetchone():
        raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
    return {"quiz_id": quiz_id, **require_ai().quiz_cost(quiz_id)}


@api.get("/costs")
def costs():
    return require_ai().costs_summary()


@api.get("/costs/quizzes")
def costs_per_quiz(conn=Depends(get_db)):
    """The cost page: every quiz with what its AI work cost to make, edit and play (newest first), plus the
    per-provider summary. From the app's own ledger of every AI call."""
    ai = require_ai()
    usage = ai.cost_breakdown() if hasattr(ai, "cost_breakdown") else {}
    empty = {"make_usd": 0.0, "edit_usd": 0.0, "play_usd": 0.0, "total_usd": 0.0, "calls": 0, "failed_calls": 0,
             "tokens_in": 0, "tokens_out": 0, "voice_chars": 0, "models": []}
    rows = conn.execute("SELECT id, title, owner_username, created_at, status, ai_mode FROM quizzes "
                        "ORDER BY created_at DESC, rowid DESC").fetchall()
    return {"summary": ai.costs_summary(),
            "quizzes": [{**dict(r), **usage.get(r["id"], empty)} for r in rows]}


# ---------------------------------------------------------------- owner endpoints

def full_question(conn, q) -> dict:
    hints = conn.execute("SELECT level, text FROM hints WHERE question_id=? ORDER BY level", (q["id"],)).fetchall()
    return {"id": q["id"], "number": q["number"], "text": q["text"], "options": json.loads(q["options"]),
            "correct_index": q["correct_index"], "source_quote": q["source_quote"],
            "source_location": json.loads(q["source_location"]), "hints": [dict(h) for h in hints]}


def current_questions(conn, quiz_id: str) -> list:
    return conn.execute("SELECT * FROM questions WHERE quiz_id=? AND superseded=0 ORDER BY number",
                        (quiz_id,)).fetchall()


def busy(status: str) -> ApiError:
    return ApiError(409, "QUIZ_BUSY", "This quiz is being changed right now. Try again in a moment.",
                    {"status": status})


@contextmanager
def editing(request: Request, conn, quiz_id: str):
    """One in-flight question edit per quiz (in-memory: single process), and none during a whole
    regeneration. The flag is set before the DB check so it and regenerate_quiz can't both miss each other."""
    st = request.app.state
    with st.edit_lock:
        if quiz_id in st.edit_busy:
            raise busy("editing")
        st.edit_busy.add(quiz_id)
    try:
        if conn.execute("SELECT regenerating FROM quizzes WHERE id=?", (quiz_id,)).fetchone()[0]:
            raise busy("regenerating")
        yield
    finally:
        with st.edit_lock:
            st.edit_busy.discard(quiz_id)


def swap_question(conn, quiz_id: str, old_id: str, q) -> dict:
    """Supersede old_id and insert the new row with the same number, atomically. Rechecks everything
    under the write lock: the AI call may have taken a while."""
    if len(q.options) != 4 or len(q.hints) != 3:
        raise ApiError(503, "AI_UNAVAILABLE", "The quiz generator returned an unusable question.")
    with db.tx(conn):
        old = conn.execute("SELECT * FROM questions WHERE id=? AND quiz_id=? AND superseded=0",
                           (old_id, quiz_id)).fetchone()
        if not old:
            raise ApiError(404, "QUESTION_NOT_FOUND", "That question was already changed. Reload the editor.",
                           {"reason": "superseded"})
        if conn.execute("SELECT regenerating FROM quizzes WHERE id=?", (quiz_id,)).fetchone()[0]:
            raise busy("regenerating")
        new_id_ = new_id("qn")
        conn.execute("UPDATE questions SET superseded=1 WHERE id=?", (old_id,))
        conn.execute(
            "INSERT INTO questions (id, quiz_id, number, text, options, correct_index, source_quote, "
            "source_location) VALUES (?,?,?,?,?,?,?,?)",
            (new_id_, quiz_id, old["number"], q.text, json.dumps(q.options), int(q.correct_index),
             q.source_quote, json.dumps(q.source_location)))
        conn.executemany("INSERT INTO hints (question_id, level, text) VALUES (?,?,?)",
                         [(new_id_, lvl, h) for lvl, h in enumerate(q.hints, start=1)])
    return full_question(conn, conn.execute("SELECT * FROM questions WHERE id=?", (new_id_,)).fetchone())


def current_question(conn, quiz_id: str, question_id: str):
    q = conn.execute("SELECT * FROM questions WHERE id=? AND quiz_id=? AND superseded=0",
                     (question_id, quiz_id)).fetchone()
    if not q:
        stale = conn.execute("SELECT 1 FROM questions WHERE id=? AND quiz_id=?", (question_id, quiz_id)).fetchone()
        raise ApiError(404, "QUESTION_NOT_FOUND", "Not a current question of this quiz."
                       + (" It was changed; reload the editor." if stale else ""),
                       {"reason": "superseded"} if stale else None)
    return q


@api.get("/quizzes/{quiz_id}/edit", response_model=EditOut)
def edit_view(quiz_id: str, conn=Depends(get_db), key: Optional[str] = EditKey):
    quiz = require_owner(conn, quiz_id, key)
    require_ready(quiz)
    return {"quiz": quiz_out(quiz), "questions": [full_question(conn, q) for q in current_questions(conn, quiz_id)]}


@api.patch("/quizzes/{quiz_id}/settings", response_model=SettingsOut)
def quiz_settings(quiz_id: str, body: SettingsIn, conn=Depends(get_db), key: Optional[str] = EditKey):
    require_owner(conn, quiz_id, key)
    conn.execute("UPDATE quizzes SET hints_per_attempt=? WHERE id=?", (body.hints_per_attempt, quiz_id))
    return {"quiz_id": quiz_id, "hints_per_attempt": body.hints_per_attempt}


@api.delete("/quizzes/{quiz_id}", status_code=204)
def delete_quiz(quiz_id: str, request: Request, conn=Depends(get_db), key: Optional[str] = EditKey):
    """The owner removes the quiz for everyone: its questions, attempts, scores, chat and the uploaded file.
    The ledger of AI calls is kept (unlinked), so money already spent still counts against the budget."""
    st = request.app.state
    quiz = require_owner(conn, quiz_id, key)
    with st.edit_lock:
        editing = quiz_id in st.edit_busy
    if quiz["status"] == "processing" or quiz["regenerating"] or editing:
        raise busy("processing" if quiz["status"] == "processing" else "regenerating")  # a worker would write to it
    attempts = "SELECT id FROM attempts WHERE quiz_id=?"
    with db.tx(conn):
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}  # chat tables are created lazily
        for table in ("attempt_questions", "answers", "hint_uses", "chat_messages"):
            if table in have:
                conn.execute(f"DELETE FROM {table} WHERE attempt_id IN ({attempts})", (quiz_id,))
        conn.execute("DELETE FROM hints WHERE question_id IN (SELECT id FROM questions WHERE quiz_id=?)", (quiz_id,))
        for table in ("attempts", "questions", "persona_lines", "notifications", "chat_passages", "chat_indexed",
                      "ai_quizzes", "ai_reservations"):
            if table in have:
                conn.execute(f"DELETE FROM {table} WHERE quiz_id=?", (quiz_id,))
        if "ai_calls" in have:
            conn.execute("UPDATE ai_calls SET quiz_id=NULL WHERE quiz_id=?", (quiz_id,))
        conn.execute("UPDATE quizzes SET duplicate_of=NULL WHERE duplicate_of=?", (quiz_id,))
        conn.execute("DELETE FROM quizzes WHERE id=?", (quiz_id,))
    with suppress(OSError):
        os.remove(quiz["stored_path"])
    return Response(status_code=204)


@api.post("/quizzes/{quiz_id}/regenerate", response_model=RegenOut, status_code=202)
def regenerate_quiz(quiz_id: str, request: Request, conn=Depends(get_db), key: Optional[str] = EditKey):
    st = request.app.state
    quiz = require_owner(conn, quiz_id, key)
    require_ready(quiz)
    ai = require_ai()
    if quiz["regenerating"]:
        raise busy("regenerating")
    require_generation(ai)
    gen: worker.Generator = st.gen
    ip = client_ip(request)
    reserve_slot(gen, ip)
    claimed = False
    try:
        # Atomic claim: of two concurrent calls exactly one flips 0 -> 1.
        claimed = conn.execute("UPDATE quizzes SET regenerating=1, last_regen_error=NULL "
                               "WHERE id=? AND regenerating=0 AND status='ready'", (quiz_id,)).rowcount == 1
        if not claimed:
            raise busy("regenerating")
        with st.edit_lock:
            question_edit_running = quiz_id in st.edit_busy
        if question_edit_running:
            raise busy("editing")
        # A whole new set of questions costs about as much as a new quiz, so it also uses the upload budget.
        st.limiter.hit_many(*regen_limits(st.settings, quiz_id, ip), *upload_limits(st.settings, ip),
                            ai_job_limit(st.settings))
        gen.submit(quiz_id, quiz["stored_path"], quiz["source_type"], regen=True, ip=ip)
    except BaseException:
        if claimed:
            conn.execute("UPDATE quizzes SET regenerating=0 WHERE id=?", (quiz_id,))
        gen.release(ip)
        raise
    return {"id": quiz_id, "status": "ready", "regenerating": True}


@api.post("/quizzes/{quiz_id}/retry", response_model=RetryOut, status_code=202)
def retry_quiz(quiz_id: str, request: Request, conn=Depends(get_db), key: Optional[str] = EditKey):
    st = request.app.state
    quiz = require_owner(conn, quiz_id, key)
    if quiz["status"] != "failed":
        raise ApiError(409, "QUIZ_NOT_READY", "Only a failed quiz can be retried.", {"status": quiz["status"]})
    if quiz["failure_code"] not in RETRYABLE:
        raise ApiError(409, "QUIZ_NOT_RETRYABLE", "This quiz can't be retried. Upload a different file.",
                       {"failure_code": quiz["failure_code"]})
    if not os.path.isfile(quiz["stored_path"]):
        raise ApiError(409, "QUIZ_NOT_RETRYABLE", "The stored file is gone. Please re-upload.",
                       {"failure_code": quiz["failure_code"], "reason": "file_missing"})
    ai = require_ai()
    require_generation(ai)
    ip = client_ip(request)
    reserve_slot(st.gen, ip)  # first, so a refusal here doesn't use quota
    try:
        st.limiter.hit_many(*upload_limits(st.settings, ip), ai_job_limit(st.settings))  # shares the upload budget
    except BaseException:
        st.gen.release(ip)
        raise
    try:  # atomic claim: of N concurrent retries exactly one flips failed -> processing
        won = conn.execute(
            "UPDATE quizzes SET status='processing', failure_code=NULL, failure_reason=NULL, ai_mode=? "
            "WHERE id=? AND status='failed' AND failure_code=?",
            (ai.ai_mode(), quiz_id, quiz["failure_code"])).rowcount == 1
        if not won:
            cur = conn.execute("SELECT status FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
            raise ApiError(409, "QUIZ_NOT_READY", "This quiz is already being retried.",
                           {"status": cur["status"] if cur else "processing"})
    except BaseException:
        st.gen.release(ip)
        raise
    try:
        st.gen.submit(quiz_id, quiz["stored_path"], quiz["source_type"], ip=ip)
    except BaseException:
        st.gen.release(ip)
        conn.execute("UPDATE quizzes SET status='failed', failure_code=?, failure_reason=? "
                     "WHERE id=? AND status='processing'", (quiz["failure_code"], quiz["failure_reason"], quiz_id))
        raise
    return {"id": quiz_id, "status": "processing"}


@api.post("/quizzes/{quiz_id}/retry-requests", response_model=RetryRequestOut)
def request_retry(quiz_id: str, body: PlayerIn, request: Request, conn=Depends(get_db),
                  player_key: Optional[str] = PlayerKey):
    name = normalize_username(body.username)
    request.app.state.limiter.hit(f"retryreq:{client_ip(request)}", *request.app.state.settings.retry_request_rate,
                                  "retry_requests")
    with db.tx(conn):
        name = require_player(conn, name, player_key)["username"]  # as stored, whatever capitals were typed
        quiz = conn.execute(QUIZ_SELECT + " WHERE q.id=?", (quiz_id,)).fetchone()
        if not quiz:
            raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
        if not quiz_out(quiz)["retryable"]:
            raise ApiError(409, "QUIZ_NOT_RETRYABLE", "This quiz isn't waiting for a retry.",
                           {"status": quiz["status"], "failure_code": quiz["failure_code"]})
        last_fail = conn.execute("SELECT COALESCE(MAX(id), 0) FROM notifications WHERE quiz_id=? "
                                 "AND type='quiz_failed'", (quiz_id,)).fetchone()[0]
        already = conn.execute("SELECT 1 FROM notifications WHERE quiz_id=? AND type='retry_requested' "
                               "AND username=? COLLATE NOCASE AND id>?", (quiz_id, name, last_fail)).fetchone()
        if not already:
            db.notify(conn, quiz_id, "retry_requested", name, {"username": name})
    return JSONResponse({"requested": True, "already": bool(already)}, status_code=200 if already else 201)


def line_mood(lines: dict, text: str) -> Optional[str]:
    """The tone for one of the quizmaster's own lines, or None if it isn't one."""
    if text == lines["intro"]:
        return "neutral"
    if text in lines["correct_reactions"]:
        return "happy"
    if text in lines["incorrect_reactions"]:
        return "sad"
    tier = next((t for t, v in lines["verdicts"].items() if v == text), None)
    return None if tier is None else "sad" if tier == "low" else "happy"


@api.post("/attempts/{attempt_id}/speech")
def quizmaster_speech(attempt_id: str, body: SpeechIn, request: Request, conn=Depends(get_db),
                      token: Optional[str] = Token):
    """MP3 of one line by this attempt's quizmaster. Needs the attempt's token, so only people
    actually playing can use it, and only the quiz's own lines for that quizmaster (they never
    contain answers), so it can't synthesize arbitrary text on our budget. The server picks the
    tone, so each line is paid for once. 204 = no voice right now; the UI uses the browser voice."""
    st = request.app.state
    st.limiter.hit(f"speech:{client_ip(request)}", *st.settings.speech_rate, "speech")
    a = load_attempt(conn, attempt_id, token)
    if body.reply_id is not None and not st.settings.xai_chat_voice:
        return Response(status_code=204)  # chat replies use the free browser voice unless XAI_CHAT_VOICE=1
    if body.reply_id is not None:  # a chat reply the server itself wrote for this attempt
        row = conn.execute("SELECT reply FROM chat_messages WHERE id=? AND attempt_id=? AND kind!='pending' "
                           "AND reply!=''", (body.reply_id, attempt_id)).fetchone()
        text, mood = (row["reply"], "neutral") if row else ("", None)
    else:
        text = (body.text or "").strip()
        mood = line_mood(persona_lines(conn, a["quiz_id"], a["quizmaster_id"]), text) if text else None
    if mood is None:
        raise ApiError(422, "VALIDATION_ERROR", "Only this quizmaster's own lines can be spoken.",
                       {"fields": [{"field": "text", "issue": "not a quizmaster line for this quiz"}]})
    ai = worker.ai
    if ai is None or not hasattr(ai, "speak"):
        return Response(status_code=204)
    try:
        audio = ai.speak(a["quiz_id"], a["quizmaster_id"], text, mood)
    except ai.VoiceUnavailable:
        return Response(status_code=204)
    return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


@api.post("/attempts/{attempt_id}/chat", response_model=ChatOut)
def quizmaster_chat(attempt_id: str, body: ChatIn, request: Request, conn=Depends(get_db),
                    token: Optional[str] = Token):
    """Ask the quizmaster about the document once the quiz is finished (before, it would be a way
    to get answers). Answers come only from the document; with nothing matching there is no AI
    call. Capped per attempt, per IP and overall, and paid through the same budget guard."""
    st = request.app.state
    s: Settings = st.settings
    a = load_attempt(conn, attempt_id, token)
    if not a["finished_at"]:
        raise ApiError(409, "ATTEMPT_NOT_FINISHED", "The quizmaster takes questions once the quiz is finished.")
    message = body.message.strip()
    if not message:
        raise ApiError(422, "VALIDATION_ERROR", "Ask something.", {"fields": [{"field": "message", "issue": "empty"}]})
    ai = require_ai()
    lines = ai.CHAT_LINES.get(a["quizmaster_id"], ai.CHAT_LINES["deadpan"])
    question = None
    if body.question_id:
        q = load_question(conn, a, body.question_id)
        opts = json.loads(q["options"])
        ans = conn.execute("SELECT selected_index FROM answers WHERE attempt_id=? AND question_id=?",
                           (attempt_id, q["id"])).fetchone()
        question = {"number": q["number"], "text": q["text"], "correct": opts[q["correct_index"]],
                    "chosen": opts[ans["selected_index"]] if ans else None, "quote": q["source_quote"]}
    quiz = conn.execute("SELECT stored_path, source_type FROM quizzes WHERE id=?", (a["quiz_id"],)).fetchone()
    results = []  # the attempt is finished, so its own answers may be shown to the quizmaster
    for q in conn.execute("SELECT q.*, a.selected_index AS chosen_index, a.correct AS was_correct FROM questions q "
                          "JOIN attempt_questions aq ON aq.question_id=q.id "
                          "LEFT JOIN answers a ON a.attempt_id=aq.attempt_id AND a.question_id=q.id "
                          "WHERE aq.attempt_id=? ORDER BY q.number", (attempt_id,)):
        opts = json.loads(q["options"])
        results.append({"number": q["number"], "text": q["text"],
                        "chosen": None if q["chosen_index"] is None else opts[q["chosen_index"]],
                        "correct": opts[q["correct_index"]], "is_correct": bool(q["was_correct"]),
                        "location": json.loads(q["source_location"]), "quote": q["source_quote"]})
    cap_sql = "SELECT COALESCE(SUM(counted), 0) FROM chat_messages WHERE attempt_id=?"
    with db.tx(conn):  # check + reserve in one write transaction: concurrent requests can't all see room
        if conn.execute(cap_sql, (attempt_id,)).fetchone()[0] >= s.chat_per_attempt:
            raise ApiError(429, "RATE_LIMITED", "No more questions for this attempt.",
                           {"limit": "chat_attempt", "reply": lines["limit"]})
        row_id = conn.execute("INSERT INTO chat_messages (attempt_id, reply, kind, created_at, counted) "
                              "VALUES (?, '', 'pending', ?, 1)", (attempt_id, db.now())).lastrowid
    try:
        st.limiter.hit_many((f"chat:{client_ip(request)}", *s.chat_rate, "chat"),
                            ("chat_all", *s.chat_global_rate, "chat_global"))
    except BaseException:  # refused before any AI call: give the slot back
        conn.execute("DELETE FROM chat_messages WHERE id=?", (row_id,))
        raise
    unavailable = {"reply": lines["unavailable"], "kind": "unavailable", "sources": []}
    try:
        try:
            out = ai.chat_reply(a["quiz_id"], a["quizmaster_id"], quiz["stored_path"], quiz["source_type"],
                                message, question, results=results)
            counted = int(out["kind"] == "answer" or bool(out.get("paid", False)))
        except ai.BudgetExhausted:  # refused before any call was made
            out, counted = unavailable, 0
        except ai.QuizGenerationError:  # the provider may have billed it (or the reply was rejected): counts
            out, counted = unavailable, 1
        except OSError:  # file gone
            out, counted = unavailable, 0
    except BaseException:
        conn.execute("UPDATE chat_messages SET reply=?, kind='unavailable', counted=0 WHERE id=?",
                     (lines["unavailable"], row_id))
        raise
    with db.tx(conn):
        conn.execute("UPDATE chat_messages SET reply=?, kind=?, counted=? WHERE id=?",
                     (out["reply"], out["kind"], counted, row_id))
        used = conn.execute(cap_sql, (attempt_id,)).fetchone()[0]
    return {**{k: v for k, v in out.items() if k != "paid"}, "reply_id": row_id,
            "remaining": max(0, s.chat_per_attempt - used)}


@api.get("/events")
async def live_events(request: Request):
    """Server-sent events: tells the browser within half a second when the library or the leaderboards
    changed, so every open page updates instantly. Carries no data; the page re-reads what it shows."""
    st = request.app.state
    ip = client_ip(request)
    if not st.streams.acquire(ip):
        raise ApiError(429, "RATE_LIMITED", "Too many live connections from this address.", {"limit": "events"})

    async def stream():
        try:
            last, quiet = events.snapshot(), 0
            yield "retry: 3000\n: connected\n\n"  # the browser reconnects after 3 s if the stream drops
            while not await request.is_disconnected():
                await asyncio.sleep(0.5)
                now = events.snapshot()
                changed = [c for c in now if now[c] != last[c]]
                last = now
                if changed:
                    quiet = 0
                    yield "".join(f"event: {c}\ndata: {now[c]}\n\n" for c in changed)
                elif (quiet := quiet + 1) >= 30:  # a comment every 15 s keeps proxies from closing the stream
                    quiet = 0
                    yield ": ping\n\n"
        finally:
            st.streams.release(ip)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api.post("/notifications/query", response_model=NotificationsOut)
def query_notifications(body: NotificationsIn, request: Request, conn=Depends(get_db)):
    request.app.state.limiter.hit(f"notif:{client_ip(request)}", *request.app.state.settings.notifications_rate,
                                  "notifications")
    ids = []
    for p in body.quizzes:  # every pair is compared, in constant time; bad pairs just drop out
        row = conn.execute("SELECT edit_key_hash FROM quizzes WHERE id=?", (p.quiz_id,)).fetchone()
        if key_matches(row["edit_key_hash"] if row else None, p.edit_key) and p.quiz_id not in ids:
            ids.append(p.quiz_id)
    rows = conn.execute(
        "SELECT n.*, q.title AS quiz_title FROM notifications n JOIN quizzes q ON q.id=n.quiz_id "
        f"WHERE n.quiz_id IN ({','.join('?' * len(ids))}) AND n.id>? ORDER BY n.id DESC LIMIT 100",
        (*ids, body.since_id or 0)).fetchall() if ids else []
    return {"notifications": [{**{k: r[k] for k in ("id", "quiz_id", "quiz_title", "type", "username", "created_at")},
                               "data": json.loads(r["data"])} for r in rows],
            "latest_id": rows[0]["id"] if rows else (body.since_id or 0)}


@api.post("/quizzes/{quiz_id}/questions/{question_id}/regenerate", response_model=QuestionFull)
def regenerate_question(quiz_id: str, question_id: str, request: Request, conn=Depends(get_db),
                        key: Optional[str] = EditKey):
    st = request.app.state
    quiz = require_owner(conn, quiz_id, key)
    require_ready(quiz)
    ai = require_ai()
    with editing(request, conn, quiz_id):
        current_question(conn, quiz_id, question_id)
        ip = client_ip(request)
        reserve_slot(st.gen, ip)  # shares the generation cap with uploads and whole regenerations
        try:
            st.limiter.hit_many(*regen_limits(st.settings, quiz_id, ip), ai_job_limit(st.settings))
            cur = current_questions(conn, quiz_id)
            avoid = [r["text"] for r in cur] + [r["source_quote"] for r in cur]
            try:
                new = ai.regenerate_question(quiz_id, quiz["stored_path"], quiz["source_type"], avoid,
                                             filename=quiz["source_filename"])
            except ai.BudgetExhausted:
                raise budget_exhausted(ai)
            except ai.QuizGenerationError as e:
                if getattr(e, "failure_code", None) == "no_unused_content":
                    raise ApiError(409, "NO_UNUSED_CONTENT", "No unused passages left in the document.")
                raise ApiError(503, "AI_UNAVAILABLE", "Couldn't make a new question right now. Try again.")
        finally:
            st.gen.release(ip)
        return swap_question(conn, quiz_id, question_id, new)


ISSUES = {"quote_not_found", "bad_options", "bad_correct_index", "hint_reveals_answer", "bad_hints",
          "empty_text", "too_long", "duplicate_question"}


@api.patch("/quizzes/{quiz_id}/questions/{question_id}", response_model=QuestionFull)
def edit_question(quiz_id: str, question_id: str, body: QuestionPatch, request: Request,
                  conn=Depends(get_db), key: Optional[str] = EditKey):
    quiz = require_owner(conn, quiz_id, key)
    require_ready(quiz)
    ai = require_ai()
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise ApiError(422, "VALIDATION_ERROR", "Send at least one field to change.",
                       {"fields": [{"field": "body", "issue": "empty"}]})
    with editing(request, conn, quiz_id):
        old = current_question(conn, quiz_id, question_id)
        cur = full_question(conn, old)
        merged = {"text": cur["text"], "options": cur["options"], "correct_index": cur["correct_index"],
                  "source_quote": cur["source_quote"], "hints": [h["text"] for h in cur["hints"]]} | changes
        if all(merged[k] == v for k, v in (("text", cur["text"]), ("options", cur["options"]),
                                           ("correct_index", cur["correct_index"]),
                                           ("source_quote", cur["source_quote"]),
                                           ("hints", [h["text"] for h in cur["hints"]]))):
            return cur  # nothing really changed: no new row, no churn
        try:
            others = [{"text": r["text"], "source_quote": r["source_quote"]}
                      for r in current_questions(conn, quiz_id) if r["id"] != question_id]
            new = ai.validate_edit(quiz["stored_path"], quiz["source_type"], merged, others=others)
        except ai.InvalidQuestion as e:
            issues = [c for c in e.codes if c in ISSUES] or ["bad_options"]
            raise ApiError(422, "INVALID_QUESTION", "That edit isn't valid.", {"issues": issues})
        return swap_question(conn, quiz_id, question_id, new)


@api.get("/quizzes/{quiz_id}/stats")
def quiz_stats(quiz_id: str, conn=Depends(get_db), key: Optional[str] = EditKey):
    quiz = require_owner(conn, quiz_id, key)
    rows = [r for r in attempt_rows(conn, " WHERE a.quiz_id=?", (quiz_id,)) if r["answered"] or r["finished_at"]]
    n = len(rows)
    per_q = {r["id"]: r for r in conn.execute(
        "SELECT q.id, "
        "(SELECT COUNT(*) FROM answers WHERE question_id=q.id) AS answered, "
        "(SELECT COUNT(*) FROM answers WHERE question_id=q.id AND correct=1) AS right, "
        "(SELECT COUNT(*) FROM hint_uses WHERE question_id=q.id) AS hints_used "
        "FROM questions q WHERE q.quiz_id=? AND q.superseded=0", (quiz_id,))}
    questions = []
    for q in current_questions(conn, quiz_id):
        m = per_q[q["id"]]
        questions.append({"id": q["id"], "number": q["number"], "text": q["text"], "answered": m["answered"],
                          "percent_correct": round(100 * m["right"] / m["answered"], 1) if m["answered"] else None,
                          "hints_used": m["hints_used"]})
    cost = {"total_usd": 0, "make_usd": 0, "edit_usd": 0}
    if worker.ai is not None:
        try:
            c = worker.ai.quiz_cost(quiz_id)
            cost = {"total_usd": c.get("total_usd", 0), "make_usd": c.get("make", {}).get("total_usd", 0),
                    "edit_usd": c.get("edit", {}).get("total_usd", 0)}
        except Exception:
            log.exception("quiz_cost failed for stats")
    hints = sum(r["hints_used"] for r in rows)
    pct = [100 * r["correct"] / r["total"] for r in rows if r["total"]]
    return {
        "quiz_id": quiz_id, "version": quiz["version"], "attempts": n,
        "finished_attempts": sum(1 for r in rows if r["finished_at"]),
        "unique_players": len({r["player_id"] for r in rows}),
        "avg_correct": round(sum(r["correct"] for r in rows) / n, 2) if n else None,
        "avg_percent": round(sum(pct) / len(pct), 1) if pct else None,
        "hints": {"total_used": hints, "avg_per_attempt": round(hints / n, 2) if n else None},
        "questions": questions, "cost": cost,
    }


# ---------------------------------------------------------------- app

class UploadBodyLimit:
    """ASGI wrapper: stops reading an upload body once it passes the cap, so an
    oversized (or chunked, length-less) upload is never spooled to disk in full."""

    def __init__(self, app, max_bytes: int, max_mb: float):
        self.app, self.max_bytes, self.max_mb = app, max_bytes, max_mb

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != "/api/quizzes":
            return await self.app(scope, receive, send)
        seen = 0

        async def limited():
            nonlocal seen
            msg = await receive()
            seen += len(msg.get("body", b""))
            if seen > self.max_bytes:
                raise too_large(self.max_mb)
            return msg

        await self.app(scope, limited, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s: Settings = app.state.settings
    os.makedirs(os.path.dirname(os.path.abspath(s.db_path)), exist_ok=True)
    os.makedirs(s.upload_dir, exist_ok=True)
    db.init_db(s.db_path, s.hints_per_quiz)  # schema + mark interrupted quizzes failed
    try:
        n = seed.seed_if_empty(s.db_path, s.seed_file)  # base quizzes on a fresh install only
        if n:
            log.info("seeded %d base quiz(zes) from %s", n, s.seed_file)
    except Exception:
        log.exception("seeding failed; starting with an empty library")
    if worker.ai is not None:
        try:
            worker.ai.init(s.db_path)
        except Exception:
            log.exception("app.ai init failed; generation disabled")
            worker.ai = None
    app.state.gen = worker.Generator(s.db_path, s.max_concurrent_generations, s.generation_queue_max,
                                     s.generations_per_ip, lambda ip, free: _refund_failed(app.state, ip, free))
    yield
    app.state.gen.shutdown()


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    s = settings or load_settings()
    app = FastAPI(title="The Quizmaster", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s
    app.state.limiter = RateLimiter()
    app.state.streams = events.Connections(s.events_per_ip)
    app.state.edit_lock = threading.Lock()
    app.state.edit_busy = set()  # quiz ids with a question edit in flight
    app.include_router(api)

    @app.exception_handler(ApiError)
    async def _api_error(_, e: ApiError):
        return _err(e.status, e.code, e.message, e.details, e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(req, e: RequestValidationError):
        if req.method == "PATCH" and any(err["type"] == "string_too_long" and err["loc"][-1] in ("text", "source_quote")
                                         for err in e.errors()):
            return _err(422, "INVALID_QUESTION", "That edit isn't valid.", {"issues": ["too_long"]})
        fields = [{"field": ".".join(str(p) for p in err["loc"] if p not in ("body", "query", "path", "header"))
                   or "body", "issue": err["msg"]} for err in e.errors()]
        return _err(422, "VALIDATION_ERROR", "Invalid request.", {"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def _http(_, e: StarletteHTTPException):
        if e.status_code == 404:
            return _err(404, "NOT_FOUND", "Not found.")
        if e.status_code == 405:
            return _err(405, "METHOD_NOT_ALLOWED", "Method not allowed.")
        return _err(e.status_code, "BAD_REQUEST", "Malformed request.")

    @app.exception_handler(Exception)
    async def _unhandled(_, e: Exception):
        log.error("unhandled error: %s", type(e).__name__, exc_info=e)
        return _err(500, "INTERNAL_ERROR", "Something went wrong.")

    app.add_middleware(UploadBodyLimit, max_bytes=s.upload_max_bytes + MULTIPART_SLACK, max_mb=s.upload_max_mb)
    app.add_middleware(events.ChangeNotifier)
    return app
