"""Fake app.ai (the real module is never used in these tests) + client factory."""
import time
import types
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from app import worker
from app.main import create_app


@dataclass
class Question:
    text: str
    options: list
    correct_index: int
    source_quote: str
    source_location: dict
    hints: list


@dataclass
class PersonaLines:
    intro: str
    correct_reactions: list
    incorrect_reactions: list
    verdicts: dict


@dataclass
class GeneratedQuiz:
    title: str
    questions: list
    persona_lines: dict = field(default_factory=dict)


class QuizGenerationError(Exception):
    def __init__(self, failure_code, reason):
        super().__init__(reason)
        self.failure_code, self.reason = failure_code, reason


class BudgetExhausted(Exception):
    pass


class InvalidQuestion(ValueError):
    def __init__(self, codes):
        super().__init__(",".join(codes))
        self.codes = codes


PERSONAS = [
    {"id": "archivist", "name": "The Archivist", "tagline": "t1"},
    {"id": "quizbeard", "name": "Captain Quizbeard", "tagline": "t2"},
    {"id": "deadpan", "name": "Professor Deadpan", "tagline": "t3"},
]
N_QUESTIONS = 5


def fake_quiz(quiz_id, path, source_type, filename=None, **kw):
    qs = [Question(
        text=f"Question {i}?", options=[f"opt{i}{j}" for j in range(4)], correct_index=i % 4,
        source_quote=f"SECRET_QUOTE_{i}", source_location={"type": "lines", "start": i, "end": i + 1},
        hints=[f"SECRET_HINT_{i}_{lvl}" for lvl in (1, 2, 3)]) for i in range(N_QUESTIONS)]
    lines = {p["id"]: PersonaLines(
        intro=f"intro-{p['id']}", correct_reactions=["SECRET_REACT_OK_a", "SECRET_REACT_OK_b"],
        incorrect_reactions=["SECRET_REACT_BAD_a"],
        verdicts={"high": "V_HIGH", "mid": "V_MID", "low": "V_LOW"}) for p in PERSONAS}
    return GeneratedQuiz(title="Fake Quiz", questions=qs, persona_lines=lines)


_counter = iter(range(1000, 10**6))


def fake_regenerate_question(quiz_id, path, source_type, avoid, filename=None, **kw):
    i = next(_counter)
    return Question(text=f"Regenerated {i}?", options=[f"r{i}{j}" for j in range(4)], correct_index=2,
                    source_quote=f"SECRET_QUOTE_R{i}", source_location={"type": "lines", "start": 1, "end": 1},
                    hints=[f"SECRET_HINT_R{i}_{lvl}" for lvl in (1, 2, 3)])


def fake_validate_edit(path, source_type, q, **kw):
    codes = []
    if any(o["text"] == q["text"] for o in kw.get("others", [])):
        codes.append("duplicate_question")
    if q["source_quote"] not in open(path, encoding="utf-8").read():
        codes.append("quote_not_found")
    if len(set(q["options"])) != 4:
        codes.append("bad_options")
    if codes:
        raise InvalidQuestion(codes)
    return Question(text=q["text"], options=q["options"], correct_index=q["correct_index"],
                    source_quote=q["source_quote"], source_location={"type": "lines", "start": 1, "end": 1},
                    hints=q["hints"])


def make_fake_ai():
    return types.SimpleNamespace(
        init=lambda db_path: None,
        ai_mode=lambda: "stub",
        generation_available=lambda: True,
        PERSONAS=PERSONAS,
        DEFAULT_PERSONA="deadpan",
        generate_quiz=fake_quiz,
        regenerate_question=fake_regenerate_question,
        validate_edit=fake_validate_edit,
        InvalidQuestion=InvalidQuestion,
        QuizGenerationError=QuizGenerationError,
        BudgetExhausted=BudgetExhausted,
        quiz_cost=lambda qid: {"ai_mode": "stub", "make": {"total_usd": 0, "calls": 0, "by_provider": {}},
                               "edit": {"total_usd": 0, "calls": 0, "by_provider": {}},
                               "play": {"total_usd": 0, "calls": 0, "by_provider": {}}, "total_usd": 0},
        costs_summary=lambda: {"ai_mode": "stub", "providers": [], "quizzes_made": 0, "avg_make_usd": 0},
    )



# The container gets the user's .env (keys, budgets, limits). Tests must not depend on it.
_APP_ENV = ("OPENROUTER_", "XAI_", "AI_", "UPLOAD_", "PLAYER_", "ATTEMPT_", "REGENERATIONS_", "RETRY_", "NOTIFICATIONS_",
            "SPEECH_", "CHAT_", "MAX_", "GENERATION", "HINTS_", "MIN_DOC_", "PERSONA_", "ALLOWED_", "TEXT_FALLBACK", "TTS_", "SEED_")


@pytest.fixture(autouse=True)
def _clean_app_env(monkeypatch):
    import os
    for k in list(os.environ):
        if k.startswith(_APP_ENV):
            monkeypatch.delenv(k, raising=False)


@pytest.fixture
def fake_ai(monkeypatch):
    fake = make_fake_ai()
    monkeypatch.setattr(worker, "ai", fake)
    return fake



def _remember_player_keys(c):
    """Act like the browser: keep each username's key when the server hands it out, send it back on requests
    made as that name (sign in, start an attempt, ask the owner to retry). Tests that want to act as someone
    else pass their own X-Player-Key header."""
    import json
    keys = {}

    def add_key(req):
        if req.method != "POST" or "x-player-key" in req.headers:
            return
        p = req.url.path
        if p == "/api/players" or p.endswith(("/attempts", "/retry-requests")):
            try:
                name = json.loads(req.content or b"{}").get("username")
            except (ValueError, AttributeError):
                return
            if isinstance(name, str) and name.strip().lower() in keys:
                req.headers["X-Player-Key"] = keys[name.strip().lower()]

    def save_key(resp):
        if resp.request.url.path == "/api/players" and resp.status_code in (200, 201):
            resp.read()
            d = resp.json()
            if d.get("player_key"):
                keys[d["username"].lower()] = d["player_key"]

    c.event_hooks = {"request": [add_key], "response": [save_key]}
    c.player_keys = keys

@pytest.fixture
def make_client(tmp_path, monkeypatch, fake_ai):
    """make_client(ENV_VAR=value, ...) -> started TestClient with fresh DB."""
    clients = []

    def _make(**env):
        monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
        monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
        monkeypatch.setenv("TRUSTED_PROXIES", "testclient")
        monkeypatch.setenv("SEED_FILE", "")  # the shipped base quizzes would show up in every test
        monkeypatch.setenv("GENERATIONS_PER_IP", "2")  # most tests queue two uploads; the limit itself is tested on its own
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        c = TestClient(create_app(), raise_server_exceptions=False)
        c.__enter__()
        _remember_player_keys(c)
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


_uploads = iter(range(10**6))


def upload_txt(c, name="notes.txt", data=None, ip=None):
    # Each default upload is a different document; an identical file is refused as a duplicate.
    data = data if data is not None else f"Some plain text.\nMore text.\n{next(_uploads)}\n".encode()
    headers = {"X-Forwarded-For": ip} if ip else {}
    c.post("/api/players", json={"username": "uploader"}, headers=headers)  # uploads need a signed-in name
    headers = {**headers, "X-Player-Key": c.player_keys.get("uploader", "")}
    return c.post("/api/quizzes", data={"username": "uploader"}, files={"file": (name, data, "text/plain")}, headers=headers)


def wait_quiz(c, quiz_id, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        q = c.get(f"/api/quizzes/{quiz_id}").json()
        if q["status"] != "processing":
            return q
        time.sleep(0.02)
    raise AssertionError("quiz still processing")


DOC = b"Some plain text.\nMore text.\n" + b"".join(b"SECRET_QUOTE_%d\n" % i for i in range(5))


def ready_quiz(c, data=DOC):
    r = upload_txt(c, data=data + str(next(_uploads)).encode())  # a distinct document each time
    assert r.status_code == 202, r.text
    q = wait_quiz(c, r.json()["id"])
    assert q["status"] == "ready", q
    c.last_edit_key = r.json()["edit_key"]
    return q["id"]


def owner(c):
    return {"X-Edit-Key": c.last_edit_key}


def start(c, quiz_id, username, ip=None, key=None, **body):
    headers = {"X-Forwarded-For": ip} if ip else {}
    assert c.post("/api/players", json={"username": username}, headers=headers).status_code in (200, 201)
    if key:
        headers["X-Edit-Key"] = key
    return c.post(f"/api/quizzes/{quiz_id}/attempts", json={"username": username, **body}, headers=headers)


def tok(start_body):
    return {"X-Attempt-Token": start_body["attempt_token"]}
