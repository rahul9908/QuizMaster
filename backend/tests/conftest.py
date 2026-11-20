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


PERSONAS = [
    {"id": "archivist", "name": "The Archivist", "tagline": "t1"},
    {"id": "quizbeard", "name": "Captain Quizbeard", "tagline": "t2"},
    {"id": "deadpan", "name": "Professor Deadpan", "tagline": "t3"},
]
N_QUESTIONS = 5


def fake_quiz(quiz_id, path, source_type, filename=None):
    qs = [Question(
        text=f"Question {i}?", options=[f"opt{i}{j}" for j in range(4)], correct_index=i % 4,
        source_quote=f"SECRET_QUOTE_{i}", source_location={"type": "lines", "start": i, "end": i + 1},
        hints=[f"SECRET_HINT_{i}_{lvl}" for lvl in (1, 2, 3)]) for i in range(N_QUESTIONS)]
    lines = {p["id"]: PersonaLines(
        intro=f"intro-{p['id']}", correct_reactions=["SECRET_REACT_OK_a", "SECRET_REACT_OK_b"],
        incorrect_reactions=["SECRET_REACT_BAD_a"],
        verdicts={"high": "V_HIGH", "mid": "V_MID", "low": "V_LOW"}) for p in PERSONAS}
    return GeneratedQuiz(title="Fake Quiz", questions=qs, persona_lines=lines)


def make_fake_ai():
    return types.SimpleNamespace(
        init=lambda db_path: None,
        ai_mode=lambda: "stub",
        generation_available=lambda: True,
        PERSONAS=PERSONAS,
        DEFAULT_PERSONA="deadpan",
        generate_quiz=fake_quiz,
        QuizGenerationError=QuizGenerationError,
        BudgetExhausted=BudgetExhausted,
        quiz_cost=lambda qid: {"ai_mode": "stub", "make": {"total_usd": 0, "calls": 0, "by_provider": {}},
                               "play": {"total_usd": 0, "calls": 0, "by_provider": {}}, "total_usd": 0},
        costs_summary=lambda: {"ai_mode": "stub", "providers": [], "quizzes_made": 0, "avg_make_usd": 0},
    )


@pytest.fixture
def fake_ai(monkeypatch):
    fake = make_fake_ai()
    monkeypatch.setattr(worker, "ai", fake)
    return fake


@pytest.fixture
def make_client(tmp_path, monkeypatch, fake_ai):
    """make_client(ENV_VAR=value, ...) -> started TestClient with fresh DB."""
    clients = []

    def _make(**env):
        monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
        monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
        monkeypatch.setenv("TRUSTED_PROXIES", "testclient")
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        c = TestClient(create_app(), raise_server_exceptions=False)
        c.__enter__()
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def upload_txt(c, name="notes.txt", data=b"Some plain text.\nMore text.\n", ip=None):
    headers = {"X-Forwarded-For": ip} if ip else {}
    return c.post("/api/quizzes", files={"file": (name, data, "text/plain")}, headers=headers)


def wait_quiz(c, quiz_id, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        q = c.get(f"/api/quizzes/{quiz_id}").json()
        if q["status"] != "processing":
            return q
        time.sleep(0.02)
    raise AssertionError("quiz still processing")


def ready_quiz(c):
    r = upload_txt(c)
    assert r.status_code == 202, r.text
    q = wait_quiz(c, r.json()["id"])
    assert q["status"] == "ready", q
    return q["id"]


def start(c, quiz_id, username, ip=None, **body):
    headers = {"X-Forwarded-For": ip} if ip else {}
    assert c.post("/api/players", json={"username": username}, headers=headers).status_code in (200, 201)
    return c.post(f"/api/quizzes/{quiz_id}/attempts", json={"username": username, **body}, headers=headers)


def tok(start_body):
    return {"X-Attempt-Token": start_body["attempt_token"]}
