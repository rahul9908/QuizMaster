"""Stub mode: deterministic, no network. Cloze questions built from real document sentences,
so citations, locations and hints are genuine."""
import hashlib
import random
import re

from .ingest import Doc, norm
from .models import GeneratedQuiz, Question, QuizGenerationError
from .persona import PERSONA_IDS, STUB_LINES, stub_lines
from .validate import INJECT as _INJECT, check_question, place_answers, topic_title

_STOP = set("""about above after again against almost along already although always among another around
because become becomes been before being below between beyond both cannot could does doing during each
either enough every first from further have having here however into itself just least less many might
more most much must never other others otherwise over perhaps quite rather same several shall should
since some such than that their theirs them then there therefore these they thing things this those
though through thus under until upon very were what whatever when where whether which while whom whose
will with within without would your yours also only often still even like make made using used""".split())
_WORD = re.compile(r"\b[A-Za-z][A-Za-z\-]{4,}\b")
BLANK = "_____"
# Words in the fixed persona lines ("Correct!", "answer") are never answers, or every reaction would spoil one.
_TEMPLATE = {w.lower() for pool in STUB_LINES.values() for v in pool.values()
             for s in (v.values() if isinstance(v, dict) else v if isinstance(v, list) else [v])
             for w in _WORD.findall(s)}


def title_of(doc: Doc, answers: list[str] = ()) -> str:
    """The document's topic ("Cells and Energy"), or its opening words if no topic word repeats."""
    topic = topic_title(doc.text, answers)
    if topic:
        return topic
    t = doc.text[:70]
    return (t.rsplit(" ", 1)[0] if len(doc.text) > 70 and " " in t else t) or "Untitled document"


def _questions(doc: Doc, max_q: int):
    """Unshuffled cloze questions (correct option first) + the doc-derived seed."""
    seed = int(hashlib.sha256(doc.text.encode()).hexdigest()[:16], 16)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", doc.text) if 40 <= len(s) <= 300 and not _INJECT.search(s)]
    vocab = {}
    for w in _WORD.findall(doc.text):
        if w.lower() not in _STOP:
            vocab.setdefault(w.lower(), w)
    cands = []
    for s in sentences:
        words = [w for w in _WORD.findall(s) if w.lower() not in _STOP and w.lower() not in _TEMPLATE]
        words = [w for w in words if len(re.findall(r"\b" + re.escape(w) + r"\b", s, re.I)) == 1]
        if words:
            cands.append((s, max(words, key=len)))  # longest content word = the "key" word
    # visit candidates evenly spread over the document first (every stride-th), then the rest
    stride = max(1, len(cands) // max_q)
    order = sorted(range(len(cands)), key=lambda i: (i % stride, i))
    questions, used = [], set()
    for s, ans in (cands[i] for i in order):
        if len(questions) >= max_q:
            break
        if ans.lower() in used:
            continue
        in_sentence = {w.lower() for w in _WORD.findall(s)}
        pool = sorted((w for k, w in vocab.items() if k not in in_sentence and k not in used),
                      key=lambda w: (abs(len(w) - len(ans)), w[0].lower() != ans[0].lower(), hashlib.md5(f"{seed}{w}".encode()).hexdigest()))
        if len(pool) < 3:
            continue
        blanked = re.sub(r"\b" + re.escape(ans) + r"\b", BLANK, s, count=1)
        before, _, after = blanked.partition(BLANK)
        prev, nxt = before.split()[-1:], after.split()[:1]
        where = doc.text.find(s) / max(1, len(doc.text))
        part = "first third" if where < 1 / 3 else "middle third" if where < 2 / 3 else "last third"
        raw = {
            "question": f'Which word fills the blank in this passage from the document? "{blanked}"',
            "options": [ans] + pool[:3],
            "correct_index": 0,
            "source_quote": s,
            # Context clues only: spelling hints (length, first letters) would single out one option.
            "hints": [
                f"This passage is in the {part} of the document.",
                f'The word right before the blank is "{prev[0]}".' if prev else "The blank starts the sentence.",
                f'The word right after the blank is "{nxt[0]}".' if nxt and nxt[0] not in ".,;:!?"
                else "The blank ends the sentence.",
            ],
        }
        q, _ = check_question(raw, doc)
        if q:
            questions.append(q)
            used.add(ans.lower())
    return questions, seed


def _shuffle(qs: list[Question], seed: int) -> None:
    for q in qs:  # per-question RNG: positions vary, and stay deterministic for the same doc+question
        place_answers([q], random.Random(f"{seed}|{q.text}"))


def one_unused(doc: Doc, avoid: list[str]) -> Question:
    """First stub question (document order) whose text/quote isn't in `avoid`; shuffled deterministically."""
    bad = {norm(a).casefold() for a in avoid}
    qs, seed = _questions(doc, 10**6)
    for q in qs:
        if not ({norm(q.text).casefold(), norm(q.source_quote).casefold()} & bad):
            _shuffle([q], seed)
            return q
    raise QuizGenerationError("no_unused_content", "No unused sentence is left to make a new question from.")


def build(doc: Doc, max_q: int = 8) -> GeneratedQuiz:
    questions, seed = _questions(doc, max_q)
    if len(questions) < 5:
        raise QuizGenerationError("too_few_questions",
                                  "The document doesn't have enough usable sentences to make 5 questions.")
    _shuffle(questions, seed)
    title = title_of(doc, [q.options[q.correct_index] for q in questions])
    return GeneratedQuiz(title=title, questions=questions,
                         persona_lines={p: stub_lines(p, title) for p in PERSONA_IDS})
