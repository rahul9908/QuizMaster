# Build Log - The Quizmaster

Milestones for setup, decisions, and submission. Times in UTC.

## 2026-11-20 05:22 UTC - Agent setup and local repo

- Agent workflow set up: 7 agents in `.claude/agents` (ai, ai-qa, backend, deploy, frontend, release, security).
- `CLAUDE.md` written.
- Git repo initialized locally on `main` with `.gitignore` and `.gitattributes`.
- Decision: no GitHub remote until the user says so.
- Decision: API keys deferred; stub mode planned so the app runs without keys.

## 2026-11-20 05:26 UTC - backend-agent: API contract (`docs/api.md`)

- Task: write the v1 API contract only (no code). User-approved defaults: free hints (3/player/quiz, next level per use), leaderboard = total correct + quizzes played, first (only) attempt counts, location before answering / quote after, no voice.
- Decisions:
  - Same origin: frontend on :8080 proxies `/api/*` to backend; backend mounts under `/api` so no path rewriting and no CORS.
  - Attempt identity without passwords: starting an attempt returns a one-time random `attempt_token` (stored hashed); answer/hint/finish/resume require `X-Attempt-Token`. Knowing a username isn't enough to play someone's attempt. Wrong token returns the same 404 as a missing attempt (no oracle).
  - One attempt per player per quiz (UNIQUE), so replays can't inflate score; second start is 409 `ATTEMPT_EXISTS`. Practice replays left out.
  - Username allowed set is ASCII `[a-z0-9_-]{3,20}` after NFKC + trim + casefold: blocks homoglyph look-alikes on the leaderboard.
  - Upload checks split: size/extension/magic bytes fail synchronously (4xx); content problems (scanned, encrypted, corrupt, page cap, too few questions, AI/budget failure, restart) surface as `failed` quiz + `failure_code`.
  - Play makes no AI calls (hints and persona lines generated with the quiz), so a provider outage mid-quiz can't break play; `play` cost is normally 0.
  - Cost endpoints are public read-only (no secrets in them).
  - One error shape `{error:{code,message,details}}` for everything, incl. FastAPI 422s and 500s.
- AI mistakes caught: first draft listed `FILE_REJECTED/bad_extension` under both 400 and 415; caught on self-review, kept 415 only.

## 2026-11-20 - deploy-agent: commit approved API contract

- User approved the v1 API contract (`docs/api.md`) and the decisions recorded in `CLAUDE.md`: attempt-token protection, one attempt per player per quiz plus 2 per IP per quiz, free hints capped at 3, player-selectable quizmaster (3 personas), stub mode without keys.
- Committed locally on `main` (no GitHub remote yet).
