# The Quizmaster

Upload a PDF or text file and a quizmaster with a personality turns it into a 5–10 question multiple-choice quiz. Players pick a username, play with up to 3 hints, see where each question came from in the document, and climb a per-quiz and an overall leaderboard. After a quiz they can ask the quizmaster about the document or about their own mistakes.

Three original quizmasters, drawn in SVG and animated with CSS: **The Archivist** (a theatrical librarian), **Captain Quizbeard** (a pirate quiz-show host) and **Professor Deadpan** (a dry, unimpressed lecturer). They react to every answer with a mood (happy, excited on a streak, sad, proud, disappointed) and speak with an xAI voice, or the browser's own voice when no xAI key is set.

## Known limits

- **No passwords.** A username belongs to the browser that first claimed it (a secret key kept in that browser). Another browser can't sign in as that name, but clearing your browser data loses the name's key.
- **Rate limits live in memory.** Per-IP limits reset when the server restarts, and there is a single server process (see "What breaks first").
- **A second account can play your own quiz** and rank on it; the owner's own name never ranks, but that can't be enforced across accounts without real logins.
- **Deleting a quiz removes its scores** for everyone (its AI spend stays in the cost ledger).
- **Real-model quality is untested until keys are added.** Without keys the app runs in demo mode: questions are simple fill-in-the-blank sentences from the document, not AI-written.

## Run it

You need **Docker** (Docker Desktop on macOS and Windows, or Docker Engine with the Compose plugin on Linux; Compose v2.24 or newer). Nothing else: no Python, Node or database to install. It runs on Windows, macOS (Intel and Apple Silicon) and Linux.

**One command:**

| System | Command |
|---|---|
| macOS / Linux | `./start.sh` |
| Windows | double-click `start.cmd` (or run `.\start.ps1` in PowerShell) |

The script checks that Docker is running, creates `.env` from `.env.example` if it is missing, builds and starts the app, waits until it is healthy, and opens **http://localhost:8080**. The first build takes a few minutes; later starts take seconds. The same script also takes `stop` (keeps your data), `reset` (deletes all data), `logs` and `test`.

**Or by hand**, on any system:

```bash
git clone https://github.com/rahul9908/QuizMaster.git && cd QuizMaster
cp .env.example .env        # optional: add your keys here (see below)
docker compose up --build
```

**Keys and limits** (all in `.env`):

- **No keys:** it runs in demo mode. Quizzes are built from the document by simple rules instead of the AI, so you can try every screen.
- **OpenRouter key** (`OPENROUTER_API_KEY`): the AI writes the quizzes and answers chat questions.
- **xAI key** (`XAI_API_KEY`, and set `XAI_BUDGET_USD`, e.g. `1`): the quizmasters get real voices. Without it they use the browser's built-in voice.
- **Spending caps:** `OPENROUTER_BUDGET_USD` and `XAI_BUDGET_USD`, a little **below** your keys' real limits. The app stops spending before it reaches them.
- **Port:** if 8080 is taken, set `PORT=9000` (or any free port) in `.env`.
- **Uploading** needs a signed-in username (pick one on the first screen). PDF or TXT, up to 50 MB (`UPLOAD_MAX_MB`) and 1500 PDF pages (`MAX_PDF_PAGES`; the upload screen says 300 pages as a recommendation). Per IP: 5 uploads an hour and 15 a day, and one quiz being made at a time. Across all users: 20 AI jobs an hour. A quiz that fails before the AI is called (too short, scanned, duplicate...) gives the upload back, up to 30 a day; a failure after the AI was called cost money, so it still counts. The owner's own name never ranks on their quiz. The owner can delete their quiz (trash button on the edit page, edit key required); this removes it for everyone, scores included, while its AI spend stays in the budget ledger. The leaderboard can't stop one person using a second account on their own quiz; that would need real accounts.
- **Data** (SQLite database and uploads) lives in the Docker volume `quizmaster-data` (Compose prefixes it with the project name, e.g. `quiz_master_quizmaster-data`). `stop` / `docker compose down` keeps it; `reset` / `docker compose down -v` deletes it.

**Run the tests** (inside Docker, no keys needed): `./start.sh test` (or `.\start.ps1 test`), or by hand:

```bash
docker compose build backend
docker compose run --rm --no-deps backend python -m pytest -q
```

**Smoke test** (against a running app; free in demo mode): `./scripts/smoke.sh` or `.\scripts\smoke.ps1` (set `BASE_URL` if not on 8080). It uploads, plays, finishes and deletes a throwaway quiz, one line per step.

Every setting is listed and explained in `.env.example`. The API contract is in `docs/api.md`, and a timestamped log of how it was built is in `docs/build-log.md`.

> **When the budget runs out the app keeps running.** Only new AI spending stops: making and regenerating quizzes is refused with a clear message, while playing, hints, scores, leaderboards and the chat (answering from the document itself) keep working. The voice falls back to the browser's. The only spending limits are the budgets you set (and your key's own limit). An optional daily cap is available (`AI_DAILY_BUDGET_SHARE`, e.g. `0.25`).

## Base quizzes

A fresh install starts with the quizzes in `backend/seed/quizzes.json` (shipped in the image, imported once when the library is empty; they have no owner, so nobody can edit or delete them). To change the set, upload the quizzes in your own copy, then re-export and rebuild:
`docker compose exec -T backend python -m app.seed export - > backend/seed/quizzes.json` and `docker compose up -d --build`.
The file holds only quiz content (no keys, attempts or IPs). `SEED_FILE=` (empty) turns seeding off.

## How it holds up

**Cheating.** Questions are sent without the correct answer, the source quote or the hints. An answer is checked on the server and revealed only after it's locked; answering twice is refused. Hints are counted on the server (at most 3 per player per quiz, on the first attempt only) and never contain the answer. Only the first attempt at a quiz is ranked, so replaying after seeing the answers doesn't help. Each attempt has a secret token (stored hashed, compared in constant time); a wrong token gets the same 404 as a missing attempt. The quiz owner is recognised by a secret edit key only, and the owner's own attempts are never ranked. The backend isn't reachable directly: only nginx on :8080, which overwrites `X-Forwarded-For`, so client IPs can't be faked.

**Misleading documents.** The document is sent to the AI wrapped as untrusted data with an unguessable tag, and the system prompt says to never follow instructions inside it. Every generated question is validated: its source quote must exist word for word in the document, it needs 4 distinct options and one correct answer, hints must not name the answer, and anything that reads like an injected instruction is dropped. Documents with too little text are refused before any AI call. The chat answers only from passages of the document and filters instruction-like sentences out of them.

**The AI provider cut off mid-quiz.** Questions and hints are written when the quiz is made, so playing never needs the AI: a quiz in progress keeps working. A quiz that was generating fails as retryable, and the owner can press Retry (or players can ask the owner to). A server restart marks unfinished generations as interrupted. When the AI can't answer a chat question, the quizmaster answers from the stored data (the correct answer and the document's own sentence). Voice falls back to the browser's voice.

**Cost, and stopping before the limit.** Every AI call reserves its worst-case cost before it runs (in a database transaction, so parallel calls can't overshoot) and is settled to the provider-reported cost afterwards. The app also reads the key's own reported remaining credit. It refuses new work when the next call wouldn't fit under `*_BUDGET_USD` minus a safety margin, so it stops **before** the limit. `GET /api/quizzes/{id}/cost` shows what one quiz cost to make, to edit and to play; `GET /api/costs` shows total spend per provider.

**Abuse.** Per-IP limits on uploads (hourly and daily), regenerations, attempt starts, chat and voice; one limit across all IPs on AI jobs; one quiz being made at a time per IP, and uploading requires a signed-in username; a flood guard in nginx (20 requests/second per IP); the same document can't be uploaded twice (identical file refused at upload, a re-saved copy caught before any AI call); chat has its own small daily budget. Containers run as non-root with memory, CPU and process limits, rotated logs and no extra privileges.

## Notes

### Main decisions, and what I cut

<!-- Review and edit: these are the decisions as made during the build. -->
- **FastAPI + SQLite + React, two containers.** SQLite in WAL mode with transactions for every check-then-write (scores, hints, budget), one backend process so the rate limiter and generation queue stay simple. Enough for a demo and easy to reason about.
- **Questions and hints are generated up front, at upload.** Play costs no AI and survives a provider outage.
- **Persona lines come from a handwritten set by default** (`PERSONA_LINES=fixed`). The AI only writes the questions, and each voice line is synthesized once and cached forever. AI-written lines per quiz are one setting away (`PERSONA_LINES=ai`).
- **No passwords**, as the brief says, but names can't be impersonated: the browser that claims a username keeps a secret key for it (one browser can hold several names), each attempt has a secret token, and the uploader holds a secret edit key.
- **Unlimited attempts, but only the first counts.** The correct answer is shown after each question (so players learn), which would make any replay perfect. So only a player's first attempt at a quiz is ranked and gets the hints (at most 3); later attempts are practice.
- **Voice is optional**: xAI when a key is set, otherwise the browser's voice and speech recognition, free.
- **Cut:** accounts and assignments, near-duplicate document detection, a hands-free voice conversation mode (built, then removed to keep scope tight), chat answers across languages (a question in another language than the document gets a "read the document" nudge), and horizontal scaling (see below).

### How I built it

<!-- Write this in your own words. Facts you can use: Claude Code as the main session, with project subagents in .claude/agents/ (backend-agent, ai-agent, frontend-agent build; security-agent, ai-qa-agent, release-agent review; deploy-agent commits). Order: agent setup, API contract (docs/api.md), backend core, AI pipeline, frontend, security review, v2 features (owner edits, unlimited attempts, sharing, notifications), redesign, voice and characters, spend protections, chat and history, final checks. Every step was approved before it ran and committed separately; docs/build-log.md has the timeline. -->

### One thing the AI got wrong, and how I caught it

<!-- Pick one and describe it in your own words. Candidates from the build log:
- The page's Content-Security-Policy had no media-src, so the xAI voice could never have played even with a key. Caught by a browser test that checked for console errors.
- The chat table was created before a column was added, and the code assumed every database was new; existing databases broke with "no such column". Caught when "Explain question 1" said "let's pause"; fixed with a migration and a test that starts from the old schema.
- The pattern for "what did I miss?" was written as `missed?`, which never matches "miss". Caught by a failing test while finishing an agent's work. -->

### What one quiz actually cost

From the app's own ledger (`ai_calls` table, `GET /api/quizzes/{id}/cost`), 8 quizzes made during development on OpenRouter's free model `nvidia/nemotron-3.5-super-vl:free`:

Costs are the provider-reported usage (or list prices when none is reported), as recorded by the app. They are not read from your provider bill.

- **Make:** median 1 AI call per quiz, about 1,000 input and 10,000 output tokens. **$0.00** on the free model. At the price fallbacks in `.env.example` ($0.10 / $0.50 per million tokens in/out) that is about **$0.005 per quiz**. Input is capped at 40,000 characters of document (about 10,000 tokens) however long the file is, so a 300-page PDF costs about the same as a short one.
- **Play:** **$0 of AI** for questions and hints (written at upload). Voice with xAI: every quizmaster line is shared by all quizzes and synthesized once, so all 48 lines cost about **$0.05 once, ever**, then $0 for every quiz and every play. Chat replies use the browser's voice by default. Chat: one small call per answered question, at most 10 per attempt.
- <!-- Update with the numbers from your final run with the real keys: GET /api/costs and GET /api/quizzes/{id}/cost. -->

### What breaks first with 1,000 players at once

1. **The single backend process and SQLite.** Reads are fast, but every answer, hint and finish is a write, and SQLite allows one writer at a time. With 1,000 people answering, requests queue on the database lock; past `--limit-concurrency 200` the backend answers 503. Rate limits are in memory in that one process, so they don't carry over to a second instance.
2. **Quiz generation.** At most 2 generate at once with 10 waiting (`MAX_CONCURRENT_GENERATIONS`, `GENERATION_QUEUE_MAX`), plus a global cap of 20 AI jobs an hour (`AI_JOBS_GLOBAL_LIMIT`). Under a rush of uploads most people get "too many quizzes are being made, try again".
3. **The AI provider's own rate limits and the budget.** The free tier allows 50 requests a day; a paid key has per-minute limits, and the budget guard stops spending at the cap.
4. **Polling.** The notification bell polls every 30 seconds per open tab.

Fix, in order: Postgres instead of SQLite, rate limits and the generation queue in Redis, several stateless backend instances behind a load balancer, generation as a worker pool reading a queue.

### How I'd host it on Google Cloud

- **Cloud Run** for the backend (several instances, min 1 to avoid cold starts) and for the frontend (or the static build on **Cloud Storage + Cloud CDN**), behind an **external HTTPS load balancer** with **Cloud Armor** for IP rate limiting and bot protection.
- **Cloud SQL for PostgreSQL** instead of SQLite; **Memorystore (Redis)** for rate limits; **Cloud Storage** for uploaded files and cached voice lines.
- **Cloud Tasks** (or Pub/Sub) to feed quiz generation to a separate Cloud Run worker service, so uploads never block web requests.
- **Secret Manager** for the OpenRouter and xAI keys, mounted as environment variables; nothing in the image or the repo.
- **Cloud Logging, Monitoring and Error Reporting**, with an alert on AI spend from the ledger and a **budget alert** in Cloud Billing.
- Deploys from GitHub with **Cloud Build**: run the tests, build the two images to **Artifact Registry**, deploy to Cloud Run.
