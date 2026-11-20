"""Live-model driver. Runs INSIDE the container: python /tmp/adv/live.py make <fixture> [...] | regen <fixture>
Dumps full quiz (questions, hints, persona lines, ledger) as JSON to /tmp/out/<name>.json. Never prints keys."""
import json, os, sqlite3, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run as R
c = R.c
os.makedirs("/tmp/out", exist_ok=True)

def dump(qid, key, name, extra=None):
    db = sqlite3.connect(R.DB); db.row_factory = sqlite3.Row
    qs = c.get(f"/quizzes/{qid}/edit", headers={"X-Edit-Key": key}).json()
    q = c.get(f"/quizzes/{qid}").json()
    pl = [dict(r) for r in db.execute("select * from persona_lines where quiz_id=?", (qid,))]
    led = [dict(r) for r in db.execute("select phase,model,tokens_in,tokens_out,cost_usd,cost_source,status,created_at from ai_calls where quiz_id=? order by id", (qid,))]
    out = {"quiz": q, "edit": qs, "persona": pl, "ledger": led, "extra": extra}
    json.dump(out, open(f"/tmp/out/{name}.json", "w"), ensure_ascii=False, indent=1)
    return out

def make(name, tag=None):
    for attempt in range(3):
        r = R.upload(name); j = r.json()
        if r.status_code != 202: print(name, r.status_code, j); return None
        q, t, _ = R.wait(j["id"], 240)
        if q["status"] == "ready" or q.get("failure_code") not in ("ai_unavailable",): break
        print(name, "ai_unavailable, backoff 45s"); time.sleep(45)
    print(name, q["status"], q.get("failure_code"), q.get("failure_reason"), f"{t}s", q.get("title"))
    key = j.get("edit_key")
    out = dump(j["id"], key, tag or name, {"seconds": t, "id": j["id"], "key": key})
    print(" ledger:", [(l["phase"], l["tokens_in"], l["tokens_out"], l["cost_usd"], l["status"]) for l in out["ledger"]])
    return j["id"], key

if __name__ == "__main__":
    if sys.argv[1] == "make":
        for n in sys.argv[2:]:
            make(n); time.sleep(5)
