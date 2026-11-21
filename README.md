# The Quizmaster

Upload a PDF or text file and a quizmaster turns it into a 5–10 question quiz, with every question pointing to where it came from in the document. Pick a username, use up to 3 hints, climb the leaderboard, then ask the quizmaster why you got question 4 wrong.

There are three quizmasters: **The Archivist**, **Captain Quizbeard** and **Professor Deadpan**. They're original animated SVG characters with moods, and they talk. All three judge you; they just do it in different accents.

## Tech Stack

- **FastAPI (Python 3.12)** for the backend. It's small, typed, and the docs write themselves.
- **SQLite (WAL mode)** for storage. One file, transactions around every check-then-write (scores, hints, budget), and FTS5 for searching the document in chat.
- **React + Vite** for the UI, served by **nginx**, which is also the only door into the backend.
- **OpenRouter** for the text AI (quiz writing and chat). I used a free model while building, and `claude-haiku-5.5` is the default with a real key.
- **xAI** text-to-speech for the voices. Without a key, the browser's built-in voice fills in for free.
- **Server-sent events**, so the library and leaderboards update live for everyone.
- **Docker Compose**: two containers and one command.
- **pytest** with about 280 tests, plus GitHub Actions running them on every push.

## Things I Considered

- **Answer keys never reach the browser.** I checked every endpoint: questions arrive without the correct option, the quote or the hints.
- **Answers are checked on the server**, and the answer is revealed only after you lock in. Answering twice gets refused.
- **Hints are counted server-side:** at most 3 per player per quiz, enforced again in the database.
- **Only your first attempt counts**, so replaying after seeing the answers doesn't help.
- **No passwords, but no impersonation either.** A username is locked to the browser that claimed it with a secret key, each attempt has a secret token, and the uploader gets a secret edit key.
- **Credentials stay in `.env`.** Keys are gitignored, never logged, never sent to the browser, and never in the image. CI runs without any.
- **The document is treated as hostile.** It's sent to the AI wrapped in a tag it can't fake, and hidden PDF text (white, invisible, tiny) is stripped first.
- **Every generated question is validated:** the quote must exist word for word and support the answer, there must be 4 distinct options, no hint may give the answer away, and anything that reads like an instruction is dropped.
- **It stops before the budget, not after.** Every AI call reserves its worst-case cost first and books the real cost after, and anything that won't fit under your cap is refused.
- **Running out of money doesn't break it.** New quizzes pause, while playing, hints, scores and chat keep working.
- **Big uploads were stress-tested:** 50 MB, 1500 pages (one over gets refused), scanned PDFs, password-protected ones, 1-sentence ones and binaries renamed `.pdf`.
- **Rate limits:** 5 uploads an hour and 15 a day per IP, one quiz being made at a time, and 20 AI jobs an hour app-wide.
- **Duplicate documents are refused,** including a renamed or re-saved copy, before any AI call.
- **The AI can disappear mid-quiz and nobody notices.** Questions and hints are written at upload, so playing never needs the AI.
- **Containers** run as non-root, with memory, CPU and process limits, and no extra privileges.

## How I Built It

I built this with Claude Code as the main session and a small team of project subagents (`.claude/agents/`). Three of them built things (backend, AI, frontend), three reviewed (security, AI QA, release), and one handled git. I approved each step before it ran, and each one is a separate commit. `docs/build-log.md` has the timeline.

1. **The contract first.** I wrote the API down (`docs/api.md`) before any code, so the three builders couldn't drift apart.
2. **Models.** I started on OpenRouter's free open models (`nvidia/nemotron-3.5-super-vl:free`) so building cost nothing. The free tier allows 50 requests a day, which is a great way to learn to keep live tests small. There's also a **demo mode** with no keys at all: it makes fill-in-the-blank questions straight from the document, so every screen and test works offline.
3. **Chunking.** PDFs are read page by page and text files line by line, so every question can say "page 4" or "lines 12–15". Pages are grouped into blocks of about 2,500 characters. If the document is over 40,000 characters, blocks are sampled evenly from start to end. A 1,500-page book gets questions from all of it at roughly the cost of a short one. For chat, the document is split into roughly 700-character passages and indexed once in SQLite FTS5. A question pulls only the best-matching passages.
4. **Generate once, play forever.** Questions, options, quotes and 3 hints per question are all written in one AI call at upload. Then the server validates everything and shuffles the answer positions itself, so the model can't put every answer in slot B.
5. **Reviews, then attacks.** The reviewer agents tried to cheat through the API, uploaded hostile documents, and cut off the AI mid-quiz. Most of the fixes in the history come from those rounds.
6. **Personality, cheaply.** The quizmasters' lines are handwritten and shared by all quizzes. xAI voices each line once and it's cached, so all the voice lines cost about $0.05 in total, once ever.
7. **Then the long tail:** real-time updates, a username lock, the post-quiz chat, a Cost page, owners editing or deleting their quizzes, and two seeded quizzes so a fresh install isn't empty.

## Where AI Messed Up

AI wrote most of the code. It also wrote most of the bugs. Here are the good ones:

- **It deleted 90% of a real PDF.** The hidden-text filter treated a spot colour at full ink (`scn 1`) as white, so a normal 2-page dog article came out as 236 characters and failed as "too short". I caught it by uploading the PDF in a clean test copy and comparing raw text with filtered text. Now only true white counts as hidden.
- **The voice could never have played.** The page's Content-Security-Policy had no `media-src`, so the browser blocked every xAI audio clip. A browser test that fails on console errors caught it before any key existed.
- **It built a quota hole for me.** I asked that failed uploads shouldn't count against your limits. It did exactly that, for every failure. The security review then uploaded 12 files past a 5-an-hour limit and filled 86 MB of disk. Now only failures that happen before any AI call get refunded, capped at 30 a day, and unusable files are deleted.
- **"Explain question 1" said "let's pause".** The chat table got a new column, but the code assumed every database was new, so existing ones crashed with `no such column`. Fixed with a migration and a test that starts from the old schema.
- **The model thought too hard.** The ledger showed 8–12k output tokens per quiz, mostly hidden reasoning, and one call hit the 12k cap and failed. Turning reasoning off got a quiz down to about 1k tokens and 8 seconds.
- **Titles spoiled answers.** An early version happily titled quizzes with a correct answer. Titles and intros are now checked against the answers and fall back to the document's topic.
- **A regex that never matched.** `missed?` was meant to catch "what did I miss", but it only ever matches "misse" or "missed". A failing test caught it.

## How to Run It

You need **Docker** (Docker Desktop on Windows/macOS, or Docker Engine + Compose v2.24+ on Linux). That's the whole list.

```bash
git clone https://github.com/rahul9908/QuizMaster.git
cd QuizMaster
./start.sh            # Windows: double-click start.cmd, or run .\start.ps1
```

It creates `.env`, builds, waits until the app is healthy, and opens **http://localhost:8080**. The first build takes a few minutes. Two quizzes are already in the library.

**No keys?** It runs in demo mode, and everything works with simpler questions.

**With keys**, edit `.env` and run `./start.sh` again:

```
OPENROUTER_API_KEY=...      # AI writes quizzes and answers chat
XAI_API_KEY=...             # real voices (otherwise the browser's voice)
OPENROUTER_BUDGET_USD=1.5   # caps: the app stops just before these
XAI_BUDGET_USD=1.5
OPENROUTER_MODEL=           # empty = anthropic/claude-haiku-5.5
PORT=8080                   # change it if 8080 is taken
```

Set the caps a little below your keys' real limits. Every other setting is explained in `.env.example`.

| | macOS / Linux | Windows |
|---|---|---|
| Stop (keeps data) | `./start.sh stop` | `.\start.ps1 stop` |
| Wipe everything | `./start.sh reset` | `.\start.ps1 reset` |
| Logs | `./start.sh logs` | `.\start.ps1 logs` |
| Tests (no keys) | `./start.sh test` | `.\start.ps1 test` |
| End-to-end check | `./scripts/smoke.sh` | `.\scripts\smoke.ps1` |

Prefer plain Docker? Run `cp .env.example .env && docker compose up --build`.

**Using an AI assistant to set it up?** Paste this:

> Make sure Docker is running, then run `./start.sh` (Windows: `.\start.ps1`) in this folder. When it says the app is running, run `./scripts/smoke.sh` (Windows: `.\scripts\smoke.ps1`) and tell me if all 10 steps pass. Don't change any code. If port 8080 is busy, set `PORT=9000` in `.env` and start again.

**Known limits:**
- Each copy you run has its own library.
- Rate limits live in memory, so they reset on restart.
- Someone with a second account could play their own quiz.
- Deleting a quiz removes its scores.

## How I'd Deploy It

This is the plan, not something I've done. Right now it runs on one machine with Docker.

On **Google Cloud**:
- **Cloud Run** for the backend and frontend, behind an HTTPS load balancer with **Cloud Armor** for bot and IP protection.
- **Cloud SQL (Postgres)** instead of SQLite, because SQLite allows one writer at a time and that's the first thing 1,000 players would break.
- **Memorystore (Redis)** for rate limits and the generation queue, so they survive restarts and work across instances.
- **Cloud Tasks** feeding quiz generation to its own worker service, so uploads never tie up web requests.
- **Cloud Storage** for uploads and cached voice clips, and **Secret Manager** for the keys.
- **Cloud Build**: tests, then images, then deploy. A **billing budget alert** sits on top of the app's own spending caps.

AWS works the same way: ECS Fargate, RDS Postgres, ElastiCache, SQS, S3 and Secrets Manager.
