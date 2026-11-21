# The Quizmaster

Drop in a PDF or text file. A quizmaster with a personality turns it into a 5–10 question quiz, and every question shows where in the document it came from. Pick a username, play with up to 3 hints, and climb the leaderboard. When you're done, ask the quizmaster about the document or about the ones you got wrong.

There are three quizmasters to pick from: **The Archivist**, **Captain Quizbeard** and **Professor Deadpan**. They're original animated characters that react to your answers and talk to you.

## Run it

You only need **Docker** (Docker Desktop on Windows/macOS, or Docker Engine + Compose on Linux).

```bash
git clone https://github.com/rahul9908/QuizMaster.git
cd QuizMaster
./start.sh            # Windows: double-click start.cmd, or run .\start.ps1
```

That's it. It opens **http://localhost:8080**. The first build takes a few minutes. After that it starts in seconds.

Two quizzes are already in the library, so you can play straight away.

No keys? It still works, in **demo mode**: quizzes are built from the document with simple fill-in-the-blank rules instead of the AI, and the voice is your browser's. Every screen works.

### Add your keys (optional)

The first run creates a `.env` file. Open it, then restart with `./start.sh`.

```
OPENROUTER_API_KEY=...      # the AI writes the quizzes and answers chat questions
XAI_API_KEY=...             # the quizmasters get real voices
OPENROUTER_BUDGET_USD=1.5   # spending caps: the app stops just before these
XAI_BUDGET_USD=1.5
```

Set the caps a little **below** your keys' real limits. Port 8080 taken? Set `PORT=9000` in `.env`.

### Other commands

| | macOS / Linux | Windows |
|---|---|---|
| Stop (keeps your data) | `./start.sh stop` | `.\start.ps1 stop` |
| Wipe everything | `./start.sh reset` | `.\start.ps1 reset` |
| Logs | `./start.sh logs` | `.\start.ps1 logs` |
| Tests (no keys needed) | `./start.sh test` | `.\start.ps1 test` |
| Quick end-to-end check | `./scripts/smoke.sh` | `.\scripts\smoke.ps1` |

Prefer plain Docker? `cp .env.example .env && docker compose up --build`.

### Setting it up with an AI assistant

Paste this to Claude Code, Codex or any coding agent in the repo folder:

> Run this app: make sure Docker is running, then run `./start.sh` (on Windows `.\start.ps1`). Wait for "running at http://localhost:8080", then run `./scripts/smoke.sh` (Windows `.\scripts\smoke.ps1`) and tell me if all 10 steps pass. Don't change any code. If port 8080 is busy, set `PORT=9000` in `.env` and start again.

Every setting is explained in `.env.example`. The API is documented in `docs/api.md`.

## How it holds up

**Cheating.** The browser never gets the answers. Questions arrive without the correct option, the quote or the hints. Answers are checked on the server and shown only after you lock in. Hints are counted on the server: at most 3 per player per quiz. Only your first attempt counts, so replaying after seeing the answers doesn't help. Usernames have no passwords, but each one is locked to the browser that claimed it with a secret key.

**Misleading documents.** The document goes to the AI as untrusted data, wrapped in a tag it can't fake. Every question is checked after it comes back:
- its quote must appear word for word in the document, and it must support the answer
- it needs 4 distinct options
- hints can't give the answer away
- anything that reads like an instruction gets dropped

Hidden text in PDFs (white, invisible or tiny) is removed before the AI sees it.

**AI cut off mid-quiz.** Questions and hints are written when the quiz is made, so playing never needs the AI. A quiz that was still being made shows "Not ready" with a Retry button. If the AI is down, the chat answers from the document itself, and the voice switches to the browser's.

**Cost, and stopping before the limit.** Every AI call books its worst-case cost before it runs and records the real cost afterwards. Calls that would go past the cap are refused, so the app stops **before** the limit, not after. When the budget runs out, the app stays up: making new quizzes pauses, but playing, hints, scores and chat keep working. The **Cost** page shows what every quiz cost to make and to play.

**Abuse.** Each IP gets 5 uploads an hour and 15 a day, with one quiz being made at a time, plus 20 AI jobs an hour across the whole app. The same document can't be uploaded twice. Containers run as non-root, with memory and CPU limits.

## Known limits

- No passwords. A name lives in the browser that claimed it, so clearing your browser data loses it.
- Rate limits are in memory, so they reset on restart. It runs as one server process.
- Someone with a second account can play and rank on their own quiz. Only real logins would stop that.
- Deleting a quiz removes its scores for everyone.
- Each copy you run has its own library. Sharing one live library between machines means hosting it (see below).

## Notes

### Main decisions, and what I cut

<!-- Review and edit: these are the decisions as made during the build. -->
- **FastAPI + SQLite + React in two containers.** One backend process, with transactions around every check-then-write (scores, hints, budget). It's simple to run and easy to reason about.
- **Questions and hints are made once, at upload.** Playing costs nothing and survives an AI outage.
- **The quizmasters' lines are handwritten and shared.** The AI writes only the questions, and each voice line is generated once, then cached.
- **Only the first attempt counts.** Answers are shown after each question so you learn, which would make any replay perfect.
- **Quiz titles come from the document's topic**, never from a random file name.
- **Cut:** accounts and teacher assignments, near-duplicate document detection, and a hands-free voice chat mode (built, then removed to keep it tight).

### How I built it

<!-- Write this in your own words. Facts you can use: Claude Code as the main session, with project subagents in .claude/agents/ (backend-agent, ai-agent, frontend-agent build; security-agent, ai-qa-agent, release-agent review; deploy-agent commits). Order: agent setup, API contract (docs/api.md), backend core, AI pipeline, frontend, security review, v2 features (owner edits, unlimited attempts, sharing, notifications), redesign, voice and characters, spend protections, chat and history, final checks. Every step was approved before it ran and committed separately; docs/build-log.md has the timeline. -->

### One thing the AI got wrong, and how I caught it

<!-- Pick one and describe it in your own words. Candidates from the build log:
- The hidden-text filter treated a PDF's spot colour at full ink as "white" and threw away 90% of a real document, so it failed as "too short". Caught by uploading a normal 2-page PDF in a clean test copy.
- The page's Content-Security-Policy had no media-src, so the xAI voice could never have played even with a key. Caught by a browser test that checked for console errors.
- The chat table was created before a column was added, and existing databases broke with "no such column". Caught when "Explain question 1" said "let's pause"; fixed with a migration and a test. -->

### What one quiz actually cost

The numbers come from the app's own ledger, which you can see on the Cost page or at `GET /api/quizzes/{id}/cost`. They're provider-reported usage, or list prices when the provider doesn't report it. They aren't read from a provider bill.

- **Make:** one AI call, about 3k tokens in and 1k out, in about 8 seconds. A long document costs about the same as a short one, because at most 40,000 characters are sent, sampled evenly from start to end.
- **Play:** questions and hints cost $0, since they're written at upload. A chat answer is one small call, with at most 10 per attempt.
- **Voice:** the quizmasters' lines are shared by every quiz and voiced once. All of them cost about $0.05, once ever.
- <!-- Add the real numbers from your final run with the keys. -->

### What breaks first with 1,000 players at once

1. **SQLite and the single backend process.** Every answer is a write, and SQLite handles one writer at a time, so requests queue up. Rate limits live in that one process.
2. **Quiz generation.** At most 2 quizzes are made at once, with 10 waiting, and 20 an hour in total. In a rush, most people get "busy, try again".
3. **The AI provider's own rate limits, and the budget cap.**

The fix, in order: Postgres, then Redis for limits and the queue, then several backend instances behind a load balancer, then a worker pool for generation.

### How I'd host it on Google Cloud

- **Cloud Run** for the backend and frontend, behind an HTTPS load balancer with **Cloud Armor**.
- **Cloud SQL (Postgres)** instead of SQLite, **Memorystore (Redis)** for rate limits, and **Cloud Storage** for uploads and cached voice lines.
- **Cloud Tasks** to hand quiz generation to a separate worker.
- **Secret Manager** for the keys, and a **billing budget alert** on top of the app's own caps.
- **Cloud Build** runs the tests on every push, then deploys.
