"""Host-side container test for section C (checkpoint 3). Needs a throwaway compose project whose backend is in
LIVE mode with a dummy key and openrouter.ai pinned to 127.0.0.1 (connection refused) and AI_RETRY_BACKOFF_S=15,
so a generation takes ~30 s to fail. No request ever reaches a real provider.
Usage: python c_container.py [container=qm_aiqa-backend-1] [port=8093]
Checks: (1) backend restart mid-generation -> failed/interrupted + retryable, no half quiz, nothing stuck in
processing; (2) provider down for the whole generation -> failed/ai_unavailable + retryable, no questions."""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

CT = sys.argv[1] if len(sys.argv) > 1 else "qm_aiqa-backend-1"
BASE = f"http://127.0.0.1:{sys.argv[2] if len(sys.argv) > 2 else 8093}/api"
CRLF = chr(13) + chr(10)
TEXT = ("Mitochondria generate most of the chemical energy needed by the cell. The nucleus stores genetic material "
        "inside a double membrane. Ribosomes translate messenger RNA into proteins that fold. The Golgi apparatus "
        "sorts and packages proteins before shipment. Lysosomes contain digestive enzymes that break down worn-out "
        "organelles. Chloroplasts capture sunlight for photosynthesis in plant cells. The cytoskeleton gives the cell "
        "its shape and helps it move. The plasma membrane controls what enters and leaves the cell. Vacuoles store "
        "water and maintain turgor pressure. Peroxisomes neutralize hydrogen peroxide produced by metabolism. ")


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


def upload(user, key, text):
    b = uuid.uuid4().hex
    parts = (f"--{b}{CRLF}Content-Disposition: form-data; name=\"username\"{CRLF}{CRLF}{user}{CRLF}"
             f"--{b}{CRLF}Content-Disposition: form-data; name=\"file\"; filename=\"n.txt\"{CRLF}"
             f"Content-Type: text/plain{CRLF}{CRLF}{text}{CRLF}--{b}--{CRLF}").encode()
    return call("POST", "/quizzes", raw=parts, ctype=f"multipart/form-data; boundary={b}", headers={"X-Player-Key": key})


def restart():
    subprocess.run(["docker", "restart", "-t", "0", CT], check=True, capture_output=True)
    for _ in range(80):
        try:
            if call("GET", "/health")[0] == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit("backend did not come back")


def wait(qid, t=120):
    end = time.time() + t
    q = {}
    while time.time() < end:
        s, q = call("GET", f"/quizzes/{qid}")
        if q["status"] != "processing":
            return q
        time.sleep(1)
    return q


def verdict(name, ok, detail):
    print(json.dumps({"case": name, "verdict": "PASS" if ok else "FAIL", "detail": detail}))


user = "qa_c_" + uuid.uuid4().hex[:6]
s, p = call("POST", "/players", body={"username": user})
key = p["player_key"]

# (1) restart mid-generation
s, up1 = upload(user, key, TEXT + "alpha " + uuid.uuid4().hex)
time.sleep(5)
_, mid = call("GET", f"/quizzes/{up1['id']}")
restart()
q1 = wait(up1["id"], 20)
verdict("restart mid-generation", mid["status"] == "processing" and q1["status"] == "failed"
        and q1["failure_code"] == "interrupted" and q1.get("question_count", 0) == 0,
        {"before": mid["status"], "after": q1["status"], "code": q1.get("failure_code"), "reason": q1.get("failure_reason")})
rs, rr = call("POST", f"/quizzes/{up1['id']}/retry", headers={"X-Edit-Key": up1["edit_key"]})
verdict("interrupted quiz is retryable", rs == 202, {"retry_http": rs})

# (2) provider down for the whole generation
s, up2 = upload(user, key, TEXT + "beta " + uuid.uuid4().hex)
t0 = time.time()
q2 = wait(up2["id"], 150)
verdict("provider down during generation", q2["status"] == "failed" and q2["failure_code"] == "ai_unavailable"
        and q2.get("question_count", 0) == 0,
        {"after_s": round(time.time() - t0), "status": q2["status"], "code": q2.get("failure_code"),
         "reason": q2.get("failure_reason")})
_, lib = call("GET", "/quizzes")
stuck = [x for x in (lib.get("quizzes") if isinstance(lib, dict) else lib) if x["status"] == "processing"]
_, costs = call("GET", "/costs")
verdict("nothing stuck in processing; costs endpoint ok", not stuck, {"stuck": len(stuck), "costs": json.dumps(costs)[:300]})
