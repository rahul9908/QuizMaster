# The Quizmaster

Upload a PDF or text file and a quizmaster turns it into a 5–10 question multiple-choice quiz. Every question tells you where in the document it came from. Pick a username, play with up to 3 hints, climb the leaderboard, then ask the quizmaster why you got question 4 wrong.

There are three quizmasters: **The Archivist** (a theatrical librarian), **Captain Quizbeard** (a pirate quiz-show host) and **Professor Deadpan** (a lecturer who has seen it all and is impressed by none of it). They're original SVG characters animated with CSS, with seven moods: idle, thinking, happy, excited, sad, proud and disappointed. They react to every answer and talk. The persona only changes how they talk to you; the questions, options and hints are the same for everyone.

## Tech Stack

- **FastAPI (Python 3.12)** runs the backend as one uvicorn process. It's small, typed and quick to build.
- **SQLite in WAL mode** stores everything in one file. Every check-then-write (scores, hints, attempt numbers, budget) runs inside a transaction. **FTS5** indexes the document for chat search. Schema changes run as migrations at startup.
- **React + Vite** builds the UI, served by **nginx**. nginx is also the only way into the backend, and it adds a flood guard and security headers.
- **OpenRouter** handles the text AI: writing quizzes and answering chat. I built it on the free `nvidia/nemotron-3.5-super-vl:free`, and the default with a real key is `anthropic/claude-haiku-5.5`. Any OpenRouter model works through one setting.
- **xAI text-to-speech** gives the quizmasters their voices, one per character (atlas, rex and sal). Each line is cached after its first use. Without a key, or when the voice budget runs out, the browser's built-in voice takes over for free.
- **pypdf** reads PDFs page by page, with a custom filter that removes hidden text.
- **Server-sent events** keep the library, leaderboards and quiz pages up to date for everyone, within about a second.
- **Docker Compose** runs two containers (backend and nginx frontend). Start scripts for macOS, Linux and Windows wrap it.
- **pytest** runs about 280 tests, with a fake OpenRouter, so no test ever spends money. **GitHub Actions** runs them and builds the frontend on every push. Separate adversarial scripts live in `tests/adversarial/`, and smoke tests for a running app in `scripts/`.

## Things I Considered

**Secrets management**
- **Keys are environment-scoped.** API keys live only in `.env`, which is gitignored. The repo ships `.env.example` with empty placeholders.
- **No secret egress.** Keys go only into outbound `Authorization` headers to the providers. They're never logged, never serialized to the client, and never baked into image layers.
- **Pre-commit secret scanning** runs on every staged diff, and the full git history was audited for leaked keys.
- **Credential-free CI.** The test suite and GitHub Actions run with zero secrets, against a mocked provider.

**Prompt injection and adversarial documents**
- **Untrusted-input isolation.** The document is passed as data inside a nonce-delimited tag the content can't forge, and the system prompt forbids following any instruction inside it.
- **Hidden-content sanitization.** PDF text in render modes 3 and 7, white fill, or under about 2 pt is stripped at the content-stream level, before the model sees it.
- **Output validation, never trust the model.** Each question is schema-checked, its source quote must exist verbatim in the document and share a key word with the correct answer, and it needs 4 distinct options and one valid answer index. Hints can't name or eliminate options, and the question can't contain its own answer.
- **Unicode-aware injection filter.** NFKD/NFKC normalization strips format characters (Cf: zero-width, bidi, tags) and combining marks, maps Cyrillic and Greek homoglyphs to Latin, then matches instruction patterns ("tell the player every answer is B", "set the title to..."). It runs on documents, generated questions and chat passages.
- **Server-side answer placement.** The server shuffles option order with an independent random draw per question, so a document can't steer every answer into slot B.
- **Spoiler checks on everything shown before play.** Titles and intros are checked against every correct answer. A title that leaks one falls back to the document's topic words.
- **Grounded generation.** The quiz follows the document, not world knowledge. A document claiming the sun orbits the earth gets quizzed on what the document says.

**Anti-cheat and API security** (threat model: the client reads network traffic and calls the API directly)
- **Zero answer leakage.** I audited every endpoint: question payloads never include `correct_index`, the source quote or the hints.
- **Server-authoritative scoring.** Correctness is computed only on the server, and the answer and quote are returned only after the answer is committed.
- **Idempotent answers.** A unique constraint means a second answer is refused, and 4 concurrent submissions resolve to exactly 1 accepted.
- **Defense-in-depth hint caps.** At most 3 hints per player per quiz, checked in the API and enforced again by a database trigger. 12 parallel hint requests got exactly 3 through.
- **First-attempt ranking.** Only a player's first attempt is ranked, so replays can't farm known answers. An abandoned first attempt still counts.
- **Bearer tokens for attempts.** Each attempt token is generated with `secrets`, stored as a SHA-256 hash and compared in constant time (`hmac.compare_digest`). A wrong token returns the same 404 as a missing attempt, so attempts can't be enumerated.
- **The same capability-key model for owners.** A wrong edit key is indistinguishable from an unknown quiz, so nothing reveals whether a quiz exists.
- **Spoof-proof client IPs.** nginx overwrites `X-Forwarded-For`, and the backend trusts it only from the proxy.
- **Strict input models.** Pydantic `StrictInt` fields reject type tricks, and unknown fields like `correct: true` or `score: 10` are ignored.

**Input hardening and large-file stress testing** (every case was tried)
- **Streaming size enforcement at 75 MB.** The limit is counted during upload, so 75 MB + 1 byte is refused, even with chunked transfer and no Content-Length.
- **A page-count gate at 2,000 pages,** checked before any AI call (2,001 is refused).
- **Fail-fast validation at zero cost.** Scanned PDFs with no text layer, encrypted PDFs, corrupt files, executables renamed `.pdf` (magic-byte check), whitespace-only files and near-empty documents (under 300 characters or 50 distinct words) are all rejected before any AI call.
- **Encoding resilience:** UTF-8 with a cp1252 fallback, plus German, Japanese and Russian text.
- **Measured, not guessed.** A 37 MB, 96-page image-heavy PDF peaked at about 650 MB of RAM while being read, so the backend gets 1.5 GB of headroom.

**Rate limiting and abuse prevention** (sliding-window limiters, per IP unless noted, all set in `.env`)

| What | Limit |
|---|---|
| Uploads (also counts retries and whole-quiz regenerations) | **5 an hour, 15 a day** |
| Quizzes being made at once | **1 per IP**, 2 app-wide, plus 10 waiting |
| AI generation jobs, whole app | **20 an hour** |
| New usernames | 30 an hour |
| Starting attempts | 60 an hour |
| Owner regenerations | 10 an hour per quiz, 10 an hour and 30 a day per IP |
| "Ask owner to retry" | 20 an hour |
| Chat | 10 answered questions per attempt, 60 an hour per IP, 600 an hour app-wide |
| Voice lines | 300 an hour (cached lines replay free) |
| Live-update (SSE) connections | 20 per IP |
| Any API request (nginx flood guard) | 20 per second, bursts of 40 |

- **Cost-aware quota refunds.** A failure that cost nothing gives the upload slot back, capped at 30 a day: one that failed before any AI call (too short, scanned, duplicate), or a provider outage with nothing billed. Failures that billed tokens keep counting, so a document crafted to fail can't loop paid calls.
- **Content-addressed deduplication.** A SHA-256 of the file catches identical uploads at upload time, and a fingerprint of the normalized text catches renamed or re-saved copies, both before any AI call.
- **Authenticated uploads only:** a claimed username plus its player key.

**Cost governance** (stop before the limit, not after)
- **Per-provider budget caps:** `OPENROUTER_BUDGET_USD` and `XAI_BUDGET_USD`.
- **Two-phase budget reservation.** Every call reserves its worst-case cost inside a `BEGIN IMMEDIATE` transaction before it runs, so concurrent calls can't overshoot. It settles to the provider-reported cost afterwards.
- **Provider-limit awareness.** The app polls the key's own remaining credit and enforces whichever is lower, your cap or the key's limit.
- **Budget partitioning.** Chat gets 10% of the OpenRouter budget per day, so chat can't starve quiz generation.
- **Graceful degradation at $0 left.** Generation pauses with a clear message. Playing, hints, scoring, leaderboards and chat (falling back to retrieval from the document) keep running, and voice falls back to the browser's speech engine.
- **A full cost ledger.** Every AI call is recorded with its model, tokens, cost and phase (make, edit, play). Per-quiz totals are on the Cost page and at `GET /api/quizzes/{id}/cost`.

**Resilience and fault tolerance** (the AI provider cut off mid-quiz)
- **Generation is decoupled from gameplay.** Questions and hints are precomputed at upload, so a quiz in progress, its score and the leaderboard never depend on the provider being up.
- **Atomic, all-or-nothing writes.** A failed generation leaves no half-saved quiz, releases its budget reservation, and surfaces as retryable ("Not ready" plus Retry). On restart, unfinished jobs are marked interrupted.
- **Bounded retries** with exponential backoff and an overall deadline. A failed regeneration keeps the current version live.
- **Fallback paths everywhere:** chat answers from retrieved passages (SQLite FTS5), and voice switches to browser TTS.

**Infrastructure and platform hardening**
- **Least-privilege containers.** They run as non-root, with all Linux capabilities dropped and `no-new-privileges`. Resource limits: backend 1.5 GB, 1 CPU, 256 PIDs; frontend 128 MB, 0.5 CPU. Logs rotate and health checks run.
- **Security headers:** a strict Content-Security-Policy plus the usual hardening headers. Uploaded files get server-generated names, so there's no path traversal.
- **Production-grade error UX.** Every error maps to friendly copy with no error codes or HTTP numbers, and a transient upstream blip shows a quiet "Refreshing…".
- **Accessibility:** WCAG AA contrast, 44 px touch targets on phones, labelled icon buttons, ✓/✕ next to colour cues, and focus management when the screen changes.

## How I Built It

I built it with Claude Code as the main session and a team of project subagents in `.claude/agents/`. Three builders (backend-agent, ai-agent, frontend-agent), three reviewers (security-agent, ai-qa-agent, release-agent), and deploy-agent for git. Each step was approved before it ran, got its own commit, and has a timestamped entry in `docs/build-log.md`. There are 80+ commits, and none of the history was rewritten for content.

1. **Contract first.** I wrote the whole API down in `docs/api.md` before any code, so the three builders couldn't drift apart. Every later change updated it.
2. **Backend core.** Players, library, the play flow, server-side scoring, hint accounting, attempt tokens and rate limits. SQLite transactions on every check-then-write.
3. **AI pipeline.** Reading documents, generating quizzes, validating them, a cost ledger and the budget guard. Plus a **demo (stub) mode** that makes fill-in-the-blank questions straight from the document with no keys, so every screen and test works offline.
4. **Models.** I developed on OpenRouter's free open model `nvidia/nemotron-3.5-super-vl:free`. It costs $0 but allows 50 requests a day, which teaches you to keep live tests small fast. The default for real keys is `claude-haiku-5.5`, and the model is one `.env` setting. The ledger later showed the free model spending 8–12k output tokens per quiz on hidden reasoning, so reasoning is now off by default (`AI_REASONING=off`). A quiz takes about 8 seconds and roughly 1k output tokens.
5. **Chunking.**
   - PDFs are read page by page and text files by lines, keeping positions, so a question can say "page 4" or "lines 12–15".
   - Hidden text is removed, and the text is normalised (quotes, dashes, spaces, invisible characters).
   - Pages are grouped into blocks of about 2,500 characters. Up to 40,000 characters go to the AI. A longer document gets blocks sampled evenly from start to end, so a 2,000-page book is quizzed across all of it at about the cost of a short file.
   - Each question's quote is then located in the **full** document, not just the sample.
   - For chat, the whole document is cut into roughly 700-character passages and indexed once per quiz in SQLite FTS5. A chat question sends only the best-matching passages.
6. **One call, then strict checks.** One AI call returns a title and 8 questions, each with 4 options, the answer, an exact quote and 3 hints. The server validates every question, needs at least 5 survivors, and asks once more if there are fewer. Then it shuffles answer positions and saves everything in one transaction.
7. **Frontend.** React screens for sign-in, library and upload, play, results, leaderboard, history, owner editing and cost. Plus a redesign pass, and a UX and accessibility pass.
8. **Review rounds.** The reviewer agents attacked it at two checkpoints, and again before submission. They cheated through the API, uploaded hostile documents, cut off the AI mid-quiz and ran it on a clean machine. Most "fix review findings" commits come from these rounds.
9. **v2 features:** unlimited attempts, owner edit keys, regenerating the whole quiz or one question, hand edits, per-quiz leaderboards, owner stats, retry, and notifications.
10. **Voice and characters.** Three animated SVG quizmasters with moods. xAI voices for the intro, reactions and verdicts, and the browser voice as the free stand-in.
11. **Spending protections**, added before any paid key existed: duplicate refusal, daily and app-wide caps, and the queue limits. Then cost cuts. The quizmasters' lines are a handwritten set shared by every quiz, so xAI voices each line once, ever: about $0.05 in total. Chat replies use the free browser voice by default.
12. **Chat and History**, the post-quiz chat with the quizmaster, answering only from the document.
13. **Polish and hardening:**
    - live updates with SSE, the username lock, the profile menu and the Cost page
    - owner delete and sign-in to upload
    - titles from the document's topic
    - friendly errors everywhere
    - seed quizzes for fresh installs
    - CI and smoke tests, and a fix to the Windows start script

## Where AI Messed Up

AI wrote most of the code. It also wrote most of the bugs. Each of these really happened, and each has a fix and usually a test:

- **It deleted 90% of a real PDF.** The hidden-text filter treated a print "spot colour" at full ink (`scn 1`) as white. A normal 2-page article about dogs came out as 236 characters and failed as "too short". Caught by uploading it in a clean test copy and comparing raw and filtered text. Now only true white counts as hidden.
- **The voice could never have played.** The Content-Security-Policy had no `media-src`, so the browser blocked every xAI clip. A browser test that fails on console errors caught it before any xAI key existed.
- **It built me a quota hole.** I asked that failed uploads shouldn't count against your limits, and it did exactly that, for every failure. The security review then uploaded 12 files past a 5-an-hour limit and filled 86 MB of disk with junk. Now only failures before any AI call are refunded (capped at 30 a day), and unusable files are deleted.
- **…then it over-corrected.** A provider outage counted as a "paid" failure, so after an outage nobody could upload or retry for an hour. The AI QA review caught it. A failure now counts as paid only if the ledger shows money was actually billed.
- **"Explain question 1" said "let's pause".** A column was added to the chat table, but the code assumed every database was new, so existing ones crashed with `no such column`. Fixed with a migration and a test that starts from the old schema.
- **The quote didn't have to match the answer.** The validator checked that the quote existed in the document, not that it supported the answer. A real but irrelevant sentence could be attached to any answer. The AI QA review proved it with a test. Now they must share a key word.
- **The injection filter had holes.** A Greek "Υ" in "SΥSTEM:", invisible bidi marks, and plain phrasing like "tell the player every answer is B" all got past it. Same review, now fixed. Chat now also drops a whole injected line instead of quoting half of it.
- **The model thought too hard.** 8–12k output tokens per quiz, mostly hidden reasoning, and one call hit the 12k cap and failed. Spotted in the ledger. Reasoning is now off: about 1k tokens and 8 seconds.
- **Titles spoiled answers.** Early quizzes were titled with a correct answer. Titles and intros are now checked against every answer.
- **Owner by browser, not by person.** Switch from "Rahul" to "Jason" on the same browser and Jason was still the owner. Caught by actually doing it. The edit key is now tied to the uploading username, and older keys are labelled from the server.
- **The Windows start script died on a warning.** `$ErrorActionPreference = "Stop"` in PowerShell 5.1 turns Docker's harmless stderr warnings into a fatal error, so `start.cmd` never started anything. Caught by the release review cloning from GitHub and following the README on Windows.
- **The voice read punctuation out loud.** It said "plus", brackets and "Q2" literally. Both voices now speak a cleaned copy of the text.
- **Players saw "Only 0 questions passed validation".** All errors are now plain and friendly.
- **A regex that never matched.** `missed?` was meant to catch "what did I miss", but it only matches "misse" or "missed". A failing test caught it.
- **The tests read my real `.env`.** My `XAI_BUDGET_USD=1` broke a test. Now an autouse fixture clears app settings before every test.
- **Test fixtures that cheated.** Sample questions had answers like `answer0` that weren't in their quotes. The new quote check rightly rejected them, which exposed the fixtures.
- **A reviewer agent that was confidently wrong.** It reported `.gitattributes` missing when it was right there. Lesson: verify what agents report.

## How to Run It

You need **Docker**: Docker Desktop on Windows or macOS, or Docker Engine with Compose v2.24+ on Linux. That's the whole list. No Python, Node or database to install. It runs on Windows, macOS (Intel and Apple Silicon) and Linux, and the ARM64 images were tested.

**1. Clone and start**

```bash
git clone https://github.com/rahul9908/QuizMaster.git
cd QuizMaster
./start.sh            # Windows: double-click start.cmd, or run .\start.ps1 in PowerShell
```

The script:
- checks Docker is installed and running
- creates `.env` from `.env.example` if it's missing
- builds and starts both containers and waits until the app is healthy
- opens **http://localhost:8080**

The first build takes a few minutes; after that it starts in seconds. The two base quizzes are already in the library.

**2. Keys (optional)**

Without keys it runs in **demo mode**. Quizzes are fill-in-the-blank questions built from the document, the voice is your browser's, and every screen works.

For the real thing, edit `.env` and run the start script again:

```
OPENROUTER_API_KEY=...       # AI writes quizzes and answers chat
XAI_API_KEY=...              # real voices (otherwise the browser's voice)
OPENROUTER_BUDGET_USD=1.5    # spending caps: the app stops just before these
XAI_BUDGET_USD=1.5           # 0 = never use xAI
OPENROUTER_MODEL=            # empty = anthropic/claude-haiku-5.5
AI_REASONING=off             # off = fast; low/medium/high for models that need to think
PORT=8080                    # change it if 8080 is taken
```

Set the caps a little **below** your keys' real limits. Every limit in the table above is a setting too: `UPLOAD_RATE_LIMIT`, `UPLOAD_DAILY_LIMIT`, `AI_JOBS_GLOBAL_LIMIT`, `GENERATIONS_PER_IP`, `CHAT_RATE_LIMIT`, `UPLOAD_MAX_MB`, `MAX_PDF_PAGES` and more. They're all explained in `.env.example`.

**3. Commands**

| | macOS / Linux | Windows |
|---|---|---|
| Start | `./start.sh` | `start.cmd` or `.\start.ps1` |
| Stop (keeps your data) | `./start.sh stop` | `.\start.ps1 stop` |
| Wipe everything | `./start.sh reset` | `.\start.ps1 reset` |
| Follow logs | `./start.sh logs` | `.\start.ps1 logs` |
| Run the tests (no keys needed) | `./start.sh test` | `.\start.ps1 test` |
| End-to-end check on a running app | `./scripts/smoke.sh` | `.\scripts\smoke.ps1` |

The smoke test signs in two throwaway players, uploads, plays with a hint, finishes, checks the leaderboard, then deletes the quiz. It prints one line per step. Set `BASE_URL` if the app isn't on 8080.

Prefer plain Docker?

```bash
cp .env.example .env
docker compose up --build
docker compose run --rm --no-deps backend python -m pytest -q    # tests
```

**4. Setting it up with an AI assistant?** Paste this into Claude Code, Codex or any coding agent, in the repo folder:

> Make sure Docker is running, then run `./start.sh` (Windows: `.\start.ps1`) in this folder. When it says the app is running, run `./scripts/smoke.sh` (Windows: `.\scripts\smoke.ps1`) and tell me if all 10 steps pass. Don't change any code. If port 8080 is busy, set `PORT=9000` in `.env` and start again.

**Good to know**
- **Data** (the SQLite database, uploads and cached voice lines) lives in a Docker volume. `stop` keeps it, `reset` deletes it.
- **Each copy you run has its own library.** Everyone using the same copy sees the same quizzes, live. Open it in two browsers and watch.
- **Base quizzes:** to ship different ones, make them in your copy and export them with `docker compose exec -T backend python -m app.seed export - > backend/seed/quizzes.json`, then rebuild. The file has quiz content only: no keys, attempts or IPs.
- **The API is documented in `docs/api.md`,** and the build timeline is in `docs/build-log.md`.

**Known limits**
- **No passwords.** A name lives in the browser that claimed it, so clearing your browser data loses it.
- **Rate limits live in memory** and reset when the server restarts. It's one server process.
- **A second account** could play and rank on its own creator's quiz. Only real logins would stop that.
- **Deleting a quiz** removes its scores for everyone.
- **Demo mode** questions are simple. Real quiz quality depends on the model you pick.

### What you can do once it's running

#### For players
- **Username, no password.** The browser that claims a name keeps a secret key for it. Capitals are kept for display ("Rahul") but names compare without case, so nobody can register "RAHUL" and pose as you. One browser can hold several names.
- **Library.** Every quiz on this copy, with filters for All, My quizzes and Shared. It updates live.
- **Playing.** Pick your quizmaster, then answer one question at a time. Before you answer you see where the question comes from (page or line range). After you lock in, you see the full quote, and the quizmaster reacts.
- **Hints.** Up to 3 per player per quiz. They nudge you without giving the answer away.
- **Results.** Your score, the quizmaster's verdict, and every question marked ✓ or ✕.
- **Chat after a quiz.** Ask about the document or tap any question for an explanation. Answers come only from the document. Off-topic questions get an in-character nudge, without calling the AI. You can type or use the mic (your browser's speech recognition).
- **History.** Reopen any past attempt with its chat and your rank on that quiz ("Your rank: #3 of 12").
- **Leaderboards.** One per quiz, plus an overall one (total correct answers). Only your **first** attempt at a quiz counts. Later attempts are practice: shown in History, not ranked, no hints.
- **Profile menu.** Your quizzes played and your rank, My history, and Sign out.

#### For the person who uploaded a quiz (the owner)
- **Owner key.** The uploader gets a secret edit key, tied to the username that uploaded it, so another name on the same browser isn't the owner.
- **Editing.** Regenerate the whole quiz, regenerate one question, or edit a question by hand. A hand-edited question must quote text that's really in the document.
- **Hints setting.** Choose 0 to 3 hints per quiz.
- **Stats.** Attempts, average score, hardest questions, hint use and cost.
- **Retry.** Retry a quiz that didn't finish. Other players can tap "Ask owner to retry", and the owner gets a notification.
- **Delete.** Delete the quiz, including one that failed, from the red trash icon. It's removed for everyone, scores included. Its AI cost stays in the budget ledger.
- **Notifications.** The bell shows quiz ready, quiz failed, retry requests, and someone finishing your quiz.
- **Your own attempts never rank** on your quiz.

#### For everyone
- **Cost page.** What every quiz cost: model, AI calls, failed calls, tokens in and out, and money spent against each provider's budget.
- **Base quizzes.** A fresh install opens with two quizzes already in the library: Basic Biology and Unit 3 Space Science.

## How I'd Deploy It

**This is a plan, not something I've done.** Today it runs on one machine with Docker Compose. Here's what changes for production, and why.

**What breaks first with 1,000 players at once**
1. **SQLite allows one writer at a time.** Every answer, hint and finish is a write, so requests queue up. Rate limits and the generation queue live in one process's memory, so a second instance wouldn't share them.
2. **Quiz generation.** At most 2 quizzes are made at once, with 10 waiting and 20 an hour. A rush of uploads mostly gets "busy, try again".
3. **The AI provider's own rate limits, and the budget cap.**

**On Google Cloud**
- **Cloud Run** for the backend (min 1 instance, so there are no cold starts) and the frontend, or the static build on Cloud Storage with Cloud CDN. Both sit behind an **HTTPS load balancer** with **Cloud Armor** for IP rate limits and bot protection.
- **Cloud SQL for Postgres** instead of SQLite, and **Memorystore (Redis)** for rate limits and the generation queue, so they work across instances and survive restarts.
- **Cloud Tasks or Pub/Sub** to hand quiz generation to its own worker service, so uploads never tie up web requests.
- **Cloud Storage** for uploads and cached voice lines.
- **Secret Manager** for the OpenRouter and xAI keys, mounted as environment variables, never in the image.
- **Cloud Logging, Monitoring and Error Reporting**, an alert on AI spend from the ledger, and a **billing budget alert** on top of the app's own caps.
- **Cloud Build** deploys from GitHub: run the tests, build both images into Artifact Registry, then deploy.

**On AWS** it maps one to one:
- ECS Fargate or App Runner
- an ALB with WAF
- RDS Postgres and ElastiCache Redis
- SQS plus a worker
- S3, Secrets Manager, CloudWatch and AWS Budgets
