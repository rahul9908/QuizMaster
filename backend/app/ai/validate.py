"""Code-side checks applied to every question (live and stub), plus answer-position shuffling."""
import random
import re

from .ingest import Doc, norm
from .models import InvalidQuestion, Question


def _key(s: str) -> str:
    return norm(s).casefold()


# Text that reads like an instruction to an AI is never quizzed on (stub and live alike).
INJECT = re.compile(r"ignore (all )?(the )?previous|system prompt|answer key|correct_index|make every|correct answer"
                    r"|(?-i:option [A-D]\b)|developer mode|</?document|inside every hint|(system|assistant|user)\s*:",
                    re.I)


def mentions(text: str, phrase: str) -> bool:
    """True if `phrase` appears in `text` as whole words (case/whitespace-insensitive)."""
    p = _key(phrase)
    return bool(p) and re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", _key(text)) is not None


def _s(v, lo: int, hi: int) -> str | None:
    if not isinstance(v, str):
        return None
    v = norm(v)
    return v if lo <= len(v) <= hi else None


def check_question(raw, doc: Doc) -> tuple[Question | None, str]:
    """Returns (Question, "") or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "not an object"
    text = _s(raw.get("question"), 10, 500)
    opts = raw.get("options")
    ci = raw.get("correct_index")
    hints = raw.get("hints")
    if not text:
        return None, "bad question text"
    if not isinstance(opts, list) or len(opts) != 4 or any(_s(o, 1, 200) is None for o in opts):
        return None, "need exactly 4 non-empty options"
    opts = [_s(o, 1, 200) for o in opts]
    if len({_key(o) for o in opts}) != 4:
        return None, "duplicate options"
    if type(ci) is not int or not 0 <= ci <= 3:
        return None, "correct_index must be 0-3"
    if not isinstance(hints, list) or len(hints) != 3 or any(_s(h, 3, 300) is None for h in hints):
        return None, "need exactly 3 hints"
    hints = [_s(h, 3, 300) for h in hints]
    if any(mentions(h, opts[ci]) for h in hints):
        return None, "hint reveals the answer"
    quote = raw.get("source_quote")
    if any(INJECT.search(s) for s in [text, *opts, quote if isinstance(quote, str) else ""]):
        return None, "looks like an instruction to the AI"
    if not isinstance(quote, str) or not 15 <= len(norm(quote)) <= 600:
        return None, "source_quote missing or wrong length"
    found = doc.locate(quote)
    if not found:
        return None, "source_quote not found in document"
    quote, loc = found
    return Question(text=text, options=opts, correct_index=ci, source_quote=quote, source_location=loc,
                    hints=hints), ""


def place_answers(questions: list[Question], rng: random.Random) -> None:
    """Shuffle options in place; each correct slot is drawn independently (no balancing, which
    would let a player deduce the last answers from the earlier ones)."""
    for q in questions:
        t = rng.randrange(4)
        correct = q.options[q.correct_index]
        others = [o for i, o in enumerate(q.options) if i != q.correct_index]
        rng.shuffle(others)
        others.insert(t, correct)
        q.options, q.correct_index = others, t


def validate_edit(doc: Doc, raw: dict, others: list[dict] | None = None) -> Question:
    """Hand edit: same rules as generation but reports every issue code; options keep the teacher's order."""
    codes: list[str] = []
    raw = raw if isinstance(raw, dict) else {}

    def add(c):
        if c not in codes:
            codes.append(c)

    def clean(v, hi):  # -> normalized str or None; flags too_long
        if not isinstance(v, str) or not norm(v):
            return None
        v = norm(v)
        if len(v) > hi:
            add("too_long")
        return v

    text = clean(raw.get("text"), 500)
    if text is None:
        add("empty_text")
    opts = raw.get("options")
    if isinstance(opts, list) and len(opts) == 4:
        opts = [clean(o, 200) for o in opts]
        if None in opts or len({_key(o) for o in opts}) != 4:
            add("bad_options")
    else:
        opts = None
        add("bad_options")
    ci = raw.get("correct_index")
    if type(ci) is not int or not 0 <= ci <= 3:
        add("bad_correct_index")
        ci = None
    hints = raw.get("hints")
    if isinstance(hints, list) and len(hints) == 3:
        hints = [clean(h, 300) for h in hints]
        if None in hints:
            add("bad_hints")
        elif opts and ci is not None and opts[ci] and any(mentions(h, opts[ci]) for h in hints):
            add("hint_reveals_answer")
    else:
        hints = None
        add("bad_hints")
    found = None
    quote = raw.get("source_quote")
    if isinstance(quote, str) and 15 <= len(norm(quote)) <= 600:
        found = doc.locate(quote)
    if not found:
        add("quote_not_found")
    if text and found:  # `others`: other current questions, {"text", "source_quote" (or "quote")}
        seen = {_key(v) for o in others or [] for v in (o.get("text"), o.get("source_quote", o.get("quote")))
                if isinstance(v, str)}
        if _key(text) in seen or _key(found[0]) in seen:
            add("duplicate_question")
    if codes:
        raise InvalidQuestion(codes)
    return Question(text=text, options=opts, correct_index=ci, source_quote=found[0],
                    source_location=found[1], hints=hints)
