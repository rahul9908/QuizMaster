# The Quizmaster API (v1 contract)

The frontend builds only against this file. Any API change updates this file in the same task.

## Setup

- One origin. The browser talks only to the frontend container at `http://localhost:8080`; it proxies `/api/*` to `backend:8000`. No CORS headers are sent.
- Base path: **`/api`**. The backend mounts its routes under `/api` itself, so the proxy forwards paths unchanged.
- JSON in and out (`Content-Type: application/json`), except the upload (`multipart/form-data`).
- IDs are opaque strings. Timestamps are ISO 8601 UTC (`2026-11-20T05:22:00Z`). Money is USD as a number.
- No passwords. A player is just a username. See [Identity](#identity) for how attempts are protected.

## Error format

Every non-2xx response, including validation errors and unhandled exceptions, has this shape. It never contains stack traces or provider error text.

```json
{ "error": { "code": "HINT_LIMIT_REACHED", "message": "You have used all 3 hints for this quiz.", "details": {} } }
```

`details` is optional. 429 responses also send a `Retry-After` header (seconds) and `details.retry_after_seconds`.

| HTTP | code | When |
|---|---|---|
| 400 | `FILE_REJECTED` | Upload refused on receipt. `details.reason`: `bad_content` (bytes don't match extension), `empty` |
| 400 | `BAD_REQUEST` | Malformed request the framework can't parse (e.g. broken multipart body) |
| 404 | `NOT_FOUND` | Unknown route |
| 404 | `PLAYER_NOT_FOUND` | Username has no player |
| 404 | `QUIZ_NOT_FOUND` | Unknown quiz id |
| 404 | `ATTEMPT_NOT_FOUND` | Unknown attempt id **or** missing/wrong `X-Attempt-Token` (same response on purpose: no existence oracle) |
| 404 | `QUESTION_NOT_FOUND` | Question id not in this attempt's quiz |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method for a known route |
| 408 | `REQUEST_TIMEOUT` | Upload body not fully received within `UPLOAD_TIMEOUT_S` |
| 409 | `QUIZ_NOT_READY` | Quiz is `processing` or `failed`. `details.status` |
| 409 | `ATTEMPT_EXISTS` | Player already has an attempt for this quiz (only one is allowed) |
| 409 | `ATTEMPT_FINISHED` | Answer or hint after the attempt was finished |
| 409 | `ALREADY_ANSWERED` | Question already answered in this attempt |
| 409 | `HINT_LIMIT_REACHED` | 3 hints already used in this quiz |
| 409 | `QUESTION_ALREADY_ANSWERED` | Hint requested for an answered question |
| 413 | `FILE_TOO_LARGE` | Upload exceeds `UPLOAD_MAX_MB` |
| 415 | `FILE_REJECTED` | Unsupported type. `details.reason`: `bad_extension` |
| 422 | `VALIDATION_ERROR` | Bad body/params. `details.fields`: `[{"field": "username", "issue": "..."}]` |
| 422 | `INVALID_USERNAME` | Username fails normalization rules. `details.issue` |
| 429 | `RATE_LIMITED` | Per-IP limit hit. `details.limit` (e.g. `uploads`) |
| 429 | `GENERATION_QUEUE_FULL` | Too many quizzes generating/queued |
| 500 | `INTERNAL_ERROR` | Anything unexpected (logged server-side, generic message) |
| 503 | `AI_UNAVAILABLE` | Provider down/timing out when a call is needed, or the AI module failed to load (then `/api/quizmasters`, upload, starting an attempt and the cost endpoints return this; `/api/health` still answers with `ai_mode: stub`, `generation_available: false`) |
| 503 | `BUDGET_EXHAUSTED` | Spending guard refuses new AI work. `details.provider` |

### Quiz failure codes

Content problems are found during background processing, so they arrive as a `failed` quiz, not an HTTP error. `failure_code` + human `failure_reason`:

| failure_code | Meaning |
|---|---|
| `scanned` | PDF has no text layer |
| `encrypted` | PDF is password-protected |
| `corrupt` | File can't be parsed |
| `empty` | No usable text |
| `too_many_pages` | Over `MAX_PDF_PAGES` |
| `too_few_questions` | Fewer than 5 valid questions after validation and one retry |
| `ai_unavailable` | Provider failed during generation |
| `budget_exhausted` | Budget guard stopped generation |
| `interrupted` | Server restarted mid-processing ("interrupted, please re-upload") |
| `internal_error` | Unexpected server-side bug during generation (details only in server logs) |

## Limits (env-configurable)

| Env var | Default | Meaning |
|---|---|---|
| `UPLOAD_MAX_MB` | `10` | Max upload size (checked while streaming; 413 beyond) |
| `MAX_PDF_PAGES` | `300` | Max PDF pages |
| `ALLOWED_EXTENSIONS` | `pdf,txt` | Also checked against content (`%PDF-` magic; TXT must decode as UTF-8 or fallback encoding) |
| `UPLOAD_TIMEOUT_S` | `60` | Seconds allowed to receive the whole upload body; slower → 408 `REQUEST_TIMEOUT`. A queue slot is reserved only after the file is fully received and validated |
| `UPLOAD_RATE_LIMIT` | `5/hour` | Uploads per client IP |
| `PLAYER_CREATE_RATE_LIMIT` | `30/hour` | Player creations per client IP |
| `MAX_CONCURRENT_GENERATIONS` | `2` | Quizzes generating at once |
| `GENERATION_QUEUE_MAX` | `10` | Waiting uploads beyond that; more → 429 `GENERATION_QUEUE_FULL` |
| `HINTS_PER_QUIZ` | `3` | Hints per player per quiz |
| `ATTEMPTS_PER_IP_PER_QUIZ` | `2` | Attempts (across all usernames) one client IP may start per quiz; more → 429 `RATE_LIMITED` with `details.limit: "attempts"`. Makes the "throwaway name to learn answers" trick harder; not airtight (no auth per the brief) |
| `OPENROUTER_BUDGET_USD` | `1.00` | Local spend cap for OpenRouter (owned by ai-agent) |
| `XAI_BUDGET_USD` | `0` | Local spend cap for xAI (voice not built) |
| `AI_MODE` | auto | `stub` forces stub; otherwise `live` when a key is set |
| `DB_PATH` | `/data/quizmaster.db` | SQLite file (on the named volume) |
| `UPLOAD_DIR` | `/data/uploads` | Stored uploads (on the named volume) |
| `TRUSTED_PROXIES` | empty (compose sets `frontend`) | Comma list of IPs/hostnames whose `X-Forwarded-For` is trusted |

Rate-limit values use the form `N/second`, `N/minute`, `N/hour` or `N/day`.

Client IP = the socket peer, or the last `X-Forwarded-For` entry when the peer is in `TRUSTED_PROXIES` (the frontend proxy). XFF from anyone else is ignored. The attempts-per-IP limit is permanent for that quiz, so its 429 sends `Retry-After: 86400` only because every 429 must carry one.

## Identity

- **Player** = normalized username. Anyone who types the same name is that player (accepted limitation: no passwords per the brief).
- **Attempt**: `POST /api/quizzes/{id}/attempts` returns `attempt_id` and a random `attempt_token` (shown once, stored server-side as a hash). Every answer, hint, finish and resume call must send header `X-Attempt-Token: <token>`. The frontend keeps it in `localStorage` keyed by attempt id. Knowing someone's username does not let you answer or spend hints in their attempt.
- One attempt per player per quiz (DB `UNIQUE(player_id, quiz_id)`); it is the one that counts. A lost token means that attempt can't be continued; the player cannot start another.

### Username rules

1. Unicode NFKC normalize, trim whitespace, case-fold.
2. Result must match `^[a-z0-9_-]{3,20}$`.

Failures → 422 `INVALID_USERNAME` with `details.issue`: `too_short`, `too_long`, `bad_characters`. The normalized form is what's stored and displayed.

---

## Endpoints

### GET /api/health

```json
200 { "status": "ok", "ai_mode": "stub", "generation_available": true }
```
`ai_mode`: `live | stub`. `generation_available` is false when the budget guard would refuse a new quiz.

### GET /api/quizmasters
The characters a player can choose when starting an attempt. Persona affects only the intro, answer reactions and verdict. Questions, options and hints are identical for every player, so scores stay comparable.
```json
200 { "quizmasters": [
  { "id": "archivist", "name": "The Archivist", "tagline": "A theatrical librarian who treats every document as a sacred tome." },
  { "id": "quizbeard", "name": "Captain Quizbeard", "tagline": "A pirate quiz-show host hunting treasure in your document." },
  { "id": "deadpan", "name": "Professor Deadpan", "tagline": "A dry, unimpressed lecturer. Praise must be earned." }
], "default": "deadpan" }
```

### POST /api/players
Create or fetch a player. Idempotent.

Request `{ "username": "  Rahul_01 " }`
```json
201 (created) / 200 (existing)
{ "username": "rahul_01", "created_at": "2026-11-20T05:30:00Z" }
```
Errors: 422 `INVALID_USERNAME`, 422 `VALIDATION_ERROR`, 429 `RATE_LIMITED`.

### GET /api/players/{username}
`{username}` is normalized server-side before lookup.
```json
200 {
  "username": "rahul_01",
  "total_correct": 14,
  "quizzes_played": 2,
  "attempts": [
    { "attempt_id": "a_1b2c", "quiz_id": "q_8f3a", "quiz_title": "biology.pdf", "correct": 7, "total": 8, "hints_used": 2, "finished": true, "started_at": "...", "counts_for_leaderboard": true }
  ]
}
```
`counts_for_leaderboard` is `false` when the attempt was played from the same client IP that uploaded the quiz; such attempts are still listed and playable, but are excluded from `total_correct` and the leaderboard.
Errors: 404 `PLAYER_NOT_FOUND`, 422 `INVALID_USERNAME`.

### POST /api/quizzes
Upload a document. `multipart/form-data`, one field `file`. Returns immediately; processing runs in the background.
```json
202 { "id": "q_8f3a", "status": "processing" }
```
Errors: 400/415 `FILE_REJECTED`, 408 `REQUEST_TIMEOUT`, 413 `FILE_TOO_LARGE`, 422 `VALIDATION_ERROR` (no `file` field), 429 `RATE_LIMITED`, 429 `GENERATION_QUEUE_FULL`, 503 `BUDGET_EXHAUSTED` (live mode, guard already refusing), 503 `AI_UNAVAILABLE`.

The quiz `title` starts as the sanitized filename and becomes the generated title once `ready`.

The original filename is used only for display (sanitized); the stored file gets a server-generated name.

### GET /api/quizzes
Library, newest first.
```json
200 { "quizzes": [ <Quiz>, ... ] }
```

### GET /api/quizzes/{quiz_id}
Status poll (frontend polls every ~2 s while `processing`).
```json
200 <Quiz>
```
Errors: 404 `QUIZ_NOT_FOUND`.

`Quiz` object (never contains questions, answers, or hints):
```json
{
  "id": "q_8f3a",
  "title": "biology.pdf",
  "source_filename": "biology.pdf",
  "source_type": "pdf",
  "location_type": "page",
  "status": "ready",
  "failure_code": null,
  "failure_reason": null,
  "question_count": 8,
  "ai_mode": "stub",
  "created_at": "2026-11-20T05:31:00Z"
}
```
`source_type`: `pdf | txt`. `location_type`: `page` (pdf) | `lines` (txt). `status`: `processing | ready | failed`. `question_count` is 0 unless `ready`. `ai_mode` = mode the quiz was generated in.

### POST /api/quizzes/{quiz_id}/attempts
Start the player's (single) attempt.

Request `{ "username": "rahul_01", "quizmaster_id": "deadpan" }` (`quizmaster_id` optional, defaults to `default` from `/api/quizmasters`; fixed for the whole attempt)
```json
201 {
  "attempt_id": "a_51c2",
  "attempt_token": "x3J...43 chars",
  "quiz_id": "q_8f3a",
  "quizmaster": { "id": "deadpan", "name": "Professor Deadpan", "intro": "<in-character intro line>" },
  "hints_total": 3,
  "hints_remaining": 3,
  "questions": [
    {
      "id": "qn_1",
      "number": 1,
      "text": "Which organelle produces most of a cell's ATP?",
      "options": ["Ribosome", "Mitochondrion", "Golgi body", "Lysosome"],
      "source_location": { "type": "page", "page": 12 }
    },
    {
      "id": "qn_2",
      "number": 2,
      "text": "...",
      "options": ["...", "...", "...", "..."],
      "source_location": { "type": "lines", "start": 40, "end": 44 }
    }
  ]
}
```
Never included: correct index, source quote, hints, reactions.
Errors: 404 `QUIZ_NOT_FOUND`, 404 `PLAYER_NOT_FOUND`, 409 `QUIZ_NOT_READY`, 409 `ATTEMPT_EXISTS`, 422 `INVALID_USERNAME`, 422 `VALIDATION_ERROR` (unknown `quizmaster_id`), 429 `RATE_LIMITED` (`details.limit: "attempts"`).

### GET /api/attempts/{attempt_id}
Resume after a page reload. Header `X-Attempt-Token`.
```json
200 {
  "attempt_id": "a_51c2",
  "quiz_id": "q_8f3a",
  "username": "rahul_01",
  "finished": false,
  "quizmaster": { "id": "deadpan", "name": "...", "intro": "..." },
  "hints_total": 3,
  "hints_remaining": 1,
  "questions": [
    { "id": "qn_1", "number": 1, "text": "...", "options": ["..."], "source_location": { "type": "page", "page": 12 },
      "hints": [ { "level": 1, "text": "..." } ],
      "answer": { "selected_index": 1, "correct": true, "correct_index": 1, "source_quote": "...", "reaction": "..." } },
    { "id": "qn_2", "number": 2, "text": "...", "options": ["..."], "source_location": { "type": "lines", "start": 40, "end": 44 },
      "hints": [ { "level": 1, "text": "..." } ],
      "answer": null }
  ]
}
```
Only already-spent hints and already-answered results appear. Questions left unanswered at finish keep `answer: null` (their correct answer is never revealed).
Errors: 404 `ATTEMPT_NOT_FOUND`.

### POST /api/attempts/{attempt_id}/answers
Header `X-Attempt-Token`. Questions may be answered in any order, once each. Correctness is decided server-side; any `correct`/`score` field in the body is ignored.

Request `{ "question_id": "qn_1", "selected_index": 1 }` (`selected_index` 0–3)
```json
200 {
  "question_id": "qn_1",
  "selected_index": 1,
  "correct": true,
  "correct_index": 1,
  "source_quote": "Mitochondria generate most of the cell's supply of ATP...",
  "source_location": { "type": "page", "page": 12 },
  "reaction": "<in-character reaction line>",
  "answered_count": 1,
  "question_count": 8
}
```
Errors: 404 `ATTEMPT_NOT_FOUND`, 404 `QUESTION_NOT_FOUND`, 409 `ALREADY_ANSWERED` (DB `UNIQUE(attempt_id, question_id)`), 409 `ATTEMPT_FINISHED`, 422 `VALIDATION_ERROR`.

### POST /api/attempts/{attempt_id}/questions/{question_id}/hint
Header `X-Attempt-Token`. No body. Spends one hint and returns the **next** level (1 → 2 → 3, vague → specific) for that question only. Free (no score penalty). Spend and reveal happen in one transaction; the 3-per-quiz cap is enforced by a DB constraint, so concurrent requests can't exceed it.
```json
200 { "question_id": "qn_2", "level": 1, "text": "Think about where the cell burns sugar.", "hints_remaining": 2 }
```
Errors: 404 `ATTEMPT_NOT_FOUND`, 404 `QUESTION_NOT_FOUND`, 409 `HINT_LIMIT_REACHED`, 409 `QUESTION_ALREADY_ANSWERED`, 409 `ATTEMPT_FINISHED`.

(All 3 levels of one question = all 3 hints, so `HINT_LIMIT_REACHED` also covers "no more levels".)

### POST /api/attempts/{attempt_id}/finish
Header `X-Attempt-Token`. No body. Unanswered questions count as wrong and lock. Idempotent: calling again returns the same result.
```json
200 {
  "attempt_id": "a_51c2",
  "quiz_id": "q_8f3a",
  "correct": 7,
  "total": 8,
  "hints_used": 2,
  "verdict": "<in-character verdict line>",
  "finished_at": "2026-11-20T05:40:00Z"
}
```
Errors: 404 `ATTEMPT_NOT_FOUND`.

### GET /api/leaderboard
Query: `limit` (1–100, default 50).
```json
200 { "entries": [
  { "rank": 1, "username": "rahul_01", "total_correct": 14, "quizzes_played": 2 }
] }
```
`total_correct` = correct answers across each player's single attempt per quiz (counted as answered, finished or not), excluding attempts made from the quiz uploader's IP. Players with only excluded attempts are not listed. `quizzes_played` = counted attempts started (the player page counts all attempts). Order: `total_correct` desc, `quizzes_played` asc, `username` asc. Equal (`total_correct`, `quizzes_played`) share a rank.

### GET /api/quizzes/{quiz_id}/cost
What one quiz cost, from the provider-reported ledger.
```json
200 {
  "quiz_id": "q_8f3a",
  "ai_mode": "live",
  "make": { "total_usd": 0.0042, "calls": 2, "by_provider": { "openrouter": 0.0042, "xai": 0 } },
  "play": { "total_usd": 0, "calls": 0, "by_provider": { "openrouter": 0, "xai": 0 } },
  "total_usd": 0.0042
}
```
`play` is normally 0: hints and persona lines are generated with the quiz, so playing makes no AI calls. Stub-mode quizzes report 0.
Errors: 404 `QUIZ_NOT_FOUND`.

### GET /api/costs
Overall spend against budget.
```json
200 {
  "ai_mode": "live",
  "providers": [
    { "provider": "openrouter", "spent_usd": 0.031, "budget_usd": 1.0, "provider_reported_remaining_usd": 4.2,
      "remaining_usd": 0.969, "blocked": false },
    { "provider": "xai", "spent_usd": 0, "budget_usd": 0, "provider_reported_remaining_usd": null,
      "remaining_usd": 0, "blocked": true }
  ],
  "quizzes_made": 7,
  "avg_make_usd": 0.0044
}
```
`remaining_usd` = min(local budget − spent, provider-reported remaining when known). `blocked` = guard refuses new calls.

---

## Not in v1

- Voice: xAI speech is a possible later addition. No endpoint now.
- Quiz deletion, practice replays, auth/passwords.
