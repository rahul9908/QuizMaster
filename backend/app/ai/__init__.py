"""Public interface of the AI pipeline (backend codes against this only)."""
import threading

from . import budget, chat, llm, tts
from .chat import CHAT_LINES
from .tts import VoiceUnavailable
from .generate import ai_mode, generate_quiz, quiz_worst_case, regenerate_question, validate_edit
from .models import BudgetExhausted, InvalidQuestion, GeneratedQuiz, PersonaLines, Question, QuizGenerationError
from .persona import DEFAULT_PERSONA, PERSONAS

__all__ = ["init", "ai_mode", "generation_available", "PERSONAS", "DEFAULT_PERSONA", "generate_quiz", "regenerate_question", "validate_edit", "InvalidQuestion",
           "QuizGenerationError", "BudgetExhausted", "quiz_cost", "costs_summary",
           "GeneratedQuiz", "Question", "PersonaLines", "speak", "voice_available", "VoiceUnavailable",
           "budget_scope", "chat_reply", "CHAT_LINES"]


def chat_reply(quiz_id: str, persona: str, path: str, source_type: str, message: str,
               question: dict | None = None, results: list[dict] | None = None) -> dict:
    """The quizmaster's answer to a player's question about the document (see ai/chat.py)."""
    return chat.reply(quiz_id, persona, path, source_type, message, question, results)


def init(db_path: str) -> None:
    """Create ledger/budget tables (idempotent, WAL). In live mode, fetch key limit in the background."""
    budget.init(db_path)
    if ai_mode() == "live":
        threading.Thread(target=llm.refresh_key_limit, daemon=True).start()


def generation_available() -> bool:
    """False when the budget guard would refuse a new quiz. Never blocks on the network."""
    fb = llm.fallback_model()  # a free fallback model still works when the paid budget is gone
    return (ai_mode() == "stub" or budget.can_afford("openrouter", quiz_worst_case(fetch=False))
            or bool(fb and llm.is_free(fb, fetch=False)))


def quiz_cost(quiz_id: str) -> dict:
    return budget.quiz_cost(quiz_id, ai_mode())


def cost_breakdown() -> dict:
    """quiz_id -> cost per phase, calls, tokens, voice characters and models (see budget.quiz_breakdown)."""
    return budget.quiz_breakdown()


def costs_summary() -> dict:
    return budget.costs_summary(ai_mode(), {"openrouter": quiz_worst_case(fetch=False), "xai": 0.0})


def budget_scope(provider: str = "openrouter") -> str:
    """'daily' when today's share of the budget (AI_DAILY_BUDGET_SHARE) is what blocks new work."""
    return budget.scope(provider, quiz_worst_case(fetch=False) if provider == "openrouter" else 0.0)


def voice_available() -> bool:
    """True when an xAI key is set and the voice budget can cover a line."""
    return tts.available()


def speak(quiz_id: str, persona: str, text: str, mood: str = "") -> bytes:
    """MP3 for one quizmaster line (cached). Raises VoiceUnavailable instead of failing play."""
    return tts.speak(quiz_id, persona, text, mood)
