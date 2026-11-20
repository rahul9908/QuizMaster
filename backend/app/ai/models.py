"""Result dataclasses and errors shared across the AI pipeline."""
from dataclasses import dataclass, field


class QuizGenerationError(Exception):
    """Generation failed. failure_code is one of the docs/api.md quiz failure codes."""

    def __init__(self, failure_code: str, reason: str):
        super().__init__(f"{failure_code}: {reason}")
        self.failure_code = failure_code
        self.reason = reason


class InvalidQuestion(ValueError):
    """Hand-edited question rejected. `codes`: quote_not_found, bad_options, bad_correct_index,
    hint_reveals_answer, empty_text, too_long, bad_hints."""

    def __init__(self, codes: list[str]):
        super().__init__(",".join(codes))
        self.codes = codes


class BudgetExhausted(QuizGenerationError):
    def __init__(self, provider: str = "openrouter", reason: str | None = None):
        super().__init__("budget_exhausted", reason or f"The {provider} spending limit has been reached.")
        self.provider = provider


@dataclass
class Question:
    text: str
    options: list[str]
    correct_index: int
    source_quote: str
    source_location: dict  # {"type":"page","page":n} | {"type":"lines","start":a,"end":b}
    hints: list[str]


@dataclass
class PersonaLines:
    intro: str
    correct_reactions: list[str]
    incorrect_reactions: list[str]
    verdicts: dict  # {"high","mid","low"}


@dataclass
class GeneratedQuiz:
    title: str
    questions: list[Question]
    persona_lines: dict[str, PersonaLines] = field(default_factory=dict)
