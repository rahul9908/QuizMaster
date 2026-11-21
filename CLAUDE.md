# The Quizmaster

> **Here to run or review the app?** Follow [README.md](README.md): `./start.sh` (Windows: `.\start.ps1`), then `./scripts/smoke.sh` to check it. Everything below is the project's build history and workflow rules, written for the original build sessions. You don't need it to run, test or review the app.

HoloTutor engineering take-home. The full brief is at `C:\Users\rahul\Downloads\The-Quizmaster.html`. Read it when a requirement is unclear.

## What we're building
Upload a PDF or text file (1 to a few hundred pages) → the AI quizmaster (a character we design) writes 5–10 multiple-choice questions, each showing where in the document it came from → players pick a username, play with up to 3 hints per quiz, and scores follow them to an overall leaderboard. Simple React UI.

## Stack
Python 3.12 + FastAPI + SQLite (backend), React + Vite (frontend), docker compose. OpenRouter for text, xAI for optional speech. No other outside services.

## How evaluators will test it (every change must survive these)
1. A clean machine with only Docker, following the README.
2. Cheating: they read network traffic and call the API directly.
3. Documents written to mislead the quizmaster.
4. AI provider cut off mid-quiz.
5. "What did one quiz cost to make and to play?" The app must know, and stop before the key limit, not after.

## Workflow
- The user approves every step before it runs. One scoped task per agent call; agents report back and stop.
- Builders: backend-agent, ai-agent, frontend-agent. Reviewers: security-agent, ai-qa-agent, release-agent. Git: deploy-agent.
- Reviewers run at two checkpoints: after the core backend works, and before submission.
- After each approved step, deploy-agent makes one local commit. Never rewrite history; the evaluators read it.
- **No GitHub yet.** No remote, no push, no repo creation until the user says so.
- Every builder appends to `docs/build-log.md`: UTC timestamp, task, decisions + why, AI mistakes caught.

## API keys
Not configured yet; the user adds them to `.env` later. Everything must work in stub mode without keys. Never create, request, or log real keys.

## Time budget
3 hours of build time. Choose what matters, and record what was cut and why in the build log.

## Decisions (user-approved)
- Hints are free (no penalty), max 3 per player per quiz. Leaderboard = total correct answers.
- No teacher/student accounts or logins; stay within the brief (shared library, usernames, overall leaderboard). Accounts and assignments go in the README under "What I'd add next".
- v2 (user-approved direction, contract pending review):
  - Unlimited attempts per player per quiz. The per-IP attempt limit is removed. Each attempt shows as `name`, `name (2)`, `name (3)`…
  - The uploader gets a secret edit key on upload. With it they can regenerate the whole quiz, regenerate one question, or hand-edit a question (the source quote must exist in the document). Only manual; never automatic. Budget guard plus a rate limit apply.
  - Edits never delete scores. A different document makes a new quiz with a fresh per-quiz leaderboard; the same document is refused as a duplicate (see spend protections).
  - The uploader gets a stats panel: attempts, average score, hardest questions, hint use, cost.
- Superseded: "only the first attempt counts" and "max 2 attempts per IP per quiz".
- The uploader is detected by edit key only (the browser holding it). Their attempts are shown but never ranked. Changed from the IP rule after security review 2: on one machine everyone shares an IP.
- Source location is shown before answering; the full quote is shown after.
- Voice (xAI) is built: each quizmaster is an animated illustrated character (original SVG) with moods (idle, thinking, happy, excited, sad, proud, disappointed) and an xAI voice for its intro, reactions and verdict only (not questions). Lines are cached and budget-guarded (XAI_BUDGET_USD). While xAI is off (no key, budget 0) or when it fails, the browser's built-in speech is a free stand-in; adding the key switches to xAI with no code change.
- The player picks the quizmaster when starting an attempt: The Archivist, Captain Quizbeard, or Professor Deadpan (default). The persona changes the intro, reactions and verdict only. Questions, options and hints are the same for everyone.
- API contract: `docs/api.md` (approved v1).
- Spend protections (user-approved, before the xAI key): no duplicate documents (identical file refused at upload with a link to the quiz, and Regenerate for its owner; a renamed or re-saved copy with the same text fails as `duplicate` before any AI call); whole-quiz regeneration and retries share the per-IP upload limits; daily per-IP caps; a global hourly cap on AI jobs; max 2 jobs per IP in the queue; an optional daily share of the budget (AI_DAILY_BUDGET_SHARE, off by default: the user wants only the budget they set to apply); voice only with the attempt's token and the server picks the tone; too little text refused before any AI call.
- Chat with the quizmaster after finishing (results screen, and History for attempts played in this browser): answers only from the document (passages indexed once per quiz in SQLite FTS5), off-topic gets an in-character nudge with no AI call, 10 counted questions per attempt plus per-IP and global limits, its own daily budget slice (CHAT_BUDGET_SHARE). Mic uses the browser's speech recognition and replies use the browser voice; with the xAI key, replies are spoken by xAI via reply_id (xAI speech-to-text for the mic is a later option).
- History opens a past finished attempt with the chat and only that quiz's ranking ("Your rank: #N of M"); no overall leaderboard there. Attempts from another browser get a Ranking button (the chat needs the attempt token).
- Voice conversation ("Talk") was built (1d82d5b) and then removed by the user for now; the text chat and mic stay.
- Cost (user is very cost-sensitive): PERSONA_LINES=fixed by default (shared handwritten quizmaster lines: fewer output tokens, xAI voices each line once then caches); XAI_CHAT_VOICE=0 by default (chat replies use the free browser voice). Per new quiz xAI only voices the intro (~$0.002).
- Ranking (user-approved, Option A): only a player's FIRST attempt at a quiz is ranked (first started, so peeking and abandoning doesn't help). Later attempts are practice: shown in History, not on boards, no hints. Hints: at most 3 per player per quiz (owner can set 0-3). Supersedes "best attempt per quiz".
- Username lock (user-approved instead of passwords): the browser that claims a name gets a secret player key (hashed in the DB); signing in, starting attempts, uploading as the name and retry requests need it (409 USERNAME_TAKEN otherwise). Pre-existing names are claimed by the next browser.
