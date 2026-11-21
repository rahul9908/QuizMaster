#!/bin/sh
# End-to-end smoke test against a running instance (stub or live). Needs only curl.
# Usage: BASE_URL=http://localhost:8080 ./scripts/smoke.sh
# Leaves nothing behind except two throwaway players; the quiz is deleted at the end.
# Live mode makes one real quiz (a few cents at most); use stub mode for free runs.
set -eu
BASE="${BASE_URL:-http://localhost:8080}/api"
T=$(mktemp -d); trap 'cd /; rm -rf "$T"' EXIT
cd "$T"  # relative upload path below: native Windows curl cannot read msys /tmp paths
N=0
ok()   { N=$((N+1)); printf '[%s] ok   %s\n' "$N" "$*"; }
fail() { printf '[%s] FAIL %s\n' "$((N+1))" "$*" >&2; [ -f "$T/body" ] && head -c 400 "$T/body" >&2 && echo >&2; exit 1; }
# call METHOD PATH EXPECTED_STATUS [curl args...]  -> body in $T/body
call() {
  m=$1; p=$2; want=$3; shift 3
  code=$(curl -s -o "$T/body" -w '%{http_code}' -X "$m" "$BASE$p" "$@") || fail "$m $p: no connection to $BASE"
  [ "$code" = "$want" ] || fail "$m $p: expected $want, got $code"
}
# field NAME -> first string value of "NAME":"..." in the last body
field() { sed -n "s/.*\"$1\":\"\([^\"]*\)\".*/\1/p" "$T/body" | head -n 1; }
rnd() { LC_ALL=C tr -dc 'a-z' </dev/urandom | head -c "$1"; }
J='Content-Type: application/json'

call GET /health 200
grep -q '"status":"ok"' "$T/body" || fail "health is not ok"
ok "health: $(sed -n 's/.*"ai_mode":"\([a-z]*\)".*/\1/p' "$T/body") mode"

S=$(rnd 8)
P1="smoke_$S"; P2="smokeb_$S"
call POST /players 201 -H "$J" -d "{\"username\":\"$P1\"}"; K1=$(field player_key); [ -n "$K1" ] || fail "no player_key"
call POST /players 201 -H "$J" -d "{\"username\":\"$P2\"}"; K2=$(field player_key); [ -n "$K2" ] || fail "no player_key"
ok "created players $P1 (uploader) and $P2 (player)"

# A short real document (the AI refuses gibberish), plus a unique line: the library refuses duplicate documents.
DOC="smoke_$S.txt"
echo "Smoke test run $S." > "$DOC"
cat >> "$DOC" <<'TXT'
The water cycle moves water between the oceans, the air and the land.
Evaporation happens when sunlight warms the ocean and turns liquid water into vapour.
Condensation happens when that vapour cools high in the sky and forms clouds of tiny droplets.
Precipitation falls from the clouds as rain, snow, sleet or hail.
Rivers carry rainwater downhill until it reaches a lake or the sea.
Some rainwater soaks into the soil and becomes groundwater stored in rock layers called aquifers.
Plants pull water from the soil through their roots and release vapour through their leaves, a process called transpiration.
Glaciers store fresh water as ice for hundreds or even thousands of years.
About ninety-seven percent of the water on Earth is salty seawater.
Most of the remaining fresh water is frozen in ice sheets at the poles.
The sun provides the energy that drives the whole water cycle.
TXT
call POST /quizzes 202 -H "X-Player-Key: $K1" -F "username=$P1" -F "file=@$DOC;type=text/plain"
QID=$(field id); EK=$(field edit_key); [ -n "$QID" ] && [ -n "$EK" ] || fail "upload gave no id/edit_key"
ok "uploaded document as quiz $QID"

tries=0
while :; do
  call GET "/quizzes/$QID" 200
  st=$(field status)
  [ "$st" = "ready" ] && break
  [ "$st" = "failed" ] && fail "quiz failed: $(field failure_code)"
  tries=$((tries+1)); [ $tries -le 90 ] || fail "quiz still $st after 90 s"
  sleep 1
done
ok "quiz ready"

call POST "/quizzes/$QID/attempts" 201 -H "$J" -H "X-Player-Key: $K2" -d "{\"username\":\"$P2\",\"quizmaster_id\":\"deadpan\"}"
AID=$(field attempt_id); TOK=$(field attempt_token); [ -n "$AID" ] && [ -n "$TOK" ] || fail "no attempt id/token"
QIDS=$(grep -o '"qn_[0-9a-f]*"' "$T/body" | tr -d '"' | sort -u)
NQ=$(printf '%s\n' "$QIDS" | wc -l | tr -d ' ')
[ "$NQ" -ge 5 ] || fail "expected at least 5 questions, got $NQ"
if grep -q '"correct_index"\|"source_quote"' "$T/body"; then fail "attempt start leaked the answer"; fi
ok "$P2 started attempt $AID with $NQ questions"

FIRST=$(printf '%s\n' "$QIDS" | head -n 1)
call POST "/attempts/$AID/questions/$FIRST/hint" 200 -H "X-Attempt-Token: $TOK"
ok "hint used (hints remaining: $(sed -n 's/.*"hints_remaining":\([0-9]*\).*/\1/p' "$T/body"))"

for q in $QIDS; do
  call POST "/attempts/$AID/answers" 200 -H "$J" -H "X-Attempt-Token: $TOK" -d "{\"question_id\":\"$q\",\"selected_index\":0}"
done
ok "answered all $NQ questions"

call POST "/attempts/$AID/finish" 200 -H "X-Attempt-Token: $TOK"
CORRECT=$(sed -n 's/.*"correct":\([0-9]*\).*/\1/p' "$T/body")
grep -q "\"total\":$NQ" "$T/body" || fail "finish total is not $NQ"
grep -q '"hints_used":1' "$T/body" || fail "finish does not show 1 hint used"
ok "finished: $CORRECT/$NQ correct"

call GET "/quizzes/$QID/leaderboard" 200
grep -q "\"username\":\"$P2\"" "$T/body" || fail "$P2 missing from the quiz leaderboard"
ok "$P2 is on the quiz leaderboard"

call DELETE "/quizzes/$QID" 204 -H "X-Edit-Key: $EK"
call GET "/quizzes/$QID" 404
ok "quiz deleted with the edit key"
echo "Smoke test passed ($N steps)."
