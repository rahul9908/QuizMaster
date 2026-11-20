import json

import httpx
import pytest

from app import ai
from app.ai import llm

SENTENCES = [
    "Mitochondria generate most of the chemical energy needed to power the cell.",
    "The nucleus stores the genetic material of the organism inside a double membrane.",
    "Ribosomes assemble proteins by reading instructions carried on messenger molecules.",
    "Chloroplasts capture sunlight and convert it into sugar through photosynthesis.",
    "The plasma membrane controls which substances enter and leave the cell.",
    "Lysosomes contain digestive enzymes that break down worn out components.",
    "The cytoskeleton gives the cell its shape and helps organelles move around.",
    "Vacuoles in plant cells store water and keep the plant upright and firm.",
    "The Golgi apparatus packages proteins into vesicles for delivery elsewhere.",
    "Centrioles help organize the spindle fibers during animal cell division.",
]


def make_pdf(pages: list[str], extra: str = "") -> bytes:
    """Minimal valid PDF, one Helvetica text stream per page (lines split on \\n)."""
    n = len(pages)
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>".encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        ops = ["BT /F1 10 Tf 40 760 Td 14 TL"]
        for ln in text.split("\n"):
            ops.append("(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*")
        ops.append("ET")
        if extra:
            ops.append(extra)
        stream = "\n".join(ops).encode("latin-1")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >>"
                    f" /Contents {5 + 2 * i} 0 R >>".encode())
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out



# The container gets the user's .env (keys, budgets, limits). Tests must not depend on it.
_APP_ENV = ("OPENROUTER_", "XAI_", "AI_", "UPLOAD_", "PLAYER_", "ATTEMPT_", "REGENERATIONS_", "RETRY_", "NOTIFICATIONS_",
            "SPEECH_", "CHAT_", "MAX_", "GENERATION", "HINTS_", "MIN_DOC_", "PERSONA_", "ALLOWED_", "TEXT_FALLBACK", "TTS_")


@pytest.fixture(autouse=True)
def _clean_app_env(monkeypatch):
    import os
    for k in list(os.environ):
        if k.startswith(_APP_ENV):
            monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    for k in ("OPENROUTER_API_KEY", "AI_MODE", "OPENROUTER_MODEL", "OPENROUTER_BUDGET_USD", "MAX_PDF_PAGES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_RETRY_BACKOFF_S", "0")
    monkeypatch.setenv("AI_DAILY_BUDGET_SHARE", "1")  # daily cap off unless a test turns it on
    monkeypatch.setenv("PERSONA_LINES", "ai")  # most tests cover model-written lines; fixed mode has its own test
    llm._price_cache.clear()
    # Any accidental real network call fails loudly.
    monkeypatch.setattr(llm, "TRANSPORT", httpx.MockTransport(lambda r: pytest.fail(f"unexpected HTTP {r.url}")))
    ai.init(str(tmp_path / "test.db"))
    yield


@pytest.fixture
def write(tmp_path):
    def _w(name, data):
        p = tmp_path / name
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return str(p)
    return _w


def good_question(quote: str, answer: str, i: int) -> dict:
    return {"question": f"Question {i}: what does the document say about this topic?",
            "options": [answer, f"Wrong A{i}", f"Wrong B{i}", f"Wrong C{i}"], "correct_index": 0,
            "source_quote": quote, "hints": ["Think broadly.", "Narrow it down.", "Look closely at the cited page."]}


def persona_block() -> dict:
    p = {"intro": "Welcome to the cell biology quiz.", "correct_reactions": [f"Nice {i}" for i in range(5)],
         "incorrect_reactions": [f"Nope {i}" for i in range(5)], "verdict_high": "Great.", "verdict_mid": "Okay.",
         "verdict_low": "Read again."}
    return {"archivist": p, "quizbeard": p, "deadpan": p}


def model_reply(questions: list[dict], title="Cells") -> str:
    return json.dumps({"title": title, "questions": questions, "persona_lines": persona_block()})


class FakeOpenRouter:
    """httpx.MockTransport for OpenRouter. `replies` is a list of (status, content|None, cost) or exceptions."""

    def __init__(self, replies, key_remaining=None, price=("0.0000001", "0.0000005")):
        self.replies = list(replies)
        self.key_remaining = key_remaining
        self.price = price
        self.chat_requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": llm.model(), "pricing": {
                "prompt": self.price[0], "completion": self.price[1], "request": "0"}}]})
        if path.endswith("/key"):
            return httpx.Response(200, json={"data": {"limit": 10, "limit_remaining": self.key_remaining,
                                                      "usage": 1.0, "effective_budget": None}})
        assert path.endswith("/chat/completions")
        self.chat_requests.append(json.loads(request.content))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        status, content, cost = r
        body = {"usage": {"prompt_tokens": 1000, "completion_tokens": 500, "cost": cost}}
        if content is not None:
            body["choices"] = [{"message": {"role": "assistant", "content": content}}]
        else:
            body["error"] = {"code": status, "message": "upstream error"}
        return httpx.Response(status, json=body)


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-real-key")

    def _install(fake: FakeOpenRouter):
        monkeypatch.setattr(llm, "TRANSPORT", httpx.MockTransport(fake))
        return fake
    return _install
