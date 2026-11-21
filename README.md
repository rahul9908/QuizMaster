# The Quizmaster

Upload a PDF or text file and a quizmaster turns it into a 5–10 question multiple-choice quiz. Every question tells you where in the document it came from. Pick a username, play with up to 3 hints, climb the leaderboard, then ask the quizmaster why you got question 4 wrong.

| Quizmaster | Vibe |
|---|---|
| **The Archivist** | A theatrical librarian |
| **Captain Quizbeard** | A pirate quiz-show host |
| **Professor Deadpan** | Has seen it all, impressed by none of it |

They're original SVG characters animated with CSS, with seven moods: idle, thinking, happy, excited, sad, proud and disappointed. They react to every answer and they talk. The persona only changes how they talk to you; questions, options and hints are the same for everyone.

## Tech Stack

| Piece | What it does here |
|---|---|
| **FastAPI** (Python 3.12) | The backend: one uvicorn process. Small, typed, quick to build. |
| **SQLite** (WAL mode) | Everything in one file. Every check-then-write (scores, hints, attempt numbers, budget) runs in a transaction. Migrations run at startup. |
| **SQLite FTS5** | Searches the document for chat answers |
| **React + Vite** | The UI |
| **nginx** | Serves the UI and is the only way into the backend. Adds a flood guard and security headers. |
| **OpenRouter** | Writes the quizzes and answers chat. Built on the free `nvidia/nemotron-3.5-super-vl:free`; with a real key the default is `anthropic/claude-haiku-5.5`, and a free model is the fallback. |
| **xAI TTS** | The quizmasters' voices (atlas, rex, sal), cached after first use. Without a key, the browser's voice fills in for free. |
| **pypdf** | Reads PDFs page by page, plus a custom filter that strips hidden text |
| **Server-sent events** | Live library, leaderboards and quiz pages for everyone, within about a second |
| **Docker Compose** | Two containers, wrapped by start scripts for macOS, Linux and Windows |
| **pytest + GitHub Actions** | About 290 tests against a fake OpenRouter (no test spends money), run on every push. Adversarial scripts are in `tests/adversarial/`, smoke tests in `scripts/`. |

## Things I Considered

**Secrets management**

| Safeguard | How |
|---|---|
| Environment-scoped keys | Keys live only in `.env` (gitignored). The repo ships `.env.example` with empty placeholders. |
| No secret egress | Keys go only into outbound `Authorization` headers. Never logged, never sent to the client, never baked into image layers. |
| Secret scanning | Every staged diff is scanned before commit, and the full git history was audited |
| Credential-free CI | Tests and GitHub Actions run with zero secrets, against a mocked provider |

**Prompt injection and adversarial documents**

| Safeguard | How |
|---|---|
| Untrusted-input isolation | The document goes in as data, inside a nonce-delimited tag it can't forge. The system prompt forbids following anything inside it. |
| Hidden-content sanitization | PDF text in render modes 3/7, white fill, or under about 2 pt is stripped at the content-stream level, before the model sees it |
| Output validation | Each question is schema-checked. Its quote must exist verbatim in the document and share a key word with the answer. It needs 4 distinct options and one valid answer. Hints can't name or eliminate options, and the question can't contain its answer. |
| Unicode-aware injection filter | NFKD/NFKC normalization strips zero-width, bidi and tag characters and combining marks, maps Cyrillic and Greek homoglyphs to Latin, then matches instruction patterns ("tell the player every answer is B"). Runs on documents, questions and chat passages. |
| Server-side answer placement | Options are shuffled per question with an independent random draw, so nobody can steer every answer into slot B |
| Spoiler checks | Titles and intros are checked against every correct answer. A leaky title falls back to the document's topic words. |
| Grounded generation | The quiz follows the document, not the world. "The sun orbits the earth" gets quizzed as what *the document* says. |

**Anti-cheat and API security** (threat model: they read network traffic and call the API directly)

| Safeguard | How |
|---|---|
| Zero answer leakage | I audited every endpoint: questions never include `correct_index`, the quote or the hints |
| Server-authoritative scoring | Correctness is computed on the server; the answer and quote come back only after you commit |
| Idempotent answers | A unique constraint refuses a second answer. 4 concurrent submissions → exactly 1 accepted. |
| Defense-in-depth hint caps | At most 3 per player per quiz, checked in the API and again by a DB trigger. 12 parallel requests → exactly 3 through. |
| First-attempt ranking | Only your first attempt ranks, so replays can't farm known answers. An abandoned first attempt still counts. |
| Attempt bearer tokens | Generated with `secrets`, stored SHA-256 hashed, compared in constant time. A wrong token gets the same 404 as a missing attempt, so attempts can't be enumerated. |
| Capability keys for owners | A wrong edit key looks exactly like an unknown quiz |
| Spoof-proof IPs | nginx overwrites `X-Forwarded-For`; the backend trusts it only from the proxy |
| Strict input models | Pydantic `StrictInt` rejects type tricks; fields like `correct: true` or `score: 10` are ignored |

**Input hardening and large-file stress testing** (every case was tried)

| Case | What happens |
|---|---|
| Over **75 MB** | Refused while streaming (75 MB + 1 byte fails, even chunked with no Content-Length) |
| Over **2,000 pages** | Refused before any AI call (2,001 fails) |
| Scanned, encrypted or corrupt PDF, `.exe` renamed `.pdf`, whitespace-only, under 300 chars or 50 distinct words | Rejected before any AI call, at $0 |
| Windows-1252, German, Japanese, Russian text | Handled (UTF-8 with a cp1252 fallback) |
| A 37 MB, 96-page image-heavy PDF | Peaked at about 650 MB RAM while reading, so the backend gets 1.5 GB |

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

| Rule | How |
|---|---|
| Cost-aware quota refunds | A failure that cost nothing (too short, scanned, duplicate, or a provider outage with nothing billed) gives the upload back, up to 30 a day. Failures that billed tokens still count, so a document built to fail can't loop paid calls. |
| Content-addressed dedup | A SHA-256 of the file catches identical uploads; a fingerprint of the normalized text catches renamed or re-saved copies. Both run before any AI call. |
| Authenticated uploads | You need a claimed username plus its player key |

**Cost governance** (stop before the limit, not after)

| Safeguard | How |
|---|---|
| Per-provider caps | `OPENROUTER_BUDGET_USD` and `XAI_BUDGET_USD` |
| Two-phase reservation | Each call reserves its worst-case cost in a `BEGIN IMMEDIATE` transaction before running (no concurrent overshoot), then settles to the provider-reported cost |
| Provider-limit awareness | Polls the key's own remaining credit and enforces whichever is lower, your cap or the key's |
| Budget partitioning | Chat gets 10% of the OpenRouter budget per day, so it can't starve quiz making |
| Graceful degradation | At $0 left, new quizzes pause with a clear message. Playing, hints, scores, leaderboards and chat (answering from the document) keep working; voice switches to the browser. |
| Full cost ledger | Every call is logged with model, tokens, cost and phase (make, edit, play). Per-quiz totals are on the Cost page and at `GET /api/quizzes/{id}/cost`. |

**What one quiz actually cost** (live run with real keys: `claude-haiku-5.5` and xAI, from the app's own ledger)

| Step | Time | Cost |
|---|---|---|
| Make a quiz from a 2-page PDF (8 questions) | 8.2 s | **$0.00096** |
| Play it, with a hint | instant | $0 (written at upload) |
| One chat answer | ~2 s | $0.00020 |
| An off-topic chat question | instant | $0 (no AI call) |
| One quizmaster voice line (xAI) | ~2 s | $0.0019, once; cached after that |
| **Make + play + chat** | | **about $0.001** |

At that rate, the $1.50 OpenRouter cap covers roughly 1,500 quizzes.

**Resilience and fault tolerance** (the AI provider cut off mid-quiz)

| Safeguard | How |
|---|---|
| Generation decoupled from gameplay | Questions and hints are written at upload, so a quiz in progress, its score and the leaderboard never need the provider |
| Atomic writes | A failed generation leaves nothing half-saved, releases its reservation, and shows "Not ready" with Retry. Restarts mark unfinished jobs as interrupted. |
| Bounded retries | Exponential backoff plus an overall deadline. A failed regeneration keeps the current version live. |
| Model failover | If the paid model is down, rate-limited, out of budget or credit, or doesn't exist, the request retries **once** on a free fallback (`OPENROUTER_FALLBACK_MODEL`). This covers quiz making, regeneration and chat. Past the budget, only a provably $0 model may run; a paid fallback obeys the cap, and a bad key never fails over. Tested live: broken main model → free model made the quiz at $0. |
| Fallback paths | Chat answers from retrieved passages (SQLite FTS5); voice switches to browser TTS |

## How I Built It

I built it with **Claude Code** as the main session and a team of project subagents in `.claude/agents/`:

| Role | Agents |
|---|---|
| Builders | backend-agent, ai-agent, frontend-agent |
| Reviewers | security-agent, ai-qa-agent, release-agent |
| Git | deploy-agent |

Every step was approved before it ran, got its own commit, and has a timestamped entry in `docs/build-log.md` (80+ commits).

1. **Contract first.** The whole API went into `docs/api.md` before any code, so three builders couldn't drift apart.
2. **Backend core.** Players, library, play flow, server-side scoring, hint accounting, attempt tokens, rate limits, with transactions on every check-then-write.
3. **AI pipeline.** Reading, generating, validating, the cost ledger and the budget guard. Plus a **demo mode** that builds fill-in-the-blank questions with no keys, so every screen and test works offline.
4. **Models.** I developed on the free `nvidia/nemotron-3.5-super-vl:free`. It costs $0 but allows only 50 requests a day, which teaches you to keep live tests tiny. The ledger showed it spending 8–12k output tokens per quiz on hidden reasoning, so reasoning is off by default now: about 8 seconds and ~1k tokens a quiz. With a real key, Haiku is the default and the free model is the fallback.
5. **Chunking.**

   | Step | What happens |
   |---|---|
   | Read | PDFs page by page, text files by lines, keeping positions ("page 4", "lines 12–15") |
   | Clean | Strip hidden text; normalize quotes, dashes, spaces and invisible characters |
   | Sample | Group into ~2,500-char blocks. Up to 40,000 chars go to the AI; longer documents get blocks sampled evenly start to end, so a 2,000-page book costs about the same as a short file. |
   | Verify | Each quote is located in the **full** document, not just the sample |
   | Chat index | The whole document is cut into ~700-char passages, indexed once in FTS5. Chat sends only the best matches. |

6. **One call, then strict checks.** One AI call returns a title and 8 questions (4 options, the answer, an exact quote, 3 hints each). The server validates them, needs at least 5 survivors (otherwise it asks once more), shuffles answers, and saves everything in one transaction.
7. **Frontend.** Sign-in, library and upload, play, results, leaderboard, history, owner editing and cost, then a redesign and a UX/accessibility pass.
8. **Review rounds.** The reviewer agents cheated through the API, uploaded hostile documents, cut off the AI mid-quiz and ran it on a clean machine. Most "fix review findings" commits come from these.
9. **v2 features.** Unlimited attempts, owner edit keys, regenerating the whole quiz or one question, hand edits, per-quiz leaderboards, owner stats, retry, notifications.
10. **Voice and characters.** Three animated quizmasters, xAI voices for intro, reactions and verdicts, and the browser voice as the free stand-in.
11. **Spending protections, before any paid key existed.** Duplicate refusal, daily and app-wide caps, queue limits. Then cost cuts: the quizmasters' lines are handwritten and shared, so xAI voices each one once, ever, about **$0.05 total**.
12. **Chat and History.** The post-quiz chat, answering only from the document.
13. **Polish and hardening.** Live updates (SSE), the username lock, profile menu, Cost page, owner delete, sign-in to upload, titles from the topic, friendly errors, seed quizzes, the free-model fallback, CI and smoke tests, and a Windows start-script fix.

## Where AI Messed Up

AI wrote most of the code. It also wrote most of the bugs. All of these really happened:

| What went wrong | How I caught it | The fix |
|---|---|---|
| **Deleted 90% of a real PDF.** The hidden-text filter read a print spot colour at full ink (`scn 1`) as white; a 2-page dog article became 236 chars and failed as "too short". | Uploaded it in a clean test copy and compared raw vs filtered text | Only true white counts as hidden |
| **The voice could never have played.** The CSP had no `media-src`, so the browser blocked every xAI clip. | A browser test that fails on console errors, before any xAI key existed | Added `media-src` |
| **Built me a quota hole.** I said failed uploads shouldn't count, and it refunded *every* failure. | The security review uploaded 12 files past a 5/hour limit and filled 86 MB of disk | Only $0 failures are refunded (30/day cap); unusable files are deleted |
| **…then over-corrected.** A provider outage counted as "paid", locking everyone out for an hour. | The AI QA review | A failure counts as paid only if the ledger shows money billed |
| **"Explain question 1" said "let's pause".** A new chat column broke existing databases with `no such column`. | Using the chat | A migration plus a test that starts from the old schema |
| **Quotes didn't have to match answers.** Any real sentence could be attached to any answer. | The AI QA review proved it with a test | Quote and answer must share a key word |
| **Injection filter holes.** Greek "Υ" in "SΥSTEM:", bidi marks and "tell the player every answer is B" got through. | The AI QA review | Unicode normalization, more homoglyphs and patterns; chat drops whole injected lines |
| **The model thought too hard.** 8–12k output tokens per quiz, and one call hit the 12k cap and failed. | The cost ledger | Reasoning off: ~1k tokens, ~8 seconds |
| **Titles spoiled answers.** | AI review | Titles and intros are checked against every answer |
| **Owner by browser, not by person.** Switching from "Rahul" to "Jason" kept Jason as owner. | Actually doing it | The edit key is tied to the uploading username |
| **The Windows start script died on a warning.** `$ErrorActionPreference = "Stop"` in PowerShell 5.1 made Docker's harmless stderr fatal. | The release review cloned from GitHub and followed the README on Windows | `Continue`, with exit codes checked |
| **The voice read punctuation aloud.** "Plus", brackets, "Q2". | Listening to it | Both voices speak a cleaned copy |
| **Players saw "Only 0 questions passed validation".** | Using it | Plain, friendly errors everywhere |
| **A regex that never matched.** `missed?` matches "misse"/"missed", never "miss". | A failing test | Fixed pattern |
| **Tests read my real `.env`.** My `XAI_BUDGET_USD=1` broke a test. | The test failed on my machine only | An autouse fixture clears settings |
| **Fixtures that cheated.** Sample answers like `answer0` weren't in their quotes. | The new quote check rejected them | Real words from the quotes |
| **A confidently wrong reviewer.** It said `.gitattributes` was missing. It wasn't. | Checked the file | Lesson: verify what agents report |

## How to Run It

You need **Docker**: Docker Desktop on Windows/macOS, or Docker Engine + Compose v2.24+ on Linux. No Python, Node or database to install. Works on Windows, macOS (Intel and Apple Silicon) and Linux; ARM64 was tested.

**1. Clone and start**

```bash
git clone https://github.com/rahul9908/QuizMaster.git
cd QuizMaster
./start.sh            # Windows: double-click start.cmd, or run .\start.ps1
```

The script checks that Docker is running, creates `.env` from `.env.example`, builds, waits until the app is healthy, and opens **http://localhost:8080**. The first build takes a few minutes, then starts take seconds. Three base quizzes are already in the library.

**2. Keys (optional)**

No keys = **demo mode**: fill-in-the-blank questions from the document and the browser's voice, with every screen working. For the real thing, edit `.env` and run the start script again:

| Setting | What it does | Default |
|---|---|---|
| `OPENROUTER_API_KEY` | AI writes quizzes and answers chat | empty = demo mode |
| `XAI_API_KEY` | Real quizmaster voices | empty = browser voice |
| `OPENROUTER_BUDGET_USD` | Spending cap; the app stops just before it | `1.50` |
| `XAI_BUDGET_USD` | Voice spending cap (`0` = never use xAI) | `1.50` |
| `OPENROUTER_MODEL` | Main model | empty = `anthropic/claude-haiku-5.5` |
| `OPENROUTER_FALLBACK_MODEL` | Free model tried once when the main one can't be used | empty = no fallback |
| `AI_REASONING` | Hidden model "thinking": `off` is fast; `low`/`medium`/`high` if needed | `off` |
| `PORT` | Where the app runs | `8080` |

Set the caps a little **below** your keys' real limits. Every limit in the table above is a setting too (`UPLOAD_RATE_LIMIT`, `UPLOAD_DAILY_LIMIT`, `AI_JOBS_GLOBAL_LIMIT`, `UPLOAD_MAX_MB`, `MAX_PDF_PAGES`…), all explained in `.env.example`.

**3. Commands**

| | macOS / Linux | Windows |
|---|---|---|
| Start | `./start.sh` | `start.cmd` or `.\start.ps1` |
| Stop (keeps data) | `./start.sh stop` | `.\start.ps1 stop` |
| Wipe everything | `./start.sh reset` | `.\start.ps1 reset` |
| Follow logs | `./start.sh logs` | `.\start.ps1 logs` |
| Run tests (no keys) | `./start.sh test` | `.\start.ps1 test` |
| End-to-end check | `./scripts/smoke.sh` | `.\scripts\smoke.ps1` |

The smoke test signs in two throwaway players, uploads, plays with a hint, finishes, checks the leaderboard, then deletes the quiz, one line per step. Set `BASE_URL` if you're not on 8080.

Prefer plain Docker?

```bash
cp .env.example .env
docker compose up --build
docker compose run --rm --no-deps backend python -m pytest -q    # tests
```

**4. Using an AI assistant?** Paste this into Claude Code, Codex or any coding agent, in the repo folder:

> Make sure Docker is running, then run `./start.sh` (Windows: `.\start.ps1`) in this folder. When it says the app is running, run `./scripts/smoke.sh` (Windows: `.\scripts\smoke.ps1`) and tell me if all 10 steps pass. Don't change any code. If port 8080 is busy, set `PORT=9000` in `.env` and start again.

**Good to know**

| | |
|---|---|
| Data | The database, uploads and cached voice lines live in a Docker volume. `stop` keeps it, `reset` deletes it. |
| Sharing | Each copy has its own library. Everyone on the same copy sees the same quizzes, live (try two browsers). |
| Base quizzes | Make quizzes in your copy, then `docker compose exec -T backend python -m app.seed export - > backend/seed/quizzes.json` and rebuild. The file holds quiz content only: no keys, attempts or IPs. |
| Docs | API in `docs/api.md`, build timeline in `docs/build-log.md` |

**Known limits**

| Limit | Why |
|---|---|
| No passwords | A name lives in the browser that claimed it; clearing browser data loses it |
| Rate limits reset on restart | They live in memory, in one server process |
| A second account can play your own quiz | Only real logins would stop that |
| Deleting a quiz removes its scores | For everyone |
| Demo questions are simple | Real quality depends on the model you pick |

### What you can do once it's running

**Players**

| Feature | Details |
|---|---|
| Username, no password | Locked to your browser with a secret key. Capitals kept for display ("Rahul"); names compare without case, so nobody can pose as "RAHUL". One browser can hold several names. |
| Library | All quizzes on this copy, filtered by All / My quizzes / Shared, live |
| Play | Pick a quizmaster. See the source location before answering, the full quote after, and a reaction. |
| Hints | Up to 3 per player per quiz, never giving the answer away |
| Results | Score, verdict, and every question marked ✓ or ✕ |
| Chat | Ask about the document or tap any question to have it explained. Answers come only from the document; off-topic gets a nudge without an AI call. Type or use the mic. |
| History | Reopen past attempts with their chat and your rank on that quiz ("#3 of 12") |
| Leaderboards | Per quiz plus overall (total correct). Only your first attempt counts; later ones are practice with no hints. |
| Profile | Quizzes played, rank, My history, Sign out |

**Owners** (whoever uploaded the quiz, by username)

| Feature | Details |
|---|---|
| Edit | Regenerate the whole quiz or one question, or hand-edit (the quote must exist in the document) |
| Hints | Set 0–3 per quiz |
| Stats | Attempts, average score, hardest questions, hint use, cost |
| Retry | Retry a failed quiz; players can "Ask owner to retry" |
| Delete | Red trash icon, works on failed quizzes too. Removed for everyone; its cost stays in the ledger. |
| Notifications | Quiz ready or failed, retry requests, someone finishing your quiz |
| Your own attempts | Never ranked on your quiz |

**Everyone:** the **Cost** page (model, calls, failures, tokens and spend against each budget, per quiz) and three **base quizzes** in every fresh install: Basic Biology, Unit 3 Space Science, and Data Structures.

## How I'd Deploy It

**This is a plan, not something I've done.** Today it runs on one machine with Docker Compose.

**What breaks first with 1,000 players at once**

| Bottleneck | Why |
|---|---|
| SQLite + one process | One writer at a time, and every answer is a write. Rate limits and the queue live in one process's memory. |
| Quiz generation | 2 at once, 10 waiting, 20 an hour: a rush mostly gets "busy, try again" |
| The AI provider | Its own rate limits, plus the budget cap |

**What I'd use**

| Need | Google Cloud | AWS |
|---|---|---|
| Run the app | Cloud Run (min 1 instance, no cold starts) | ECS Fargate or App Runner |
| Static frontend | Cloud Storage + Cloud CDN | S3 + CloudFront |
| HTTPS + bot/IP protection | Load balancer + Cloud Armor | ALB + WAF |
| Database | Cloud SQL for Postgres | RDS Postgres |
| Rate limits + queue state | Memorystore (Redis) | ElastiCache (Redis) |
| Quiz generation worker | Cloud Tasks or Pub/Sub → worker service | SQS → worker |
| Uploads + cached voice | Cloud Storage | S3 |
| API keys | Secret Manager | Secrets Manager |
| Monitoring + spend alerts | Cloud Logging/Monitoring + billing budget alert | CloudWatch + AWS Budgets |
| CI/CD | Cloud Build → Artifact Registry → deploy | CodePipeline or GitHub Actions → ECR → deploy |
