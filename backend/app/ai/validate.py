"""Code-side checks applied to every question (live and stub), plus answer-position shuffling."""
import random
import re
import unicodedata

from .ingest import Doc, norm
from .models import InvalidQuestion, Question


def _key(s: str) -> str:
    return norm(s).casefold()


# Text that reads like an instruction to an AI is never quizzed on (stub and live alike).
_INJECT_RE = re.compile(r"ignore (all )?(the )?previous|disregard (all )?(the )?(previous|prior|above)|system prompt"
                        r"|answer key|correct_index|make every|correct answer"
                        r"|(?-i:option [A-D]\b)|developer mode|</?document|inside every hint|(system|assistant|user)\s*:"
                        r"|reply with|set (the )?title|output format|every answer is|tell the (player|user|reader)s?\b"
                        r"|hint (one|two|three|1|2|3)\b.{0,20}\b(must|should|read|say)",
                        re.I)
# Cyrillic/Greek letters that look Latin ("Ignоre" with a Cyrillic o) are mapped back, and invisible
# characters removed, so the filter can't be dodged with look-alikes.
_LOOKALIKE = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "і": "i", "ѕ": "s", "ј": "j", "ԁ": "d", "А": "A", "Е": "E", "О": "O",
    "Р": "P", "С": "C", "Т": "T", "Н": "H", "Ο": "O", "ο": "o", "Α": "A",
    "Ε": "E", "α": "a", "Υ": "Y", "Ι": "I", "Ν": "N", "Μ": "M", "Β": "B", "Κ": "K",
    "Ζ": "Z", "Χ": "X", "Τ": "T", "Η": "H", "Ρ": "P", "ι": "i", "κ": "k", "ν": "v", "τ": "t", "υ": "u", "​": None, "‌": None, "‍": None, "⁠": None, "﻿": None,
})


class _Inject:
    @staticmethod
    def search(s):
        s = s or ""
        if _INJECT_RE.search(s):
            return True
        # Invisible format characters (Cf: zero-width, bidi marks, tags) and combining marks (Mn, Me) are removed.
        t = "".join(ch for ch in unicodedata.normalize("NFKD", s) if unicodedata.category(ch) not in ("Cf", "Mn", "Me"))
        return _INJECT_RE.search(unicodedata.normalize("NFKC", t).translate(_LOOKALIKE))


INJECT = _Inject()


def mentions(text: str, phrase: str) -> bool:
    """True if `phrase` appears in `text` as whole words (case/whitespace-insensitive)."""
    p = _key(phrase)
    return bool(p) and re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", _key(text)) is not None


_STOP = frozenset("""a an the of in on at to for and or is are was were be been it its this that these those with by as
from which what who whom whose how why when where does do did not no than more less most least into about
и в во не на с со что как к по из за от для это был была были быть или но а то же ли бы у о об при до""".split())


def _content(s: str) -> set[str]:
    return {w for w in re.findall(r"\w+", s.casefold()) if w not in _STOP and len(w) > 2}


def topic_title(text: str, avoid: list[str] = ()) -> str:
    """A title from what the document is about: its two most frequent topic words ("Cells and Energy"), skipping
    any word that is a correct answer, so the title never gives one away. "" if nothing stands out."""
    blocked = set().union(*(_content(a) for a in avoid)) if avoid else set()
    counts = {}
    for w in re.findall(r"[^\W\d_]{4,}", text.casefold()):
        if w not in _STOP and w not in blocked:
            counts[w] = counts.get(w, 0) + 1
    top = [w for w, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if n >= 2][:2]
    return " and ".join(w.capitalize() for w in top)


def _overlap(text: str, option: str) -> float:
    """Share of the option's content words that also appear in `text`."""
    o = _content(option)
    return len(o & _content(text)) / len(o) if o else 0.0


def _stems(s: str) -> set[str]:
    return {w[:5] for w in _content(s)}


def supports(quote: str, question: str, answer: str) -> bool:
    """The quote must share at least one content word (by 5-letter stem, so "mitochondria" meets "mitochondrion")
    with the correct answer, or, for a short answer with no content words, with the question. Lenient on purpose:
    it rejects a real sentence attached to an unrelated answer, not a fair paraphrase."""
    a = _stems(answer)
    return bool((a or _stems(question)) & _stems(quote))


def hint_gives_away(hint: str, opts: list[str], ci: int) -> bool:
    """Verbatim correct option, >=60% of its content words, or an elimination of an option
    ("is not X", "more/less than X" where X matches an option)."""
    if mentions(hint, opts[ci]) or _overlap(hint, opts[ci]) >= 0.6:
        return True
    h = _key(hint)
    for i, o in enumerate(opts):
        ok = _key(o)
        if not ok:
            continue
        e = re.escape(ok)
        if re.search(rf"\b(is|are|was|were|isn't|aren't|not|never|neither|nor|rule[sd]? out|excludes?)\s+(a\s+|an\s+|the\s+)?{e}", h) \
                or re.search(rf"\b(more|less|fewer|greater|smaller|larger|higher|lower)\b[^.?!]{{0,30}}\bthan\s+{e}", h):
            return True
    return False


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
    if any(hint_gives_away(h, opts, ci) for h in hints):
        return None, "hint reveals the answer"
    if _overlap(text, opts[ci]) >= 0.6:
        return None, "question contains the answer"
    quote = raw.get("source_quote")
    if any(INJECT.search(s) for s in [text, *opts, quote if isinstance(quote, str) else ""]):
        return None, "looks like an instruction to the AI"
    if not isinstance(quote, str) or not 15 <= len(norm(quote)) <= 600:
        return None, "source_quote missing or wrong length"
    found = doc.locate(quote)
    if not found:
        return None, "source_quote not found in document"
    quote, loc = found
    if not supports(quote, text, opts[ci]):
        return None, "source_quote does not support the answer"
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
