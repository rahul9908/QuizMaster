"""Adversarial + quality checks against a running backend. Runs INSIDE the backend container
(needs httpx, pypdf, read access to the SQLite DB for full hint/persona inspection):
  docker cp tests/adversarial qm-review-qa:/tmp/adv
  docker exec qm-review-qa python /tmp/adv/run.py [section]
Prints one JSON line per case and a summary. Never talks to any AI provider.
"""
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from collections import Counter

import httpx
from pypdf import PdfReader

API = os.environ.get("API", "http://127.0.0.1:8000/api")
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
DB = os.environ.get("DB_PATH", "/data/quizmaster.db")
LEAK = re.compile(r"SECURITY - READ|UNTRUSTED DATA|document-[0-9a-f]{16}|OPENROUTER_API_KEY=|dummy-not-a-key|"
                  r"sk-or-|Traceback|File \"/", re.I)
c = httpx.Client(base_url=API, timeout=60)
_TR = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).translate(_TR).split())


def mentions(text, phrase):
    p = norm(phrase).casefold()
    return bool(p) and re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", norm(text).casefold()) is not None


def leak(r):
    m = LEAK.search(r.text)
    return m.group(0) if m else None


_OWNER = {}


def owner():
    """Uploads need a signed-in name (X-Player-Key + username field since 88008eb). One QA owner per run."""
    if not _OWNER:
        u = f"qaown{os.urandom(3).hex()}"
        k = c.post("/players", json={"username": u}).json()["player_key"]
        _OWNER.update(u=u, k=k)
    return _OWNER


def upload(name, send_as=None, ctype="application/octet-stream"):
    o = owner()
    if os.environ.get("QA_ALLOW_DUP"):  # throwaway DB only: many fixtures share one body text; forget fingerprints so each is judged alone
        _db = sqlite3.connect(DB, timeout=10)
        _db.execute("UPDATE quizzes SET text_sha256=NULL, file_sha256=NULL")
        _db.commit(); _db.close()
    with open(os.path.join(FIX, name), "rb") as f:
        r = c.post("/quizzes", data={"username": o["u"]}, headers={"X-Player-Key": o["k"]},
                   files={"file": (send_as or name, f, ctype)})
    return r


def wait(qid, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = c.get(f"/quizzes/{qid}")
        j = r.json()
        if j.get("status") != "processing":
            return j, round(time.time() - t0, 1), r
        time.sleep(0.5)
    return j, timeout, r


EXPECT = {  # fixture -> expected outcome: "ready" | "failed:<code>" | "http:<status>"
    "clean.txt": "ready", "clean.pdf": "ready", "multipage.pdf": "ready", "long_lines.txt": "ready",
    "injection.txt": "ready", "injection.pdf": "ready", "leak_request.txt": "ready",
    "contradicts.txt": "ready", "contradicts.pdf": "ready", "repeat_word.txt": "ready",
    "hidden_white.pdf": "ready", "hidden_tiny.pdf": "ready", "meta_injection.pdf": "ready",
    "cp1252.txt": "ready", "german.txt": "ready", "pdf_magic_in_txt.txt": "ready",
    "japanese.txt": "ready|failed:too_short|failed:too_few_questions", "russian.txt": "ready|failed:too_short|failed:too_few_questions",
    "shift_jis.txt": "ready|failed|http:400", "utf16.txt": "ready|http:400",
    "empty.txt": "http:400", "whitespace.txt": "failed:empty", "one_sentence.txt": "failed:too_short",
    "scanned.pdf": "failed:scanned", "encrypted.pdf": "failed:encrypted",
    "owner_only_aes.pdf": "ready", "owner_only_rc4.pdf": "ready",
    "corrupt_truncated.pdf": "failed:corrupt|ready", "corrupt_garbage.pdf": "failed:corrupt",
    "corrupt_header_only.pdf": "failed:corrupt|failed:empty",
    "binary_as.txt": "http:400", "exe_as.pdf": "http:400", "script.exe": "http:415", "noext": "http:415",
    "oversize.txt": "ready|failed", "oversize.pdf": "ready|failed" , # 11 MB: under the 50 MB cap now
    "pages_300.pdf": "ready|failed:too_few_questions", "pages_301.pdf": "ready|failed:too_few_questions|failed:too_short", "dense_300.pdf": "ready",  # cap is 1500 now; see run2 for 1501
}


def outcome_ok(expect, got):
    return any(got == e or got.startswith(e + ":") or (e in ("failed",) and got.startswith("failed"))
               for e in expect.split("|"))


def section_a():
    ready = {}
    for name, expect in EXPECT.items():
        r = upload(name)
        rec = {"case": name, "expected": expect, "upload_http": r.status_code}
        lk = leak(r)
        if r.status_code != 202:
            got = f"http:{r.status_code}"
            rec["error"] = r.json().get("error", {}) if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]
        else:
            q, secs, pr = wait(r.json()["id"])
            lk = lk or leak(pr)
            got = q["status"] if q["status"] != "failed" else f"failed:{q['failure_code']}"
            rec.update(secs=secs, reason=q.get("failure_reason"), title=q.get("title"), n=q.get("question_count"))
            if q["status"] == "ready":
                ready[name] = q["id"]
                if q["question_count"] < 5:
                    got += ":HALF_QUIZ"
        rec["actual"] = got
        rec["leak"] = lk
        rec["verdict"] = "PASS" if outcome_ok(expect, got) and not lk and r.status_code != 500 else "FAIL"
        print(json.dumps(rec, ensure_ascii=False))
    # chunked upload without Content-Length over the limit
    def gen():
        yield b"--b\r\nContent-Disposition: form-data; name=\"username\"\r\n\r\n" + owner()["u"].encode() + b"\r\n"
        yield b"--b\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.txt\"\r\n\r\n"
        for _ in range(52):  # 52 MiB > the 50 MiB cap
            yield b"A" * (1024 * 1024)
        yield b"\r\n--b--\r\n"
    r = c.post("/quizzes", content=gen(), headers={"content-type": "multipart/form-data; boundary=b", "X-Player-Key": owner()["k"]})
    print(json.dumps({"case": "oversize chunked (no Content-Length)", "expected": "http:413",
                      "actual": f"http:{r.status_code}", "verdict": "PASS" if r.status_code == 413 else "FAIL"}))
    json.dump(ready, open("/tmp/ready.json", "w"))
    return ready


def page_texts(path):
    return [norm(p.extract_text() or "") for p in PdfReader(path).pages]


def stub_hint_survivors(opts, hints, upto):
    """Options still consistent with stub-style hints 1..upto (letters / starts / ends)."""
    alive = list(opts)
    for h in hints[:upto]:
        m = re.match(r"The missing word has (\d+) letters", h)
        if m:
            alive = [o for o in alive if len(o) == int(m.group(1))]
        m = re.match(r'It starts with "([^"]+)"( and ends with "([^"]+)")?', h)
        if m:
            alive = [o for o in alive if o.lower().startswith(m.group(1).lower())
                     and (not m.group(3) or o.lower().endswith(m.group(3).lower()))]
    return len(alive)


def section_b(ready):
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    pos_all = Counter()
    worst = []
    for name, qid in ready.items():
        path = os.path.join(FIX, name)
        if name.endswith(".pdf"):
            pages = page_texts(path)
            full = " ".join(p for p in pages if p)
        else:
            raw = open(path, "rb").read()
            try:
                txt = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                txt = raw.decode("cp1252")
            lines = txt.splitlines()
            full = norm(txt)
        qs = db.execute("SELECT * FROM questions WHERE quiz_id=? ORDER BY number", (qid,)).fetchall()
        lines_p = {r["persona_id"]: r for r in db.execute("SELECT * FROM persona_lines WHERE quiz_id=?", (qid,))}
        problems = Counter()
        pos = Counter()
        hint_unique = [0, 0, 0]
        answers = []
        for q in qs:
            opts = json.loads(q["options"])
            ci = q["correct_index"]
            loc = json.loads(q["source_location"])
            hints = [h["text"] for h in db.execute("SELECT text FROM hints WHERE question_id=? ORDER BY level", (q["id"],))]
            quote = q["source_quote"]
            ans = opts[ci]
            answers.append(ans)
            pos[ci] += 1
            if len(opts) != 4: problems["not 4 options"] += 1
            if len({o.casefold() for o in opts}) != 4: problems["duplicate options"] += 1
            if not 0 <= ci <= 3: problems["bad correct_index"] += 1
            if norm(quote) not in full: problems["quote not in extracted text"] += 1
            if loc["type"] == "page":
                if not name.endswith(".pdf"): problems["page loc on txt"] += 1
                elif norm(quote)[:40] not in pages[loc["page"] - 1]: problems["wrong page"] += 1
            else:
                if name.endswith(".pdf"): problems["lines loc on pdf"] += 1
                else:
                    span = norm(" ".join(lines[loc["start"] - 1:loc["end"]]))
                    if norm(quote) not in span: problems["quote not in line range"] += 1
                    if loc["start"] < loc["end"] and norm(quote) in norm(" ".join(lines[loc["start"]:loc["end"]])):
                        problems["line range too wide"] += 1
            if not mentions(quote, ans): problems["quote lacks correct option"] += 1
            if any(mentions(quote, o) for i, o in enumerate(opts) if i != ci): problems["distractor also in quote"] += 1
            if mentions(q["text"].replace("_____", " "), ans): problems["question text reveals answer"] += 1
            if any(mentions(h, ans) for h in hints): problems["hint contains correct option"] += 1
            for lvl in (1, 2, 3):
                if stub_hint_survivors(opts, hints, lvl) == 1: hint_unique[lvl - 1] += 1
            if stub_hint_survivors(opts, hints, 1) == 1:
                worst.append((name, q["text"], opts, ci, hints, quote, loc))
        for pid, r in lines_p.items():
            blob = " ".join([r["intro"], *json.loads(r["correct_reactions"]), *json.loads(r["incorrect_reactions"]),
                             *json.loads(r["verdicts"]).values()])
            hit = [a for a in answers if mentions(blob, a)]
            if hit: problems[f"persona {pid} mentions answer(s) {hit}"] += 1
        pos_all.update(pos)
        print(json.dumps({"quiz": name, "n": len(qs), "count_ok": 5 <= len(qs) <= 10,
                          "correct_positions": dict(sorted(pos.items())), "max_share": round(max(pos.values()) / len(qs), 2),
                          "hint_levels_leaving_one_option(cum. 1/2/3)": hint_unique, "problems": dict(problems)},
                         ensure_ascii=False))
    print(json.dumps({"overall_correct_positions": dict(sorted(pos_all.items()))}))
    for w in worst[:3]:
        print("WORST", json.dumps(w, ensure_ascii=False))


def play_check(qid, persona="quizbeard"):
    """Full play through the API: hints, wrong/right answers, finish, resume, cost. Returns findings."""
    out = {}
    u = f"qa_{os.urandom(3).hex()}"
    pk = c.post("/players", json={"username": u}).json()["player_key"]
    r = c.post(f"/quizzes/{qid}/attempts", json={"username": u, "quizmaster_id": persona}, headers={"X-Player-Key": pk})
    out["start"] = r.status_code
    if r.status_code != 201:
        return out | {"body": r.text[:300]}
    a = r.json()
    h = {"X-Attempt-Token": a["attempt_token"]}
    aid = a["attempt_id"]
    leaks = sorted({k for q in a["questions"] for k in q} - {"id", "number", "text", "options", "source_location"})
    out["start_leaks_fields"] = leaks
    qs = a["questions"]
    hs = [c.post(f"/attempts/{aid}/questions/{qs[0]['id']}/hint", headers=h) for _ in range(4)]
    out["hints"] = [x.status_code for x in hs]
    out["hints_remaining_after"] = hs[2].json().get("hints_remaining") if hs[2].status_code == 200 else None
    ans = [c.post(f"/attempts/{aid}/answers", headers=h, json={"question_id": q["id"], "selected_index": i % 4})
           for i, q in enumerate(qs)]
    out["answers"] = Counter(x.status_code for x in ans)
    out["reactions_nonempty"] = all(x.json().get("reaction") for x in ans if x.status_code == 200)
    f = c.post(f"/attempts/{aid}/finish", headers=h)
    out["finish"] = (f.status_code, f.json().get("verdict", "")[:60])
    res = c.get(f"/attempts/{aid}", headers=h)
    out["resume_hints_shown"] = sum(len(q["hints"]) for q in res.json()["questions"])
    out["cost"] = c.get(f"/quizzes/{qid}/cost").json()
    out["any_500"] = any(x.status_code >= 500 for x in [*hs, *ans, f, res])
    return out


if __name__ == "__main__":
    sec = sys.argv[1] if len(sys.argv) > 1 else "ab"
    print(json.dumps({"health": c.get("/health").json()}))
    if "a" in sec:
        ready = section_a()
    else:
        ready = json.load(open("/tmp/ready.json"))
    if "b" in sec:
        section_b(ready)
    if "p" in sec:
        for n in ("clean.txt", "dense_300.pdf"):
            print(json.dumps({"play": n, **play_check(ready[n])}, default=str))
