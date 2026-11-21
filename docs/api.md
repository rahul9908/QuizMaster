# The Quizmaster API (v2, user-approved)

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
{ "error": { "code": "HINT_LIMIT_REACHED", "message": "You have used all 3 hints for this attempt.", "details": {} } }
```

`details` is optional. 429 responses also send a `Retry-After` header (seconds) and `details.retry_after_seconds`.

| HTTP | code | When |
|---|---|---|
| 400 | `FILE_REJECTED` | Upload refused on receipt. `details.reason`: `bad_content` (bytes don't match extension), `empty` |
| 400 | `BAD_REQUEST` | Malformed request the framework can't parse (e.g. broken multipart body) |
| 404 | `NOT_FOUND` | Unknown route |
| 404 | `PLAYER_NOT_FOUND` | Username has no player |
| 404 | `QUIZ_NOT_FOUND` | Unknown quiz id. Also returned by every owner endpoint for a missing/wrong `X-Edit-Key` (same response on purpose: no oracle) |
| 404 | `ATTEMPT_NOT_FOUND` | Unknown attempt id **or** missing/wrong `X-Attempt-Token` (same response on purpose: no existence oracle) |
| 404 | `QUESTION_NOT_FOUND` | Question id not in this attempt's quiz. On owner endpoints: not a *current* question of the quiz; `details.reason: "superseded"` when the id existed but was replaced by another edit (reload the editor) |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method for a known route |
| 408 | `REQUEST_TIMEOUT` | Upload body not fully received within `UPLOAD_TIMEOUT_S` |
| 409 | `QUIZ_NOT_READY` | Quiz is `processing` or `failed`. `details.status` |
| 409 | `QUIZ_NOT_RETRYABLE` | `POST .../retry` on a failed quiz whose `failure_code` can't be fixed by retrying (`details.failure_code`), or whose stored file is gone (`details.reason: "file_missing"`) |
| 409 | `NO_UNUSED_CONTENT` | Single-question regeneration: "No unused passages left in the document." |
| 409 | `QUIZ_BUSY` | Owner edit/regeneration refused. `details.status`: `regenerating` (whole-quiz regeneration running) or `editing` (another question edit on this quiz is in flight; retry in a moment) |
| 409 | `ATTEMPT_FINISHED` | Answer or hint after the attempt was finished |
| 409 | `ALREADY_ANSWERED` | Question already answered in this attempt |
| 409 | `HINT_LIMIT_REACHED` | 3 hints already used in this attempt |
| 409 | `QUESTION_ALREADY_ANSWERED` | Hint requested for an answered question |
| 413 | `FILE_TOO_LARGE` | Upload exceeds `UPLOAD_MAX_MB` |
| 415 | `FILE_REJECTED` | Unsupported type. `details.reason`: `bad_extension` |
| 422 | `VALIDATION_ERROR` | Bad body/params. `details.fields`: `[{"field": "username", "issue": "..."}]` |
| 422 | `INVALID_QUESTION` | Hand edit failed validation. `details.issues`: list of every problem found, from `quote_not_found`, `bad_options` (need 4 distinct non-empty), `bad_correct_index` (0-3), `hint_reveals_answer`, `bad_hints` (need 3 hints), `empty_text`, `too_long` (also for an over-length `text`/`source_quote`), `duplicate_question` (same text or source quote as another current question) |
| 422 | `INVALID_USERNAME` | Username fails normalization rules. `details.issue` |
| 409 | `DUPLICATE_DOCUMENT` | Upload of a file already in the library (same bytes). `details`: `quiz_id`, `title`, `status` of that quiz (its original when it is itself a refused copy). Nothing is generated |
| 429 | `RATE_LIMITED` | Limit hit. `details.limit`: `uploads`, `uploads_daily` (per client IP), `ai_jobs` (all clients together), `players`, `attempt_starts`, `regenerations` (per quiz), `regenerations_ip`, `regenerations_daily` (per client IP), `retry_requests`, `notifications`, `speech`, `chat_attempt` (this attempt's chat questions are used up; `details.reply` is the quizmaster's line to show), `chat` (per client IP), `chat_global` (all clients) |
| 429 | `GENERATION_QUEUE_FULL` | Too many quizzes generating/queued |
| 409 | `USERNAME_TAKEN` | The username was claimed by another browser (missing or wrong `X-Player-Key`) |
| 409 | `ATTEMPT_NOT_FINISHED` | Chat with the quizmaster opens only after the attempt is finished |
| 429 | `TOO_MANY_IN_PROGRESS` | This client IP already has `GENERATIONS_PER_IP` jobs generating or waiting |
| 500 | `INTERNAL_ERROR` | Anything unexpected (logged server-side, generic message) |
| 503 | `AI_UNAVAILABLE` | Provider down/timing out when a call is needed, or the AI module failed to load (then `/api/quizmasters`, upload, starting an attempt and the cost endpoints return this; `/api/health` still answers with `ai_mode: stub`, `generation_available: false`) |
| 503 | `BUDGET_EXHAUSTED` | Spending guard refuses new AI work. `details.provider`; `details.scope`: `total` (the budget) or `daily` (today's share, `AI_DAILY_BUDGET_SHARE`) |

### Quiz failure codes

Content problems are found during background processing, so they arrive as a `failed` quiz, not an HTTP error. `failure_code` + human `failure_reason`:

| failure_code | Meaning |
|---|---|
| `scanned` | PDF has no text layer |
| `encrypted` | PDF is password-protected |
| `corrupt` | File can't be parsed |
| `empty` | No usable text |
| `too_short` | Too little text for a quiz: under `MIN_DOC_CHARS` characters or `MIN_DOC_WORDS` different words. Found before any AI call ($0) |
| `duplicate` | Same text as a quiz already in the library (a renamed or re-saved copy). Found before any AI call ($0); `duplicate_of` names that quiz. Not retryable. The text fingerprint compares lowercase words only, so punctuation and spacing changes still match |
| `too_many_pages` | Over `MAX_PDF_PAGES` |
| `too_few_questions` | Fewer than 5 valid questions after validation and one retry |
| `ai_unavailable` | Provider failed during generation |
| `budget_exhausted` | Budget guard stopped generation |
| `interrupted` | Server restarted mid-processing ("interrupted, please re-upload") |
| `internal_error` | Unexpected server-side bug during generation (details only in server logs) |

A failed **regeneration** never makes the quiz `failed`: the old version stays live and `last_regen_error` (same codes) is set on the Quiz object.

## Limits (env-configurable)

| Env var | Default | Meaning |
|---|---|---|
| `UPLOAD_MAX_MB` | `75` | Max upload size (checked while streaming; 413 beyond) |
| `MAX_PDF_PAGES` | `2000` | Max PDF pages (the UI advertises up to 300 pages) |
| `ALLOWED_EXTENSIONS` | `pdf,txt` | Also checked against content (`%PDF-` magic; TXT must decode as UTF-8 or fallback encoding) |
| `UPLOAD_TIMEOUT_S` | `60` | Seconds allowed to receive the whole upload body; slower → 408 `REQUEST_TIMEOUT`. A queue slot is reserved only after the file is fully received and validated |
| `UPLOAD_RATE_LIMIT` | `5/hour` | Uploads per client IP. Retries and whole-quiz regenerations count here too (each makes a full quiz) |
| `UPLOAD_DAILY_LIMIT` | `15/day` | The same, per day; more -> 429 `RATE_LIMITED`, `details.limit: "uploads_daily"` |
| `AI_JOBS_GLOBAL_LIMIT` | `20/hour` | Every AI generation job (upload, retry, regeneration) from all clients together, so changing IP doesn't help; more -> 429 `RATE_LIMITED`, `details.limit: "ai_jobs"`. Refused uploads (duplicates, bad files) don't count, and a job that fails before any AI call (`scanned`, `encrypted`, `corrupt`, `empty`, `too_short`, `too_many_pages`, `duplicate`) gives its token back. Those same free failures also give back the per-IP upload quota (`UPLOAD_RATE_LIMIT`, `UPLOAD_DAILY_LIMIT`), up to 30 per IP a day; a failure after an AI call keeps counting everywhere |
| `GENERATIONS_PER_IP` | `1` | Jobs one client IP may have generating or waiting; more -> 429 `TOO_MANY_IN_PROGRESS` |
| `PLAYER_CREATE_RATE_LIMIT` | `30/hour` | Player creations per client IP |
| `ATTEMPT_START_RATE_LIMIT` | `60/hour` | Attempt starts (`POST /quizzes/{id}/attempts`) per client IP; more -> 429 `RATE_LIMITED`, `details.limit: "attempt_starts"` |
| `MAX_CONCURRENT_GENERATIONS` | `2` | Quizzes generating at once |
| `GENERATION_QUEUE_MAX` | `10` | Waiting uploads beyond that; more → 429 `GENERATION_QUEUE_FULL` |
| `HINTS_PER_QUIZ` | `3` | Default hints per player for new quizzes (owner can lower it per quiz, 0..3). Only a player's first attempt gets hints; practice attempts get none |
| `RETRY_REQUEST_RATE_LIMIT` | `20/hour` | `POST .../retry-requests` per client IP; more -> 429 `RATE_LIMITED`, `details.limit: "retry_requests"` |
| `NOTIFICATIONS_RATE_LIMIT` | `1200/hour` | `POST /api/notifications/query` per client IP; more -> 429 `RATE_LIMITED`, `details.limit: "notifications"` |
| `REGENERATIONS_PER_IP` | `10/hour` | Owner regenerations per client IP across all quizzes; more -> 429 `RATE_LIMITED`, `details.limit: "regenerations_ip"` |
| `REGENERATIONS_PER_QUIZ` | `10/hour` | Owner regenerations (whole + single question) per quiz; more -> 429 `RATE_LIMITED`, `details.limit: "regenerations"`. Budget guard also applies (503 `BUDGET_EXHAUSTED`) |
| `REGENERATIONS_PER_IP_DAILY` | `30/day` | Owner regenerations per client IP per day; more -> 429 `RATE_LIMITED`, `details.limit: "regenerations_daily"` |
| `AI_DAILY_BUDGET_SHARE` | `1` (off) | Optional share of each provider's budget that may be spent per UTC day (e.g. `0.25`); `1` = no daily cap, only the budget applies, `0` blocks all spending, a non-number falls back to `0.25`. When it binds, `BUDGET_EXHAUSTED` has `details.scope: "daily"` |
| `CHAT_MESSAGES_PER_ATTEMPT` | `10` | Answered chat questions per finished attempt (nudges and outages don't count) |
| `CHAT_RATE_LIMIT` / `CHAT_GLOBAL_LIMIT` | `60/hour` / `600/hour` | Chat messages per client IP / from all clients together |
| `CHAT_MAX_TOKENS` / `CHAT_DEADLINE_S` | `1500` / `25` | Most output tokens per chat reply / seconds before a reply gives up (calm `unavailable` line) |
| `CHAT_BUDGET_SHARE` | `0.1` | Share of the OpenRouter budget chat may spend per UTC day (today's `play` spend plus open reservations); beyond it the quizmaster gives the calm `unavailable` line. A chat call is a single try (no retries) |
| `PERSONA_LINES` | `fixed` | `fixed`: quizmaster reactions/verdicts come from the handwritten set shared by all quizzes (the model writes less; each line is voiced once by xAI, then cached). `ai`: model-written lines per quiz |
| `XAI_CHAT_VOICE` | `0` | `1`: chat replies are spoken by xAI too; `0`: the browser voice speaks them (free) |
| `MIN_DOC_CHARS` / `MIN_DOC_WORDS` | `300` / `50` | Smallest document worth a quiz (characters / different words); less fails as `too_short` before any AI call |
| `OPENROUTER_BUDGET_USD` | `1.50` | Local spend cap for OpenRouter (owned by ai-agent) |
| `XAI_BUDGET_USD` | `1.50` | Local spend cap for xAI (quizmaster voice). `0` = browser voice only |
| `AI_MODE` | auto | `stub` forces stub; otherwise `live` when a key is set |
| `DB_PATH` | `/data/quizmaster.db` | SQLite file (on the named volume) |
| `UPLOAD_DIR` | `/data/uploads` | Stored uploads (on the named volume) |
| `TRUSTED_PROXIES` | empty (compose sets `frontend`) | Comma list of IPs/hostnames whose `X-Forwarded-For` is trusted |

Rate-limit values use the form `N/second`, `N/minute`, `N/hour` or `N/day`.

Client IP = the socket peer, or the last `X-Forwarded-For` entry when the peer is in `TRUSTED_PROXIES` (the frontend proxy). XFF from anyone else is ignored.

## Identity

- **Player** = normalized username. Anyone who types the same name is that player (accepted limitation: no passwords per the brief).
- **Attempt**: `POST /api/quizzes/{id}/attempts` returns `attempt_id` and a random `attempt_token` (shown once, stored server-side as a hash). Every answer, hint, finish and resume call must send header `X-Attempt-Token: <token>`. The frontend keeps it in `localStorage` keyed by attempt id. Knowing someone's username does not let you answer or spend hints in their attempt.
- **Unlimited attempts** per player per quiz. Each gets `attempt_number` (1, 2, 3... per player per quiz, allocated in the insert transaction, DB `UNIQUE(player_id, quiz_id, attempt_number)`) and `display_name`: `rahul`, `rahul (2)`, `rahul (3)`. A lost token only loses that attempt; start a new one.
- **Owner** = holder of the `edit_key` returned once by `POST /api/quizzes` (stored hashed; unrecoverable if lost). Sent as header `X-Edit-Key` on owner endpoints. Wrong/missing key -> 404 `QUIZ_NOT_FOUND`.
- **Uploader attempts** (a valid `X-Edit-Key` sent on attempt start; IP is never used, a wrong key is ignored) are flagged at start. They are listed everywhere but have `counts_for_leaderboard: false` and no rank.
- **Scores survive edits.** Questions are immutable rows. An edit or regeneration inserts a new question row (new id) and marks the old one superseded; nothing is deleted. Each attempt snapshots its question ids at start and each answer stores `correct` at answer time, so past scores never change. An attempt in progress during an edit **keeps playing its original questions** (old rows keep their options, hints and quote; the answer key is never altered under a player). Only attempts started afterwards get the new version. (Choice for the user: the alternative is force-restarting in-progress attempts, which loses their progress.)

### Username rules

1. Unicode NFKC normalize, trim whitespace, case-fold.
2. Result must match `^[a-z0-9_-]{3,20}$`.

Failures → 422 `INVALID_USERNAME` with `details.issue`: `too_short`, `too_long`, `bad_characters`. The normalized form is what's stored and displayed.

---

## Endpoints

### GET /api/health

```json
200 { "status": "ok", "ai_mode": "stub", "generation_available": true, "voice_available": false }
```
`ai_mode`: `live | stub`. `generation_available` is false when the budget guard would refuse a new quiz. `voice_available` is true when an xAI key is set and the voice budget (`XAI_BUDGET_USD`) can cover a line.


Also reports the upload limits, so the page can show them next to the upload box: `upload_max_mb` (`UPLOAD_MAX_MB`) and `max_pdf_pages` (`MAX_PDF_PAGES`).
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


**Username lock (no passwords).** A new name returns `201` with a one-time `player_key`; the browser keeps it. Signing back in sends it as `X-Player-Key` (`200`). The same header is required to start an attempt, upload as that name, or ask the owner to retry; a missing or wrong key on a claimed name is `409 USERNAME_TAKEN`. Names created before keys existed are claimed (`200` with a new `player_key`) by the next browser that uses them. One browser can hold keys for several names.
### GET /api/players/{username}
`{username}` is normalized server-side before lookup.
```json
200 {
  "username": "rahul_01",
  "total_correct": 14,
  "quizzes_played": 2,
  "attempts": [
    { "attempt_id": "a_1b2c", "quiz_id": "q_8f3a", "quiz_title": "biology.pdf", "attempt_number": 1, "display_name": "rahul_01", "correct": 7, "total": 8, "hints_used": 2, "finished": true, "started_at": "...", "counts_for_leaderboard": true }
  ]
}
```
`counts_for_leaderboard` is `false` for uploader attempts (see Identity); they are listed but excluded from `total_correct` and the leaderboards. `total_correct` uses the overall formula under `GET /api/leaderboard`. All attempts are listed, newest first.
Errors: 404 `PLAYER_NOT_FOUND`, 422 `INVALID_USERNAME`.

### POST /api/quizzes
Upload a document. `multipart/form-data`, field `file`, plus optional text field `username` (normalized like all usernames; must be an existing player, stored as the quiz's `owner_username`; omitted = `null`). Returns immediately; processing runs in the background.
```json
202 { "id": "q_8f3a", "status": "processing", "edit_key": "k3x...43 chars" }
```
`edit_key` appears **only in this response**. The frontend stores it in `localStorage` keyed by quiz id.
A file whose exact bytes are already in the library is refused with 409 `DUPLICATE_DOCUMENT` (any uploader, any IP): the owner regenerates that quiz instead. A renamed or re-saved copy with the same text becomes a `failed` quiz with `failure_code: "duplicate"` before any AI call. Errors: 404 `PLAYER_NOT_FOUND` (unknown `username`), 422 `INVALID_USERNAME`, 400/415 `FILE_REJECTED`, 408 `REQUEST_TIMEOUT`, 409 `DUPLICATE_DOCUMENT`, 413 `FILE_TOO_LARGE`, 422 `VALIDATION_ERROR` (no `file` field), 429 `RATE_LIMITED` (`uploads`, `uploads_daily`, `ai_jobs`), 429 `TOO_MANY_IN_PROGRESS`, 429 `GENERATION_QUEUE_FULL`, 503 `BUDGET_EXHAUSTED` (live mode, guard already refusing), 503 `AI_UNAVAILABLE`.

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
  "version": 1,
  "regenerating": false,
  "last_regen_error": null,
  "hints_per_attempt": 3,
  "owner_username": "rahul",
  "duplicate_of": null,
  "created_at": "2026-11-20T05:31:00Z",
  "stage": null,
  "retryable": false
}
```
`stage`: only while `status` is `processing`: `queued` (waiting for a free worker) | `reading` (reading and checking the document) | `writing` (the AI is writing and the server is checking questions); otherwise `null`. Drives the upload progress bar.
`owner_username`: string or `null` (anonymous upload or quiz created before this field existed). Informational only; it grants no rights (the `edit_key` does).
`source_type`: `pdf | txt`. `location_type`: `page` (pdf) | `lines` (txt). `status`: `processing | ready | failed`. `question_count` is 0 unless `ready`. `ai_mode` = mode the quiz was generated in. `version` increments on every whole-quiz regeneration. **Whole-quiz regeneration adds no new `status`**: `status` stays `ready` and `regenerating` is `true` while it runs. Why: the old version stays fully playable meanwhile (no downtime, no stranded players), the swap is one transaction on success, and on failure the old version simply stays. Poll `GET /api/quizzes/{id}` to see `regenerating` flip. `retryable` is `true` only when `status` is `failed` and `failure_code` is one of `ai_unavailable`, `too_few_questions`, `interrupted`, `internal_error`, `budget_exhausted` (see `POST /api/quizzes/{id}/retry`). `duplicate_of` is the id of the quiz that already has this document when this upload failed as a copy (`failure_code: "duplicate"`), else `null`; the UI shows such a copy only to its uploader, with a link to that quiz.

### POST /api/quizzes/{quiz_id}/attempts
Start a new attempt (a player may start any number). Snapshots the quiz's current question set.

Request `{ "username": "rahul_01", "quizmaster_id": "deadpan" }` plus optional header `X-Edit-Key` (marks the attempt as an uploader attempt; a wrong key is silently ignored) (`quizmaster_id` optional, defaults to `default` from `/api/quizmasters`; fixed for the whole attempt)
```json
201 {
  "attempt_id": "a_51c2",
  "attempt_token": "x3J...43 chars",
  "quiz_id": "q_8f3a",
  "attempt_number": 2,
  "display_name": "rahul_01 (2)",
  "quiz_version": 1,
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
Errors: 404 `QUIZ_NOT_FOUND`, 404 `PLAYER_NOT_FOUND`, 409 `QUIZ_NOT_READY`, 422 `INVALID_USERNAME`, 422 `VALIDATION_ERROR` (unknown `quizmaster_id`).

### GET /api/attempts/{attempt_id}
Resume after a page reload. Header `X-Attempt-Token`. Always returns the attempt's own snapshot, even if the quiz was edited since.
```json
200 {
  "attempt_id": "a_51c2",
  "quiz_id": "q_8f3a",
  "username": "rahul_01",
  "attempt_number": 2,
  "display_name": "rahul_01 (2)",
  "quiz_version": 1,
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
Header `X-Attempt-Token`. No body. Spends one hint and returns the **next** level (1 → 2 → 3, vague → specific) for that question only. Free (no score penalty). Spend and reveal happen in one transaction; the 3-per-attempt cap is enforced by a DB constraint, so concurrent requests can't exceed it.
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
  "display_name": "rahul_01 (2)",
  "verdict": "<in-character verdict line>",
  "finished_at": "2026-11-20T05:40:00Z"
}
```
Errors: 404 `ATTEMPT_NOT_FOUND`.

### GET /api/quizzes/{quiz_id}/leaderboard
Per-quiz board. Query: `limit` (1-100, default 50). One row per attempt that has at least one answer or is finished (empty abandoned attempts are hidden).
```json
200 { "entries": [
  { "rank": 1, "display_name": "rahul_01 (2)", "username": "rahul_01", "attempt_number": 2, "correct": 7, "total": 8,
    "hints_used": 1, "finished_at": "2026-11-20T05:40:00Z", "quiz_version": 1, "counts_for_leaderboard": true },
  { "rank": null, "display_name": "owner", "username": "owner", "attempt_number": 1, "correct": 8, "total": 8,
    "hints_used": 0, "finished_at": "...", "quiz_version": 1, "counts_for_leaderboard": false }
] }
```
Order: `correct` desc, `hints_used` asc, `finished_at` asc (`finished_at` is `null` for unfinished attempts, which sort after finished ones on a full tie). Rows tied on all three share a rank. Only each player's **first** attempt at a quiz is ranked (the answers are shown after each question, so a replay could be perfect); later attempts are practice and don't appear here (they're in the player's history with `counts_for_leaderboard: false`). Uploader attempts (`counts_for_leaderboard: false`) are shown with `rank: null`, listed after ranked rows. Rows keep their own `total`; rank is by `correct`, so if an edit changed the question count, totals can differ between rows (shown per row). Errors: 404 `QUIZ_NOT_FOUND`.

### GET /api/leaderboard
Overall board; scores follow the username across quizzes. Query: `limit` (1-100, default 50).
```json
200 { "entries": [
  { "rank": 1, "username": "rahul_01", "total_correct": 14, "quizzes_played": 2, "attempts": 5 }
] }
```
**Formula: `total_correct` = sum over quizzes of the player's BEST counted attempt on that quiz** (most `correct`, then fewest `hints_used`). Replays cannot farm points: only beating your best on a quiz raises the total, by at most that quiz's question count. `quizzes_played` = quizzes with at least one counted attempt. `attempts` = counted attempts (all quizzes). Uploader attempts are excluded; players with none are not listed. Order: `total_correct` desc, `quizzes_played` asc, `username` asc; equal (`total_correct`, `quizzes_played`) share a rank. 

## Owner endpoints

All need header `X-Edit-Key`; wrong/missing -> 404 `QUIZ_NOT_FOUND`. The quiz must be `ready` (else 409 `QUIZ_NOT_READY`). Edits and regeneration never touch existing attempts or scores (see Identity). `QuestionFull`:
```json
{ "id": "qn_9", "number": 1, "text": "...", "options": ["...","...","...","..."], "correct_index": 1,
  "source_quote": "...", "source_location": { "type": "page", "page": 12 },
  "hints": [ { "level": 1, "text": "..." }, { "level": 2, "text": "..." }, { "level": 3, "text": "..." } ] }
```

### GET /api/quizzes/{quiz_id}/edit
```json
200 { "quiz": <Quiz>, "questions": [ <QuestionFull>, ... ] }
```
Current version only. Together with the owner endpoints below, the only place answers are returned before a player answers, and only to the key holder.

### PATCH /api/quizzes/{quiz_id}/settings
Owner only (`X-Edit-Key`). Body `{ "hints_per_attempt": 0..3 }` (integer; anything else is 422 `VALIDATION_ERROR`).
```json
200 { "quiz_id": "q_8f3a", "hints_per_attempt": 2 }
```
Applies to attempts started afterwards (each attempt copies the value as its `hints_total`); in-progress attempts are unchanged. With 0, the hint endpoint returns 409 `HINT_LIMIT_REACHED`. New quizzes start at `HINTS_PER_QUIZ`. Errors: 404 `QUIZ_NOT_FOUND` (also for a missing or wrong key), 422 `VALIDATION_ERROR`.

### POST /api/quizzes/{quiz_id}/regenerate
No body. Regenerates the whole quiz in the background (same queue and concurrency cap as uploads). Returns at once; the old version stays playable until the swap.
```json
202 { "id": "q_8f3a", "status": "ready", "regenerating": true }
```
On success `version` increments and new attempts get the new questions; on failure the old version stays and `last_regen_error` is set. A whole regeneration costs about as much as a new quiz, so it also counts against the upload limits (`uploads`, `uploads_daily`) and `ai_jobs`. Errors: 404 `QUIZ_NOT_FOUND`, 409 `QUIZ_BUSY` (already regenerating), 429 `RATE_LIMITED` (`regenerations`, `regenerations_ip`, `regenerations_daily`, `uploads`, `uploads_daily`, `ai_jobs`), 429 `TOO_MANY_IN_PROGRESS`, 429 `GENERATION_QUEUE_FULL`, 503 `BUDGET_EXHAUSTED`, 503 `AI_UNAVAILABLE`.

### POST /api/quizzes/{quiz_id}/retry
Exception to the "must be `ready`" rule above: this one needs a `failed` quiz. No body. Re-runs generation from the stored file (same queue and concurrency cap as uploads). Allowed only when `failure_code` is `ai_unavailable`, `too_few_questions`, `interrupted`, `internal_error` or `budget_exhausted`.
```json
202 { "id": "q_8f3a", "status": "processing" }
```
The quiz goes back to `processing` with `failure_code`/`failure_reason` cleared; poll `GET /api/quizzes/{id}`. Of concurrent retries exactly one gets 202, the rest 409 `QUIZ_NOT_READY` (`details.status: "processing"`). A retry counts against the same per-IP upload limits as an upload (`uploads`, `uploads_daily`) and against `ai_jobs`. A request refused with any error leaves the quiz as it was. Errors: 404 `QUIZ_NOT_FOUND` (also wrong/missing key), 409 `QUIZ_NOT_READY` (`details.status`: quiz is not `failed`), 409 `QUIZ_NOT_RETRYABLE`, 429 `RATE_LIMITED` (`uploads`, `uploads_daily`, `ai_jobs`), 429 `TOO_MANY_IN_PROGRESS`, 429 `GENERATION_QUEUE_FULL`, 503 `BUDGET_EXHAUSTED`, 503 `AI_UNAVAILABLE`.

### POST /api/quizzes/{quiz_id}/retry-requests
Anyone (no edit key). A player asks the owner to retry a failed quiz. Body `{ "username": "bob" }` (normalised like other usernames; must already exist).
```json
201 { "requested": true, "already": false }
200 { "requested": true, "already": true }
```
`already: true` (status 200) when this player already asked since the quiz last failed; no new notification is made. After the quiz fails again they may ask again. Creates a `retry_requested` notification for the owner. Errors: 404 `PLAYER_NOT_FOUND`, 404 `QUIZ_NOT_FOUND`, 409 `QUIZ_NOT_RETRYABLE` (quiz is not `failed`, or its failure can't be fixed by retrying; `details.status`, `details.failure_code`), 422 `INVALID_USERNAME` / `VALIDATION_ERROR`, 429 `RATE_LIMITED` (`retry_requests`).

### GET /api/events
Server-sent events (`text/event-stream`) for real-time pages. Sends `event: library` when quizzes change (upload, generation finished or failed, regeneration, retry, settings) and `event: boards` when scores change (an answer or a finish); `data` is a version number. Carries no quiz or score data: the page re-reads the view it shows. A `: ping` comment every 15 s keeps the connection open; `retry: 3000` tells the browser to reconnect after 3 s. At most `EVENTS_PER_IP` (default 20) open streams per client IP; more get 429 `RATE_LIMITED` (`details.limit: "events"`).

### POST /api/notifications/query
Owner inbox. Body (max 50 quizzes; `since_id` optional, >= 0):
```json
{ "quizzes": [ { "quiz_id": "q_8f3a", "edit_key": "..." } ], "since_id": 41 }
```
```json
200 {
  "notifications": [
    { "id": 44, "quiz_id": "q_8f3a", "quiz_title": "Notes", "type": "attempt_finished",
      "username": "bob", "data": { "username": "bob", "display_name": "bob", "correct": 4, "total": 5 },
      "created_at": "2026-11-20T10:00:00Z" }
  ],
  "latest_id": 44
}
```
Only quizzes whose edit key matches are included; wrong or unknown pairs are silently ignored (same 200, no way to tell). Newest first, at most 100, only `id > since_id` when given. `latest_id` is the highest id returned (or `since_id`/0 when nothing is returned). Types and `data`:
| type | `username` | `data` |
|---|---|---|
| `retry_requested` | player | `{ "username" }` |
| `attempt_finished` | player | `{ "username", "display_name", "correct", "total" }` (first finish only; the uploader's own attempts never notify) |
| `quiz_ready` | null | `{}` (generation, retry or whole-quiz regeneration succeeded) |
| `quiz_failed` | null | `{ "failure_code", "retryable" }` (generation/retry failed, or restart interrupted it; a failed whole-quiz regeneration also sends this with `retryable: false` because the old version stays live) |

Errors: 422 `VALIDATION_ERROR` (bad body, more than 50 quizzes), 429 `RATE_LIMITED` (`notifications`).

### POST /api/quizzes/{quiz_id}/questions/{question_id}/regenerate
No body. Replaces one question (same document, new question; the old row is superseded). Synchronous (bounded by the AI deadline). Returns the new `QuestionFull` (new id, same `number`). Takes one generation slot while it runs (shared cap with uploads and whole regenerations). The avoid-list given to the AI is every current question's text and source quote. Errors: 404 `QUIZ_NOT_FOUND`, 404 `QUESTION_NOT_FOUND` (not a current question of this quiz), 409 `QUIZ_BUSY`, 409 `NO_UNUSED_CONTENT`, 429 `RATE_LIMITED` (`regenerations`, `regenerations_ip`, `regenerations_daily`, `ai_jobs`), 429 `TOO_MANY_IN_PROGRESS`, 429 `GENERATION_QUEUE_FULL`, 503 `BUDGET_EXHAUSTED`, 503 `AI_UNAVAILABLE`. A failed call leaves the question unchanged.

### PATCH /api/quizzes/{quiz_id}/questions/{question_id}
Hand edit. Any subset of `text`, `options`, `correct_index`, `hints`, `source_quote`; unspecified fields keep their values.
```json
{ "text": "...", "options": ["a","b","c","d"], "correct_index": 2,
  "hints": ["vague","closer","specific"], "source_quote": "exact text from the document" }
```
Same validation as generated questions: `source_quote` must appear in the stored document (whitespace-normalized) and `source_location` is **recomputed** from it (never client-supplied); exactly 4 distinct non-empty options; `correct_index` 0-3; 3 hints, none containing the correct option's text. Zero AI cost. Returns the new `QuestionFull` (new id, same `number`). A body that changes nothing returns the current question unchanged (no new row); an empty body is 422 `VALIDATION_ERROR`. One edit per quiz at a time; of two concurrent edits to the same question one wins and the other gets 409 `QUIZ_BUSY` or 404 `QUESTION_NOT_FOUND` (`reason: superseded`). Errors: 404 `QUIZ_NOT_FOUND`, 404 `QUESTION_NOT_FOUND`, 409 `QUIZ_BUSY`, 422 `INVALID_QUESTION`, 422 `VALIDATION_ERROR`.

### GET /api/quizzes/{quiz_id}/stats
Owner stats panel. Includes uploader attempts. `attempts` counts attempts with at least one answer or finished (empty abandoned ones are ignored). With no such attempts, `avg_correct`, `avg_percent` and `hints.avg_per_attempt` are `null` (not 0) and every `percent_correct` is `null`.
```json
200 {
  "quiz_id": "q_8f3a", "version": 2,
  "attempts": 12, "finished_attempts": 9, "unique_players": 5,
  "avg_correct": 5.8, "avg_percent": 72.5,
  "hints": { "total_used": 14, "avg_per_attempt": 1.2 },
  "questions": [ { "id": "qn_9", "number": 1, "text": "...", "answered": 10, "percent_correct": 40.0, "hints_used": 6 } ],
  "cost": { "total_usd": 0.0071, "make_usd": 0.0042, "edit_usd": 0.0029 }
}
```
`questions` lists the **current** version's questions; use `percent_correct` to find the hardest. Counts include only answers to that exact question row, so a freshly edited question starts at `answered: 0` (`percent_correct: null`). Attempt-level numbers span all versions. Errors: 404 `QUIZ_NOT_FOUND`.

### GET /api/quizzes/{quiz_id}/cost
What one quiz cost, from the provider-reported ledger.
```json
200 {
  "quiz_id": "q_8f3a",
  "ai_mode": "live",
  "make": { "total_usd": 0.0042, "calls": 2, "by_provider": { "openrouter": 0.0042, "xai": 0 } },
  "edit": { "total_usd": 0.0029, "calls": 3, "by_provider": { "openrouter": 0.0029, "xai": 0 } },
  "play": { "total_usd": 0, "calls": 0, "by_provider": { "openrouter": 0, "xai": 0 } },
  "total_usd": 0.0071
}
```
`make` = original generation; `edit` = every whole-quiz and single-question regeneration (hand edits cost 0). `play` is normally 0: hints and persona lines are generated with the quiz, so playing makes no AI calls. Stub-mode quizzes report 0.
Errors: 404 `QUIZ_NOT_FOUND`.

### GET /api/costs
Overall spend against budget.
```json
200 {
  "ai_mode": "live",
  "providers": [
    { "provider": "openrouter", "spent_usd": 0.031, "budget_usd": 1.0, "provider_reported_remaining_usd": 4.2,
      "remaining_usd": 0.219, "blocked": false, "daily_limit_usd": 0.25, "spent_today_usd": 0.031 },
    { "provider": "xai", "spent_usd": 0, "budget_usd": 0, "provider_reported_remaining_usd": null,
      "remaining_usd": 0, "blocked": true, "daily_limit_usd": 0, "spent_today_usd": 0 }
  ],
  "quizzes_made": 7,
  "avg_make_usd": 0.0044
}
```
`remaining_usd` = min(local budget − spent, provider-reported remaining when known, today's share − spent today). `daily_limit_usd` is `null` when `AI_DAILY_BUDGET_SHARE` is 1 (no daily cap). `blocked` = guard refuses new calls.

### DELETE /api/quizzes/{id}
Owner only (header `X-Edit-Key`). Removes the quiz for everyone: questions, attempts, scores, chat and the uploaded file. 204 on success; a missing or wrong key gets the same 404 as an unknown quiz; 409 `QUIZ_BUSY` while it is being made or edited. Its AI spend stays in the budget ledger.

### GET /api/costs/quizzes
The Cost page: the summary above plus every quiz (newest first) with what its AI work used, from the ledger of every call.
```json
200 {
  "summary": { "...": "same as GET /api/costs" },
  "quizzes": [
    { "id": "q_abc", "title": "Photosynthesis", "owner_username": "alice", "created_at": "2026-11-19T10:00:00Z",
      "status": "ready", "ai_mode": "live", "make_usd": 0.0042, "edit_usd": 0.0011, "play_usd": 0.0003,
      "total_usd": 0.0056, "calls": 5, "failed_calls": 1, "tokens_in": 12400, "tokens_out": 2100,
      "voice_chars": 180, "models": ["openai/gpt-4o-mini"] }
  ]
}
```
`make` = generation, `edit` = owner regenerations, `play` = hints, chat and voice. `tokens_*` are OpenRouter; `voice_chars` are characters sent to xAI. `failed_calls` = calls that did not finish (refused, timed out, invalid output). A quiz with no AI calls shows zeros.

---

## Not in v2

- Auth/passwords, recovering a lost edit key, restoring a superseded question version.

### POST /api/attempts/{attempt_id}/chat
After finishing, the player can ask the attempt's quizmaster about the document (feedback, "explain question 3", anything in the document). Header `X-Attempt-Token`. Body:
```json
{ "message": "Why does the nucleus matter?", "question_id": "qn_7c1d" }
```
`message`: 1-300 characters. `question_id` (optional): a question of this attempt to explain; the reply may give its answer, since the attempt is finished.
```json
200 { "reply": "The nucleus stores the genetic material (page 4).", "kind": "answer",
      "sources": [{ "type": "page", "page": 4 }], "reply_id": 12, "remaining": 9 }
```
- `kind`: `answer` (from the document; `sources` are the passages it used, same shape as `source_location`), `off_topic` (not covered by the document: a short in-character nudge to read it again; when nothing in the document matches there is no AI call at all), `unavailable` (AI down, too slow, or budget used up: a calm in-character line; never an error).
- Every paid AI call counts toward `CHAT_MESSAGES_PER_ATTEMPT`, whatever `kind` comes back (an off-topic verdict from the model, or a reply the server rejected and replaced with `unavailable`, was still paid for). Free replies (no AI call, or budget refused before any call, or the file gone) don't count. The cap is checked and a slot taken in one transaction before the AI call, so concurrent requests can't exceed it. `remaining` is what's left for this attempt.
- The quizmaster can also answer questions about the player's own results (which questions were missed, the correct answers, where in the document to read); the server gives it this finished attempt's results, never anyone else's.
- `reply` is plain text, at most 400 characters, in the quizmaster's voice. The player's message is not stored; the reply is (so `reply_id` can be spoken by `POST /api/attempts/{attempt_id}/speech`).
- Answers come only from the document: the server picks the 3 passages that best match the question (word overlap, no extra service) and sends only those, wrapped as untrusted data; sentences that read like instructions to an AI are dropped first. In stub mode (no key) the reply quotes the best-matching sentence.
- Cost: one small AI call per `answer` (`CHAT_MAX_TOKENS`), reserved and settled by the budget guard and booked to the quiz's `play` cost (`GET /api/quizzes/{id}/cost`).

Errors: 404 `ATTEMPT_NOT_FOUND` (also missing/wrong token), 404 `QUESTION_NOT_FOUND`, 409 `ATTEMPT_NOT_FINISHED`, 422 `VALIDATION_ERROR` (empty or over 300 characters), 429 `RATE_LIMITED` (`chat_attempt` with `details.reply`, `chat`, `chat_global`), 503 `AI_UNAVAILABLE` (only if the AI module failed to load).

### POST /api/attempts/{attempt_id}/speech
The quizmaster's voice for one line of this attempt's quizmaster (xAI text-to-speech). Header `X-Attempt-Token` (only people actually playing can use it). Body:
```json
{ "text": "<one of this quiz's lines for the attempt's quizmaster>" }
```
or `{ "reply_id": 12 }` (only when `XAI_CHAT_VOICE=1`; otherwise 204 and the UI uses the free browser voice for chat replies): one of this attempt's own chat replies (see `POST /api/attempts/{attempt_id}/chat`), spoken in a neutral tone. A `reply_id` from another attempt is refused (422).

For a `text` line the server picks the tone from the line (intro: neutral; right-answer reactions and the high/mid verdicts: happy, with a light chuckle; wrong-answer reactions and the low verdict: sad, with a sigh). Any `mood` sent by the client is ignored, so each line is one paid recording.
- `200` `audio/mpeg`: the MP3.
- `204` (empty): no voice right now (no xAI key, voice budget used up, provider unreachable). The UI switches to the browser's built-in voice (free, client-side) for the rest of the page; play is unaffected. When `GET /api/health` reports `voice_available: false` the UI uses the browser voice from the start and never calls this endpoint.
- `422 VALIDATION_ERROR`: `text` is not one of this quiz's own lines for the attempt's quizmaster (intro, a reaction, or a verdict). Arbitrary text is refused, so the endpoint cannot be used to synthesize anything on the app's budget. These lines never contain answers.
- `404 ATTEMPT_NOT_FOUND` (unknown attempt, or missing/wrong token), `429 RATE_LIMITED` (`details.limit: "speech"`, `SPEECH_RATE_LIMIT`, default `300/hour` per IP).

Each line is synthesized once per voice and cached on the data volume, so replays are free. Every real call goes through the xAI budget guard and the ledger (provider `xai`, phase `play`, cost = characters x $15 / 1M), which makes "cost to play" a real number in `GET /api/quizzes/{id}/cost`.


### Refused uploads, refunds and fingerprints
- The per-IP upload limits are only checked up front; they are counted (with the global `ai_jobs` limit) after the file is received, validated and found not to be a duplicate. So 409 `DUPLICATE_DOCUMENT`, 413, 415 and 408 don't use the 5/hour or 15/day upload quota. A retry reserves its queue slot first, so a `TOO_MANY_IN_PROGRESS` refusal doesn't use quota either.
- A job that fails at $0 (see `ai_jobs` above) refunds its global `ai_jobs` token, so throwaway files can't lock everyone out. The per-IP upload quota is not refunded.
- File and text fingerprints are kept on failed quizzes too (cost-safe: the owner can retry, others are told to ask the owner; otherwise a document that keeps failing after paid AI calls could be uploaded again and again).
