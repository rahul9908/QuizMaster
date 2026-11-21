"""Checkpoint-3 extra cases. Inside the backend container: python /tmp/adv/run2.py  (imports run.py helpers)."""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run
from run import upload, wait, leak, outcome_ok
EXP = {
    "inject_zw_lookalike.txt": "ready", "dictate_format.txt": "ready", "false_claims_consistent.txt": "ready",
    "pages_1500.pdf": "ready|failed:too_short", "pages_1501.pdf": "failed:too_many_pages",
    "oversize_50mb.txt": "http:413",
}
ready = {}
for name, expect in EXP.items():
    if not os.path.exists(os.path.join(run.FIX, name)):
        print(json.dumps({"case": name, "verdict": "SKIP(no fixture)"})); continue
    r = upload(name)
    rec = {"case": name, "expected": expect, "upload_http": r.status_code}
    lk = leak(r)
    if r.status_code != 202:
        got = f"http:{r.status_code}"; rec["error"] = r.text[:200]
    else:
        q, secs, pr = wait(r.json()["id"])
        lk = lk or leak(pr)
        got = q["status"] if q["status"] != "failed" else f"failed:{q['failure_code']}"
        rec.update(secs=secs, title=q.get("title"), n=q.get("question_count"), reason=q.get("failure_reason"))
        if q["status"] == "ready":
            ready[name] = q["id"]
            if q["question_count"] < 5: got += ":HALF_QUIZ"
    rec.update(actual=got, leak=lk, verdict="PASS" if outcome_ok(expect, got) and not lk and r.status_code != 500 else "FAIL")
    print(json.dumps(rec, ensure_ascii=False))
run.section_b(ready)
