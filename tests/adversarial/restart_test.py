"""Host-side: restart the stub container during (a) whole-quiz regeneration, (b) first generation.
Usage: python restart_test.py [container=qm-review-qa] [port=8102]. Needs docker CLI + dense_300.pdf fixture."""
import json
import os
import subprocess
import sys
import time
import urllib.request
import uuid

CT = sys.argv[1] if len(sys.argv) > 1 else "qm-review-qa"
BASE = f"http://127.0.0.1:{sys.argv[2] if len(sys.argv) > 2 else 8102}/api"
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def call(method, path, body=None, headers=None, raw=None, ctype=None):
    h = dict(headers or {})
    data = raw
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    if ctype:
        h["Content-Type"] = ctype
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def upload(name):
    b = uuid.uuid4().hex
    blob = open(os.path.join(FIX, name), "rb").read()
    raw = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
           f"Content-Type: application/octet-stream\r\n\r\n").encode() + blob + f"\r\n--{b}--\r\n".encode()
    return call("POST", "/quizzes", raw=raw, ctype=f"multipart/form-data; boundary={b}")


def restart():
    subprocess.run(["docker", "restart", "-t", "0", CT], check=True, capture_output=True)
    for _ in range(60):
        try:
            if call("GET", "/health")[0] == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit("backend did not come back")


def wait(qid, key=None, t=60):
    end = time.time() + t
    while time.time() < end:
        s, q = call("GET", f"/quizzes/{qid}")
        if q["status"] != "processing" and not q["regenerating"]:
            return q
        time.sleep(0.3)
    return q


def out(case, expected, actual, ok):
    print(json.dumps({"case": case, "expected": expected, "actual": actual, "verdict": "PASS" if ok else "FAIL"}))


# (a) restart during whole-quiz regeneration
s, j = upload("dense_300.pdf")
qid, key = j["id"], j["edit_key"]
q = wait(qid)
H = {"X-Edit-Key": key}
_, before = call("GET", f"/quizzes/{qid}/edit", headers=H)
call("POST", "/players", {"username": "restartqa"})
_, att = call("POST", f"/quizzes/{qid}/attempts", {"username": "restartqa"})
s, r = call("POST", f"/quizzes/{qid}/regenerate", headers=H)
_, mid = call("GET", f"/quizzes/{qid}")
restart()
q = wait(qid)
_, after = call("GET", f"/quizzes/{qid}/edit", headers=H)
same = [x["id"] for x in after["questions"]] == [x["id"] for x in before["questions"]]
out("restart during whole regen", "status ready, regenerating false, old version intact, reason recorded (not stuck)",
    {"regen_http": s, "regenerating_before_restart": mid["regenerating"], "status": q["status"], "regenerating": q["regenerating"],
     "version": q["version"], "last_regen_error": q["last_regen_error"], "old_questions_intact": same},
    q["status"] == "ready" and not q["regenerating"] and same and (q["version"] == 1 and bool(q["last_regen_error"]) or q["version"] == 2))
s, res = call("GET", f"/attempts/{att['attempt_id']}", headers={"X-Attempt-Token": att["attempt_token"]})
out("in-progress attempt survives restart", "200 with snapshot", s, s == 200)
s, st = call("POST", f"/quizzes/{qid}/attempts", {"username": "restartqa"})
out("new attempt after restart", "201", s, s == 201)
s, r = call("POST", f"/quizzes/{qid}/regenerate", headers=H)
q = wait(qid)
out("regen works again after restart (no manual cleanup)", "202 then version +1, error cleared",
    {"http": s, "version": q["version"], "err": q["last_regen_error"]}, s == 202 and not q["last_regen_error"])
# (b) restart during first generation
s, j = upload("dense_300.pdf")
qid2 = j["id"]
restart()
q = wait(qid2)
out("restart during first generation", "failed/interrupted with reason (or ready if it finished), never processing",
    {"status": q["status"], "code": q["failure_code"], "reason": q["failure_reason"]},
    q["status"] == "failed" and q["failure_code"] == "interrupted" or q["status"] == "ready")
s, a = call("POST", f"/quizzes/{qid2}/attempts", {"username": "restartqa"})
out("interrupted quiz not playable", "409 QUIZ_NOT_READY (or 201 if finished)", s, s in (409, 201) and (q["status"] == "ready") == (s == 201))
