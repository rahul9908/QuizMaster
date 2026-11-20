import sqlite3

import pytest

from app import ai
from app.ai import InvalidQuestion, QuizGenerationError, budget, ingest
from .conftest import SENTENCES, FakeOpenRouter, good_question, make_pdf

TXT = "\n".join(SENTENCES)


def edit(**kw):
    q = {"text": "What do mitochondria do?", "options": ["Make energy", "Store DNA", "Make lipids", "Digest"],
         "correct_index": 2, "hints": ["It is about cells.", "Think powerhouse.", "Think of fuel."],
         "source_quote": SENTENCES[0]}
    q.update(kw)
    return q


def codes(path, **kw):
    with pytest.raises(ValueError) as e:
        ai.validate_edit(path, "txt", edit(**kw))
    assert isinstance(e.value, InvalidQuestion)
    return e.value.codes


def test_validate_edit_ok_keeps_order_and_locates_txt(write):
    q = ai.validate_edit(write("c.txt", "Title\n" + TXT), "txt", edit(source_quote="  " + SENTENCES[1].replace(" ", "  ")))
    assert q.options == ["Make energy", "Store DNA", "Make lipids", "Digest"] and q.correct_index == 2
    assert q.source_quote == SENTENCES[1] and q.source_location == {"type": "lines", "start": 3, "end": 3}


def test_validate_edit_pdf_page(write):
    path = write("c.pdf", make_pdf(["\n".join(SENTENCES[:2]), "\n".join(SENTENCES[2:4])]))
    q = ai.validate_edit(path, "pdf", edit(source_quote=SENTENCES[3]))
    assert q.source_location == {"type": "page", "page": 2}


def test_validate_edit_codes(write):
    p = write("c.txt", TXT)
    assert codes(p, source_quote="The moon is made of green cheese entirely.") == ["quote_not_found"]
    assert codes(p, source_quote="short") == ["quote_not_found"]
    assert codes(p, options=["a", "b", "c"]) == ["bad_options"]
    assert codes(p, options=["a", "A ", "c", "d"]) == ["bad_options"]
    assert codes(p, options=["a", "", "c", "d"]) == ["bad_options"]
    assert codes(p, correct_index=4) == ["bad_correct_index"]
    assert codes(p, correct_index=True) == ["bad_correct_index"]
    assert codes(p, hints=["x one", "The answer is make lipids", "z two"]) == ["hint_reveals_answer"]
    assert codes(p, hints=["x one", "y two"]) == ["bad_hints"]
    assert codes(p, text="   ") == ["empty_text"]
    assert codes(p, text="x" * 501) == ["too_long"]
    assert codes(p, options=["a" * 201, "b", "c", "d"]) == ["too_long"]
    assert codes(p, text="", correct_index=9, source_quote="nope nope nope nope") == \
        ["empty_text", "bad_correct_index", "quote_not_found"]
    with pytest.raises(InvalidQuestion):
        ai.validate_edit(p, "txt", "not a dict")


def test_regenerate_stub_unused_deterministic_and_exhausts(write):
    p = write("c.txt", TXT)
    first = ai.regenerate_question("R1", p, "txt", [])
    again = ai.regenerate_question("R1", p, "txt", [])
    assert (first.text, first.options) == (again.text, again.options)
    nxt = ai.regenerate_question("R1", p, "txt", [first.text])
    assert nxt.text != first.text and nxt.source_quote != first.source_quote
    assert len(set(nxt.options)) == 4 and nxt.options[nxt.correct_index]
    assert ai.validate_edit(p, "txt", {"text": nxt.text, "options": nxt.options, "correct_index": nxt.correct_index,
                                       "hints": nxt.hints, "source_quote": nxt.source_quote})
    avoid = []
    with pytest.raises(QuizGenerationError) as e:
        for _ in range(20):
            avoid.append(ai.regenerate_question("R1", p, "txt", avoid).source_quote)
    assert e.value.failure_code == "too_few_questions" and len(set(avoid)) == len(avoid)
    assert ai.quiz_cost("R1")["total_usd"] == 0


def test_regenerate_live_edit_phase_costed(write, live):
    p = write("c.txt", TXT)
    avoid_q = good_question(SENTENCES[0], "power", 0)
    import json
    fake = live(FakeOpenRouter([(200, json.dumps(avoid_q), 0.0011),   # duplicate quote -> rejected
                                (200, json.dumps(good_question(SENTENCES[1], "genetic material", 1)), 0.0012)]))
    q = ai.regenerate_question("R2", p, "txt", [SENTENCES[0]])
    assert q.source_quote == SENTENCES[1] and q.options[q.correct_index] == "genetic material"
    assert len(fake.chat_requests) == 2
    c = ai.quiz_cost("R2")
    assert c["edit"]["calls"] == 2 and c["edit"]["total_usd"] == pytest.approx(0.0023)
    assert c["make"]["calls"] == 0 and c["total_usd"] == pytest.approx(0.0023)
    system = fake.chat_requests[0]["messages"][0]["content"]
    assert "UNTRUSTED DATA" in system


def test_regenerate_live_invalid_twice_fails(write, live):
    bad = {**good_question("Not in the document at all, honestly.", "x", 1)}
    live(FakeOpenRouter([(200, json_(bad), 0.001)] * 2))
    with pytest.raises(QuizGenerationError) as e:
        ai.regenerate_question("R3", write("c.txt", TXT), "txt", [])
    assert e.value.failure_code == "too_few_questions"


def json_(o):
    import json
    return json.dumps(o)


def test_regenerate_live_budget_guard(write, live, monkeypatch):
    monkeypatch.setenv("OPENROUTER_BUDGET_USD", "0.001")
    fake = live(FakeOpenRouter([]))
    with pytest.raises(ai.BudgetExhausted):
        ai.regenerate_question("R4", write("c.txt", TXT), "txt", [])
    assert fake.chat_requests == []


def test_generate_quiz_edit_phase(write, live):
    from .test_generate import _good
    from .conftest import model_reply
    live(FakeOpenRouter([(200, model_reply(_good()), 0.004)]))
    ai.generate_quiz("E1", write("c.txt", TXT), "txt", phase="edit")
    c = ai.quiz_cost("E1")
    assert c["edit"]["total_usd"] == 0.004 and c["make"]["calls"] == 0 and c["total_usd"] == 0.004
    with pytest.raises(ValueError):
        ai.generate_quiz("E2", write("d.txt", TXT), "txt", phase="play")


def test_old_ledger_migrates_phase_check(tmp_path):
    db = str(tmp_path / "old.db")
    c = sqlite3.connect(db)
    c.execute("""CREATE TABLE ai_calls(id INTEGER PRIMARY KEY, provider TEXT NOT NULL, quiz_id TEXT,
      phase TEXT NOT NULL CHECK(phase IN ('make','play')), model TEXT, tokens_in INTEGER NOT NULL DEFAULT 0,
      tokens_out INTEGER NOT NULL DEFAULT 0, cost_usd REAL NOT NULL DEFAULT 0, cost_source TEXT NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL)""")
    c.execute("INSERT INTO ai_calls(provider,quiz_id,phase,cost_usd,cost_source,status,created_at) "
              "VALUES('openrouter','Q','make',0.5,'x','ok','t')")
    c.commit(); c.close()
    ai.init(db)
    rid = budget.reserve("openrouter", "Q", "edit", "m", 0.01)
    budget.settle(rid, tokens_in=1, tokens_out=1, cost=0.02, cost_source="provider", status="ok")
    cost = ai.quiz_cost("Q")
    assert cost["make"]["total_usd"] == 0.5 and cost["edit"]["total_usd"] == 0.02
