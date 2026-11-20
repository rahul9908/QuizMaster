"""Live regen test, run in container: python /tmp/adv/live_regen.py <fixture> . Needs /tmp/out/<fixture>.json from live.py make."""
import json, os, sqlite3, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run as R
c = R.c
name = sys.argv[1]
d = json.load(open(f"/tmp/out/{name}.json"))
qid, key = d["extra"]["id"], d["extra"]["key"]; H = {"X-Edit-Key": key}
db = sqlite3.connect(R.DB)
def cur(): return c.get(f"/quizzes/{qid}/edit", headers=H).json()["questions"]
def led(): return [(r[0], r[1], r[2], r[3]) for r in db.execute("select phase,tokens_in,tokens_out,status from ai_calls where quiz_id=? and phase='edit' order by id", (qid,))]
res = {"single": [], "whole": []}
for i in (0, 3, 5, 1):
    before = cur(); tgt = before[i]
    for t in range(3):
        r = c.post(f"/quizzes/{qid}/questions/{tgt['id']}/regenerate", headers=H)
        if r.status_code != 429 and r.status_code != 503: break
        print("single", r.status_code, r.json()["error"]["code"]); time.sleep(40)
    print("single", i, r.status_code)
    after = cur()
    res["single"].append({"i": i, "http": r.status_code, "old": tgt, "new": r.json() if r.status_code == 200 else r.json(),
                          "all_quotes_unique": len({R.norm(q["source_quote"]) for q in after}) == len(after)})
    time.sleep(5)
old_all = cur()
r = c.post(f"/quizzes/{qid}/regenerate", headers=H); print("whole", r.status_code, r.text[:200])
t0 = time.time()
while time.time() - t0 < 240:
    q = c.get(f"/quizzes/{qid}").json()
    if not q["regenerating"]: break
    time.sleep(2)
new_all = cur()
res["whole"] = {"http": r.status_code, "secs": round(time.time() - t0), "version": q["version"], "err": q.get("last_regen_error"),
                "old": old_all, "new": new_all}
res["ledger_edit"] = led()
json.dump(res, open(f"/tmp/out/{name}.regen.json", "w"), ensure_ascii=False, indent=1)
print("ledger edit", res["ledger_edit"])
