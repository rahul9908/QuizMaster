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
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import db, worker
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
    ponytail: per-process memory, resets on restart; move to the DB if we ever run >1 worker."""

    def __init__(self):
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int, name: str) -> None:
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                wait = max(1, math.ceil(q[0] + window - now))
                raise ApiError(429, "RATE_LIMITED", "Too many requests. Try again later.",
                               {"limit": name}, retry_after=wait)
            q.append(now)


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

USERNAME_RE = re.compile(r"[a-z0-9_-]+")


def normalize_username(raw: str) -> str:
    name = unicodedata.normalize("NFKC", raw).strip().casefold()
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
    q = conn.execute("SELECT * FROM questions WHERE id=? AND quiz_id=?",
                     (question_id, attempt["quiz_id"])).fetchone()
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


QUIZ_SELECT = ("SELECT q.*, CASE WHEN q.status='ready' THEN "
               "(SELECT COUNT(*) FROM questions WHERE quiz_id=q.id) ELSE 0 END AS question_count "
               "FROM quizzes q")


def quiz_out(row) -> dict:
    return {k: row[k] for k in ("id", "title", "source_filename", "source_type", "status",
                                "failure_code", "failure_reason", "question_count", "ai_mode",
                                "created_at")} | {
        "location_type": "page" if row["source_type"] == "pdf" else "lines"}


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


def display_name(filename: str, ext: str) -> str:
    base = re.split(r"[\\/]", unicodedata.normalize("NFKC", filename))[-1]
    return re.sub(r"[^\w .()-]", "_", base).strip()[:100] or f"document.{ext}"


# ---------------------------------------------------------------- models

class HealthOut(BaseModel):
    status: str
    ai_mode: str
    generation_available: bool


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


class PlayerAttempt(BaseModel):
    attempt_id: str
    counts_for_leaderboard: bool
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
    created_at: str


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
    verdict: str
    finished_at: str


class LeaderEntry(BaseModel):
    rank: int
    username: str
    total_correct: int
    quizzes_played: int


class LeaderboardOut(BaseModel):
    entries: list[LeaderEntry]


# ---------------------------------------------------------------- routes

api = APIRouter(prefix="/api")
Token = Header(default=None, alias="X-Attempt-Token")


@api.get("/health", response_model=HealthOut)
def health():
    ai = worker.ai
    if ai is None:
        return {"status": "ok", "ai_mode": "stub", "generation_available": False}
    return {"status": "ok", "ai_mode": ai.ai_mode(), "generation_available": bool(ai.generation_available())}


@api.get("/quizmasters", response_model=QuizmastersOut)
def quizmasters():
    ai = require_ai()
    return {"quizmasters": ai.PERSONAS, "default": ai.DEFAULT_PERSONA}


@api.post("/players", response_model=PlayerOut, status_code=201)
def create_player(body: PlayerIn, request: Request, conn=Depends(get_db)):
    name = normalize_username(body.username)
    row = conn.execute("SELECT username, created_at FROM players WHERE username=?", (name,)).fetchone()
    if row:
        return JSONResponse(dict(row), status_code=200)
    s: Settings = request.app.state.settings
    request.app.state.limiter.hit(f"player:{client_ip(request)}", *s.player_create_rate, "players")
    conn.execute("INSERT OR IGNORE INTO players (username, created_at) VALUES (?, ?)", (name, db.now()))
    row = conn.execute("SELECT username, created_at FROM players WHERE username=?", (name,)).fetchone()
    return dict(row)


# Attempts from the quiz uploader's own IP (who has seen the source) don't count.
COUNTS = "(q.uploader_ip IS NULL OR q.uploader_ip <> a.client_ip)"


@api.get("/players/{username}", response_model=PlayerDetail)
def get_player(username: str, conn=Depends(get_db)):
    name = normalize_username(username)
    player = conn.execute("SELECT id, username FROM players WHERE username=?", (name,)).fetchone()
    if not player:
        raise ApiError(404, "PLAYER_NOT_FOUND", "No player with that username.")
    rows = conn.execute(
        "SELECT a.id AS attempt_id, a.quiz_id, q.title AS quiz_title, a.started_at, a.finished_at, "
        "(SELECT COUNT(*) FROM answers WHERE attempt_id=a.id AND correct=1) AS correct, "
        "(SELECT COUNT(*) FROM questions WHERE quiz_id=a.quiz_id) AS total, "
        "(SELECT COUNT(*) FROM hint_uses WHERE attempt_id=a.id) AS hints_used, "
        f"{COUNTS} AS counts_for_leaderboard "
        "FROM attempts a JOIN quizzes q ON q.id=a.quiz_id WHERE a.player_id=? "
        "ORDER BY a.started_at DESC", (player["id"],)).fetchall()
    attempts = [{**dict(r), "finished": r["finished_at"] is not None,
                 "counts_for_leaderboard": bool(r["counts_for_leaderboard"])} for r in rows]
    return {"username": name,
            "total_correct": sum(a["correct"] for a in attempts if a["counts_for_leaderboard"]),
            "quizzes_played": len(attempts), "attempts": attempts}


@api.post("/quizzes", response_model=UploadOut, status_code=202)
async def upload_quiz(request: Request):
    s: Settings = request.app.state.settings
    request.app.state.limiter.hit(f"upload:{client_ip(request)}", *s.upload_rate, "uploads")
    ai = require_ai()
    if ai.ai_mode() == "live" and not ai.generation_available():
        raise ApiError(503, "BUDGET_EXHAUSTED", "The AI budget is used up; no new quizzes can be made.",
                       {"provider": "openrouter"})
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > s.upload_max_bytes + MULTIPART_SLACK:
        raise too_large(s.upload_max_mb)
    ip = client_ip(request)
    try:  # a stalled body must not hold a worker or a queue slot
        async with asyncio.timeout(s.upload_timeout_s):
            upload_name, path, ext = await _receive_upload(request, s)
    except TimeoutError:
        raise ApiError(408, "REQUEST_TIMEOUT", "The upload took too long. Try again.")
    # Queue slot reserved only once the file is fully received and validated.
    gen: worker.Generator = request.app.state.gen
    if not gen.try_reserve():
        with suppress(FileNotFoundError):
            os.remove(path)
        raise ApiError(429, "GENERATION_QUEUE_FULL", "Too many quizzes are being made. Try again shortly.",
                       retry_after=30)
    quiz_id = os.path.basename(path).rsplit(".", 1)[0]
    name = display_name(upload_name, ext)
    try:
        conn = db.connect(s.db_path)
        try:
            conn.execute(
                "INSERT INTO quizzes (id, title, source_filename, source_type, stored_path, status, "
                "ai_mode, created_at, uploader_ip) VALUES (?,?,?,?,?, 'processing', ?, ?, ?)",
                (quiz_id, name, name, ext, path, ai.ai_mode(), db.now(), ip))
        finally:
            conn.close()
        gen.submit(quiz_id, path, ext)
    except BaseException:
        gen.release()
        with suppress(FileNotFoundError):
            os.remove(path)
        raise
    return {"id": quiz_id, "status": "processing"}


async def _receive_upload(request: Request, s: Settings):
    """Receive + validate the file; returns (client filename, stored path, ext). No DB row yet."""
    form = await request.form(max_files=1, max_fields=1)
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        raise ApiError(422, "VALIDATION_ERROR", "Send one file in the 'file' field.",
                       {"fields": [{"field": "file", "issue": "required"}]})
    ext = upload.filename.rsplit(".", 1)[-1].lower() if "." in upload.filename else ""
    if ext not in s.allowed_extensions:
        raise ApiError(415, "FILE_REJECTED", "Only PDF and .txt files are supported.",
                       {"reason": "bad_extension"})
    path = os.path.join(s.upload_dir, f"{new_id('q')}.{ext}")  # server-generated name only
    size = 0
    try:
        with open(path, "wb") as out:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > s.upload_max_bytes:
                    raise too_large(s.upload_max_mb)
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
    return upload.filename, path, ext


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
def start_attempt(quiz_id: str, body: AttemptIn, request: Request, conn=Depends(get_db)):
    s: Settings = request.app.state.settings
    ai = require_ai()
    persona_id = body.quizmaster_id or ai.DEFAULT_PERSONA
    if persona_id not in {p["id"] for p in ai.PERSONAS}:
        raise ApiError(422, "VALIDATION_ERROR", "Unknown quizmaster.",
                       {"fields": [{"field": "quizmaster_id", "issue": "unknown"}]})
    name = normalize_username(body.username)
    ip = client_ip(request)
    token = secrets.token_urlsafe(32)
    attempt_id = new_id("a")
    with db.tx(conn):
        player = conn.execute("SELECT id FROM players WHERE username=?", (name,)).fetchone()
        if not player:
            raise ApiError(404, "PLAYER_NOT_FOUND", "No player with that username.")
        quiz = conn.execute("SELECT status FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
        if not quiz:
            raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
        if quiz["status"] != "ready":
            raise ApiError(409, "QUIZ_NOT_READY", "This quiz can't be played yet.", {"status": quiz["status"]})
        exists = conn.execute("SELECT 1 FROM attempts WHERE player_id=? AND quiz_id=?",
                              (player["id"], quiz_id)).fetchone()
        if exists:
            raise ApiError(409, "ATTEMPT_EXISTS", "You already have an attempt for this quiz.")
        ip_count = conn.execute("SELECT COUNT(*) FROM attempts WHERE quiz_id=? AND client_ip=?",
                                (quiz_id, ip)).fetchone()[0]
        if ip_count >= s.attempts_per_ip_per_quiz:
            # Permanent per quiz; Retry-After is required on 429s, so send a day.
            raise ApiError(429, "RATE_LIMITED", "Too many attempts at this quiz from your network.",
                           {"limit": "attempts"}, retry_after=86400)
        try:
            conn.execute(
                "INSERT INTO attempts (id, player_id, quiz_id, quizmaster_id, token_hash, client_ip, "
                "hints_total, started_at) VALUES (?,?,?,?,?,?,?,?)",
                (attempt_id, player["id"], quiz_id, persona_id, hash_token(token), ip,
                 s.hints_per_quiz, db.now()))
        except sqlite3.IntegrityError:
            raise ApiError(409, "ATTEMPT_EXISTS", "You already have an attempt for this quiz.")
    questions = conn.execute("SELECT * FROM questions WHERE quiz_id=? ORDER BY number", (quiz_id,)).fetchall()
    meta = persona_meta(persona_id)
    return {
        "attempt_id": attempt_id, "attempt_token": token, "quiz_id": quiz_id,
        "quizmaster": {"id": persona_id, "name": meta["name"],
                       "intro": persona_lines(conn, quiz_id, persona_id)["intro"]},
        "hints_total": s.hints_per_quiz, "hints_remaining": s.hints_per_quiz,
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
    for q in conn.execute("SELECT * FROM questions WHERE quiz_id=? ORDER BY number", (a["quiz_id"],)):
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
        "finished": a["finished_at"] is not None,
        "quizmaster": {"id": a["quizmaster_id"], "name": persona_meta(a["quizmaster_id"])["name"],
                       "intro": lines["intro"]},
        "hints_total": a["hints_total"],
        "hints_remaining": a["hints_total"] - hints_used(conn, attempt_id),
        "questions": questions,
    }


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
        total = conn.execute("SELECT COUNT(*) FROM questions WHERE quiz_id=?", (a["quiz_id"],)).fetchone()[0]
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
        conn.execute("UPDATE attempts SET finished_at=? WHERE id=? AND finished_at IS NULL",
                     (finished_at, attempt_id))
    correct = conn.execute("SELECT COUNT(*) FROM answers WHERE attempt_id=? AND correct=1",
                           (attempt_id,)).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM questions WHERE quiz_id=?", (a["quiz_id"],)).fetchone()[0]
    ratio = correct / total if total else 0
    tier = "high" if ratio >= 0.8 else "mid" if ratio >= 0.5 else "low"
    verdict = persona_lines(conn, a["quiz_id"], a["quizmaster_id"])["verdicts"].get(tier, "")
    return {"attempt_id": attempt_id, "quiz_id": a["quiz_id"], "correct": correct, "total": total,
            "hints_used": hints_used(conn, attempt_id), "verdict": verdict, "finished_at": finished_at}


@api.get("/leaderboard", response_model=LeaderboardOut)
def leaderboard(limit: int = Query(50, ge=1, le=100), conn=Depends(get_db)):
    rows = conn.execute(
        "WITH t AS (SELECT p.username, COUNT(a.id) AS quizzes_played, "
        "  SUM((SELECT COUNT(*) FROM answers an WHERE an.attempt_id=a.id AND an.correct=1)) AS total_correct "
        "  FROM players p JOIN attempts a ON a.player_id=p.id JOIN quizzes q ON q.id=a.quiz_id "
        f"  WHERE {COUNTS} GROUP BY p.id) "
        "SELECT RANK() OVER (ORDER BY total_correct DESC, quizzes_played ASC) AS rank, * FROM t "
        "ORDER BY total_correct DESC, quizzes_played ASC, username ASC LIMIT ?", (limit,)).fetchall()
    return {"entries": [dict(r) for r in rows]}


@api.get("/quizzes/{quiz_id}/cost")
def quiz_cost(quiz_id: str, conn=Depends(get_db)):
    if not conn.execute("SELECT 1 FROM quizzes WHERE id=?", (quiz_id,)).fetchone():
        raise ApiError(404, "QUIZ_NOT_FOUND", "Quiz not found.")
    return {"quiz_id": quiz_id, **require_ai().quiz_cost(quiz_id)}


@api.get("/costs")
def costs():
    return require_ai().costs_summary()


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
    db.init_db(s.db_path)  # schema + mark interrupted quizzes failed
    if worker.ai is not None:
        try:
            worker.ai.init(s.db_path)
        except Exception:
            log.exception("app.ai init failed; generation disabled")
            worker.ai = None
    app.state.gen = worker.Generator(s.db_path, s.max_concurrent_generations, s.generation_queue_max)
    yield
    app.state.gen.shutdown()


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    s = settings or load_settings()
    app = FastAPI(title="The Quizmaster", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s
    app.state.limiter = RateLimiter()
    app.include_router(api)

    @app.exception_handler(ApiError)
    async def _api_error(_, e: ApiError):
        return _err(e.status, e.code, e.message, e.details, e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_, e: RequestValidationError):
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
    return app
