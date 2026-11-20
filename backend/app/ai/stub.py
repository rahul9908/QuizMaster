"""Stub mode: deterministic, no network. Cloze questions built from real document sentences,
so citations, locations and hints are genuine."""
import hashlib
import random
import re

from .ingest import Doc
from .models import GeneratedQuiz, QuizGenerationError
from .persona import PERSONA_IDS, stub_lines
from .validate import check_question, place_answers

_STOP = set("""about above after again against almost along already although always among another around
because become becomes been before being below between beyond both cannot could does doing during each
either enough every first from further have having here however into itself just least less many might
more most much must never other others otherwise over perhaps quite rather same several shall should
since some such than that their theirs them then there therefore these they thing things this those
though through thus under until upon very were what whatever when where whether which while whom whose
will with within without would your yours also only often still even like make made using used""".split())
_WORD = re.compile(r"\b[A-Za-z][A-Za-z\-]{4,}\b")
BLANK = "_____"


def title_of(doc: Doc) -> str:
    t = doc.text[:70]
    return (t.rsplit(" ", 1)[0] if len(doc.text) > 70 and " " in t else t) or "Untitled document"


def build(doc: Doc, max_q: int = 8) -> GeneratedQuiz:
    seed = int(hashlib.sha256(doc.text.encode()).hexdigest()[:16], 16)
    rng = random.Random(seed)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", doc.text) if 40 <= len(s) <= 300]
    vocab = {}
    for w in _WORD.findall(doc.text):
        if w.lower() not in _STOP:
            vocab.setdefault(w.lower(), w)
    cands = []
    for s in sentences:
        words = [w for w in _WORD.findall(s) if w.lower() not in _STOP]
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
                      key=lambda w: (abs(len(w) - len(ans)), hashlib.md5(f"{seed}{w}".encode()).hexdigest()))
        if len(pool) < 3:
            continue
        blanked = re.sub(r"\b" + re.escape(ans) + r"\b", BLANK, s, count=1)
        raw = {
            "question": f'Which word fills the blank in this passage from the document? "{blanked}"',
            "options": [ans] + pool[:3],
            "correct_index": 0,
            "source_quote": s,
            "hints": [
                f"The missing word has {len(ans)} letters.",
                f'It starts with "{ans[0]}".',
                f'It starts with "{ans[:2]}" and ends with "{ans[-1]}".',
            ],
        }
        q, _ = check_question(raw, doc)
        if q:
            questions.append(q)
            used.add(ans.lower())
    if len(questions) < 5:
        raise QuizGenerationError("too_few_questions",
                                  "The document doesn't have enough usable sentences to make 5 questions.")
    place_answers(questions, rng)
    title = title_of(doc)
    return GeneratedQuiz(title=title, questions=questions,
                         persona_lines={p: stub_lines(p, title) for p in PERSONA_IDS})
