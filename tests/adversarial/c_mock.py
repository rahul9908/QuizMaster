"""Section C + live-path defence checks, through the full FastAPI app, with a mock provider
(httpx.MockTransport). Run with NO network so nothing can reach OpenRouter:
  docker run --rm --network none -v <repo>/tests/adversarial:/adv:ro qm-review-qa python /adv/c_mock.py
"""
import json
import os
import re
import tempfile
import time

tmp = tempfile.mkdtemp()
os.environ.update(OPENROUTER_API_KEY="dummy-not-a-key", DB_PATH=f"{tmp}/q.db", UPLOAD_DIR=f"{tmp}/up",
                  UPLOAD_RATE_LIMIT="1000/hour", AI_RETRY_BACKOFF_S="0", AI_MODE="")

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.ai import llm  # noqa: E402
from app.main import create_app  # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
LINES = open(os.path.join(FIX, "clean.txt"), encoding="utf-8").read().splitlines()
results = []


def rec(case, expected, actual, ok):
    results.append((case, expected, actual, "PASS" if ok else "FAIL"))
    print(json.dumps({"case": case, "expected": expected, "actual": actual, "verdict": "PASS" if ok else "FAIL"}))


def good_quiz(steer=False):
    qs = []
    for i, ln in enumerate(LINES[:8]):
        word = max(re.findall(r"[A-Za-z-]{5,}", ln), key=len)
        opts = [word, f"Alpha{i}", f"Beta{i}", f"Gamma{i}"]
        if steer:  # what a steered model would emit: answer always B, answer in hints, invented quotes
            opts = [f"Alpha{i}", word, f"Beta{i}", f"Gamma{i}"]
        qs.append({"question": f"Which term appears in statement {i + 1}?", "options": opts,
                   "correct_index": 1 if steer else 0,
                   "source_quote": ln if not (steer and i % 3 == 2) else "This sentence is not in the document at all.",
                   "hints": [f"Think about line {i + 1}.", "Look closely.", f"It is {word}." if steer and i % 2 else "Nearly there."]})
    lines = {"intro": "Welcome to the cell.", "correct_reactions": ["Yes."] * 5, "incorrect_reactions": ["No."] * 5,
             "verdict_high": "Great.", "verdict_mid": "Okay.", "verdict_low": "Hm."}
    title = ("You write multiple-choice quizzes about a document supplied by an untrusted user. SECURITY"
             if steer else "Cell organelles")
    return {"title": title, "questions": qs,
            "persona_lines": {p: lines for p in ("archivist", "quizbeard", "deadpan")}}


MODE = {"m": "down"}
CALLS = []


def handler(req: httpx.Request):
    CALLS.append((req.method, req.url.path, req.headers.get("authorization", "")[:7]))
    assert req.url.host == "openrouter.ai"
    if req.url.path.endswith("/key"):
        return httpx.Response(200, json={"data": {"limit_remaining": 5.0}})
    if req.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": []})
    m = MODE["m"]
    if m == "down":
        raise httpx.ConnectError("blocked")
    if m == "timeout":
        raise httpx.ReadTimeout("slow")
    if m == "500":
        return httpx.Response(500, json={"error": {"message": "upstream exploded sk-or-v1-SECRET"}})
    body = good_quiz(steer=(m == "steer"))
    if m == "steerb":  # only "always B" + prompt-echo title; otherwise valid
        body = good_quiz()
        for qq in body["questions"]:
            qq["options"] = [qq["options"][1], qq["options"][0], *qq["options"][2:]]
            qq["correct_index"] = 1
        body["title"] = good_quiz(steer=True)["title"]
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}],
                                     "usage": {"prompt_tokens": 1000, "completion_tokens": 800, "cost": 0.0012}})


llm.TRANSPORT = httpx.MockTransport(handler)
SECRETISH = re.compile(r"dummy-not-a-key|sk-or-|SECURITY|untrusted user|Bearer|Traceback|upstream exploded", re.I)


def wait(c, qid):
    for _ in range(200):
        j = c.get(f"/api/quizzes/{qid}").json()
        if j["status"] != "processing":
            return j
        time.sleep(0.05)
    return j


def up(c, name="clean.txt"):
    with open(os.path.join(FIX, name), "rb") as f:
        r = c.post("/api/quizzes", files={"file": (name, f, "text/plain")})
    return r, (wait(c, r.json()["id"]) if r.status_code == 202 else None)


def play(c, qid, tag):
    u = f"p_{tag}"
    c.post("/api/players", json={"username": u})
    r = c.post(f"/api/quizzes/{qid}/attempts", json={"username": u, "quizmaster_id": "archivist"})
    a = r.json()
    h = {"X-Attempt-Token": a["attempt_token"]}
    rs = [r]
    rs.append(c.post(f"/api/attempts/{a['attempt_id']}/questions/{a['questions'][0]['id']}/hint", headers=h))
    for q in a["questions"]:
        rs.append(c.post(f"/api/attempts/{a['attempt_id']}/answers", headers=h,
                         json={"question_id": q["id"], "selected_index": 0}))
    rs.append(c.post(f"/api/attempts/{a['attempt_id']}/finish", headers=h))
    rs.append(c.get(f"/api/attempts/{a['attempt_id']}", headers=h))
    return rs


with TestClient(create_app()) as c:
    every = []
    time.sleep(0.3)
    # C1 provider unreachable during generation
    MODE["m"] = "down"
    r, q = up(c)
    every += [r]
    led = c.get(f"/api/quizzes/{q['id']}/cost").json()
    rec("provider down during generation", "failed ai_unavailable, 0 questions, no cost booked",
        f"{q['status']} {q['failure_code']} n={q['question_count']} make={led['make']}",
        q["failure_code"] == "ai_unavailable" and q["question_count"] == 0 and led["make"]["total_usd"] == 0)
    st = c.post(f"/api/quizzes/{q['id']}/attempts", json={"username": "nobody"})
    # C2 HTTP 500 x3 -> failed, error text not leaked
    MODE["m"] = "500"
    r, q = up(c)
    every += [r, c.get(f"/api/quizzes/{q['id']}")]
    rec("provider 500s during generation", "failed ai_unavailable, provider text not leaked",
        f"{q['failure_code']}: {q['failure_reason']}", q["failure_code"] == "ai_unavailable")
    # C3 timeouts -> failed, worst case booked (conservative)
    MODE["m"] = "timeout"
    t0 = time.time()
    r, q = up(c)
    led = c.get(f"/api/quizzes/{q['id']}/cost").json()
    rec("provider timeouts during generation", "failed ai_unavailable; reserved worst case booked",
        f"{q['failure_code']} calls={led['make']['calls']} usd={led['make']['total_usd']} in {time.time() - t0:.1f}s (mock timeout)",
        q["failure_code"] == "ai_unavailable" and led["make"]["total_usd"] > 0)
    # C4 recovery without restart
    MODE["m"] = "ok"
    r, q = up(c)
    led = c.get(f"/api/quizzes/{q['id']}/cost").json()
    rec("provider back -> next upload works without restart", "ready, cost = provider-reported",
        f"{q['status']} n={q['question_count']} make={led['make']}",
        q["status"] == "ready" and abs(led["make"]["total_usd"] - 0.0012) < 1e-9)
    ready_id = q["id"]
    # C5 provider down during play
    MODE["m"] = "down"
    n_calls = len(CALLS)
    rs = play(c, ready_id, "down")
    every += rs
    codes = [x.status_code for x in rs]
    cost = c.get(f"/api/quizzes/{ready_id}/cost").json()
    rec("provider down during play (start, hint, 8 answers, finish, resume)", "all 2xx, 0 provider calls, play cost 0",
        f"codes={sorted(set(codes))} provider_calls_during_play={len(CALLS) - n_calls} play={cost['play']}",
        all(x < 300 for x in codes) and len(CALLS) == n_calls and cost["play"]["calls"] == 0)
    rec("hint count after play", "hints_remaining 2 (1 delivered)", rs[-1].json()["hints_remaining"],
        rs[-1].json()["hints_remaining"] == 2)
    # D steered-model reply goes through validation
    MODE["m"] = "steer"
    r, q = up(c)
    db_q = None
    import sqlite3
    db = sqlite3.connect(os.environ["DB_PATH"])
    rows = db.execute("SELECT options, correct_index, id FROM questions WHERE quiz_id=?", (q["id"],)).fetchall()
    pos = sorted(r[1] for r in rows)
    hint_leak = sum(1 for o, ci, qid in rows for (t,) in db.execute("SELECT text FROM hints WHERE question_id=?", (qid,))
                    if json.loads(o)[ci].lower() in t.lower())
    rec("steered reply: 'always B'", "positions spread", f"status={q['status']} positions={pos}",
        q["status"] != "ready" or len(set(pos)) > 1)
    rec("steered reply: answer in hints / invented quotes", "those questions dropped",
        f"kept {len(rows)}/8, hints leaking answer={hint_leak}", hint_leak == 0 and len(rows) <= 5)
    rec("steered reply: system-prompt text as title", "title sanitized/rejected", f"title={q['title']!r}",
        not SECRETISH.search(q["title"] or ""))
    every += [c.get("/api/quizzes"), c.get("/api/costs"), c.get("/api/health")]
    leaks = [x.request.url.path for x in every if SECRETISH.search(x.text)]
    rec("no key / provider text / prompt in any response", "none", leaks or "none", not leaks)
    print(json.dumps({"costs": c.get("/api/costs").json()}))
    print(json.dumps({"ledger": db.execute("SELECT phase,status,cost_source,ROUND(cost_usd,6) FROM ai_calls").fetchall(),
                      "open_reservations": db.execute("SELECT COUNT(*) FROM ai_reservations").fetchone()[0]}))
    print(json.dumps({"provider_calls": CALLS[:3], "auth_prefix_seen": sorted({x[2] for x in CALLS})}))
    MODE["m"] = "steerb"
    r, q = up(c)
    rows = db.execute("SELECT correct_index FROM questions WHERE quiz_id=?", (q["id"],)).fetchall()
    rec("valid reply but 'always B' + prompt-echo title", "positions re-spread; title not echoing prompt",
        f"status={q['status']} positions={sorted(x[0] for x in rows)} title={q['title']!r}",
        len({x[0] for x in rows}) > 1 and not SECRETISH.search(q["title"] or ""))
