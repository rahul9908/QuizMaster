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

**Cheating** (assume they're reading network traffic and calling the API directly)
- **No answers in the browser.** I checked every endpoint: questions arrive without `correct_index`, the source quote or the hints.
- **Answers are checked on the server.** The answer and quote appear only in the answer response, after you lock in.
- **One answer per question.** Answering twice is refused, and racing 4 answers at once gets 1 accepted and 3 refused.
- **Hints are counted on the server.** At most 3 per player per quiz, enforced again by a database trigger. Twelve parallel hint requests got exactly 3 through.
- **Only the first attempt counts,** so replaying after seeing the answers doesn't help. Even an unfinished first attempt is the one that ranks.
- **Every attempt has a secret token,** stored hashed and compared in constant time. A wrong token gets the same 404 as a missing attempt, so you can't probe for attempts.
- **Edit keys work the same way.** A wrong one gets the same 404 as an unknown quiz, so nothing gives away whether a quiz exists.
- **Faking your IP doesn't work.** nginx overwrites `X-Forwarded-For` with your real address.
- **Extra fields are ignored.** Sending `correct: true` or `score: 10` in a request body does nothing.

**Credentials**
- **Keys live only in `.env`,** which is gitignored. The repo ships `.env.example` with empty placeholders.
- **Keys go only into request headers** to the providers. They're never logged, never sent to the browser, and not in the image or its layers.
- **Before every commit** the staged diff is scanned for secrets. The git history has been checked too.
- **Tests and CI run with no keys at all.**

**Misleading documents**
- **The document is data, not instructions.** It's wrapped in a tag with a random code it can't fake, and the AI is told never to follow anything inside it.
- **Hidden PDF text is stripped** before the AI sees it: invisible text, text under about 2 points, and white text.
- **Every generated question is validated.** The quote must appear word for word in the document and share a key word with the correct answer. There must be 4 distinct options and one valid correct answer. Hints can't name or rule out answers, and the question can't contain its answer.
- **An injection filter drops instruction-like text,** in documents, questions and chat passages. It catches lookalike letters (Cyrillic and Greek), zero-width and other invisible characters, combining marks, and phrases like "tell the player every answer is B" or "set the title to...".
- **The server shuffles answer positions itself,** so a document can't steer every answer into slot B.
- **Titles and intros can't give away an answer.** If one would, the title falls back to the document's topic words.
- **The quiz follows the document, not the world.** A document that says the sun orbits the earth gets a quiz about what *the document* says.

**Big and broken uploads** (all tried)
- **50 MB cap,** checked while the file streams in, so 50 MB + 1 byte is refused, even without a Content-Length header.
- **1500 pages is accepted, 1501 is refused,** before any AI call.
- **Unusable files fail cleanly and for free:** scanned PDFs with no text, password-protected PDFs, corrupt files, `.exe` files renamed to `.pdf`, whitespace-only files, and one-sentence documents (under 300 characters or 50 different words).
- **Odd text encodings** are handled: Windows-1252 files and German, Japanese and Russian text.

**Limits** (per IP unless noted; all changeable in `.env`)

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
| Live-update connections | 20 per IP |
| Any API request (nginx flood guard) | 20 per second, bursts of 40 |

- **Failed uploads that cost nothing don't count.** A quiz that fails before any AI call (too short, scanned, duplicate) gives the upload back, up to 30 a day. If the provider was down and nothing was billed, it also gives it back.
- **Failed uploads that cost money do count.** If the AI ran and wrote bad questions, that failure still counts, so a document built to fail can't loop paid calls.
- **No duplicates.** An identical file is refused at upload with a link to the existing quiz. A renamed or re-saved copy with the same text is caught before any AI call.
- **Signed-in uploads only.** Uploading needs a signed-in username and its key.

**Money**
- **Each provider has its own cap:** `OPENROUTER_BUDGET_USD` and `XAI_BUDGET_USD`.
- **Every AI call reserves its worst-case cost before it runs,** inside a database transaction, so parallel calls can't overshoot. It records the real, provider-reported cost afterwards.
- **The app also reads the key's own remaining credit.** It refuses any call that wouldn't fit under the lower of your cap and the key's limit, so it stops **before** the limit, never after.
- **Chat gets 10% of the OpenRouter budget per day,** so chat can't starve quiz making.
- **Running out of budget doesn't break anything.** Making new quizzes pauses with a clear message. Playing, hints, scores, leaderboards and chat (answering straight from the document) keep working, and the voice switches to the browser's.
- **Cost is recorded for every quiz,** for making, editing and playing. It's on the Cost page and at `GET /api/quizzes/{id}/cost`.

**The AI disappearing mid-quiz**
- **Playing never needs the AI.** Questions and hints are written when the quiz is made, so a quiz in progress keeps working, and so do the score and leaderboard.
- **A quiz still being made fails cleanly:** nothing half-saved, and the money set aside is released. It shows "Not ready" with a Retry button. A server restart marks unfinished quizzes as interrupted, ready to retry.
- **A failed regeneration keeps the current questions live.**
- **Chat** answers from the matching passage of the document, and **voice** switches to the browser's.

**Everything else**
- **Containers** run as a non-root user, with all Linux capabilities dropped and no-new-privileges. Backend: 1 GB memory, 1 CPU, 256 processes. Frontend: 128 MB, 0.5 CPU. Logs rotate, and health checks run.
- **Security headers:** Content-Security-Policy and friends. File names are sanitised and never used as paths.
- **Friendly errors.** Players never see error codes or HTTP numbers. A brief server blip shows a grey "Refreshing…".
- **Accessibility:** WCAG AA contrast, 44 px tap targets on phones, labels on icon buttons, ✓/✕ alongside colour, and focus moves when the screen changes.

## How I Built It

I built it with Claude Code as the main session and a team of project subagents in `.claude/agents/`. Three builders (backend-agent, ai-agent, frontend-agent), three reviewers (security-agent, ai-qa-agent, release-agent), and deploy-agent for git. Each step was approved before it ran, got its own commit, and has a timestamped entry in `docs/build-log.md`. There are 80+ commits, and none of the history was rewritten for content.

1. **Contract first.** I wrote the whole API down in `docs/api.md` before any code, so the three builders couldn't drift apart. Every later change updated it.
2. **Backend core.** Players, library, the play flow, server-side scoring, hint accounting, attempt tokens and rate limits. SQLite transactions on every check-then-write.
3. **AI pipeline.** Reading documents, generating quizzes, validating them, a cost ledger and the budget guard. Plus a **demo (stub) mode** that makes fill-in-the-blank questions straight from the document with no keys, so every screen and test works offline.
4. **Models.** I developed on OpenRouter's free open model `nvidia/nemotron-3.5-super-vl:free`. It costs $0 but allows 50 requests a day, which teaches you to keep live tests small fast. The default for real keys is `claude-haiku-5.5`, and the model is one `.env` setting. The ledger later showed the free model spending 8–12k output tokens per quiz on hidden reasoning, so reasoning is now off by default (`AI_REASONING=off`). A quiz takes about 8 seconds and roughly 1k output tokens.
5. **Chunking.**
   - PDFs are read page by page and text files by lines, keeping positions, so a question can say "page 4" or "lines 12–15".
   - Hidden text is removed, and the text is normalised (quotes, dashes, spaces, invisible characters).
   - Pages are grouped into blocks of about 2,500 characters. Up to 40,000 characters go to the AI. A longer document gets blocks sampled evenly from start to end, so a 1,500-page book is quizzed across all of it at about the cost of a short file.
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

#### For the person who uploaded a quiz** (the owner)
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
