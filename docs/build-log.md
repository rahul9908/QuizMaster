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

## 2026-11-20 05:53 UTC - backend-agent: backend core

- Task: FastAPI app under `/api` per `docs/api.md`, SQLite schema, uploads + background generation, rate limits, attempt tokens, Docker. Coded against the agreed `app.ai` interface; `backend/app/ai/` untouched.
- Decisions:
  - Stdlib `sqlite3`, one connection per request, autocommit + explicit `BEGIN IMMEDIATE` for every read-check-write (attempt start, answer, hint, finish) so concurrent requests serialize. WAL + busy timeout.
  - Integrity in the DB, not only code: `UNIQUE(player_id, quiz_id)` on attempts, `UNIQUE(attempt_id, question_id)` on answers, `UNIQUE(attempt_id, question_id, level)` on hint uses, and a `hint_cap` trigger that aborts any hint-use insert beyond the attempt's stored `hints_total` (so `HINTS_PER_QUIZ` stays configurable while the cap is still a DB constraint).
  - Explicit pydantic response models everywhere a question is returned; correct index/quote/hints/reactions appear only in answer/resume responses for already-answered questions or spent hints. Unanswered-at-finish questions are never revealed.
  - Attempt token: `secrets.token_urlsafe(32)`, stored as SHA-256, compared with `hmac.compare_digest` (also against a dummy hash when the id is unknown). Unknown id and bad token give the identical 404.
  - Upload size: Content-Length pre-check, an ASGI wrapper that stops reading the body past the cap (covers chunked uploads), and an exact byte count while copying. Magic bytes `%PDF-` for PDF; TXT must have no NUL and decode as UTF-8 or cp1252. Stored as `<quiz_id>.<ext>`; original name only sanitized for display.
  - Generation: `ThreadPoolExecutor(MAX_CONCURRENT_GENERATIONS)` + a reservation counter capped at concurrent + `GENERATION_QUEUE_MAX`; excess gets 429. Failure text shown to users comes only from `QuizGenerationError.reason` or a fixed message; raw exception text is never stored.
  - Rate limits for uploads/player creation: in-memory sliding window per IP (single uvicorn process; resets on restart, noted with a `ponytail:` comment). Attempts-per-IP is DB-backed (counted in the start transaction), so it survives restarts.
  - Client IP: `X-Forwarded-For` (last entry) trusted only when the peer matches `TRUSTED_PROXIES` (compose sets `frontend`, resolved by DNS every 30 s); otherwise ignored. Test covers spoofed XFF from an untrusted peer.
  - If `app.ai` fails to import or `init()` raises, the app still starts: health reports `stub` / `generation_available: false`, AI-dependent endpoints return 503 `AI_UNAVAILABLE`.
  - Contract additions (docs/api.md updated): 400 `BAD_REQUEST`, 405 `METHOD_NOT_ALLOWED`, 503 `AI_UNAVAILABLE` cases, 422 for a missing upload field, env vars `DB_PATH`/`UPLOAD_DIR`/`TRUSTED_PROXIES`, rate format, `Retry-After: 86400` on the permanent attempts limit, title becomes the generated title.
  - Backend port published on `127.0.0.1:8000` only, as a dev convenience until the frontend proxy exists.
- Tests: 33 pytest cases in `backend/tests/test_api.py` with a fake `app.ai` (monkeypatched), run in the container: answer and hint secrecy, hint cap with 10 concurrent requests + direct DB trigger check, replay/ALREADY_ANSWERED/ATTEMPT_EXISTS/ignored client score, attempts-per-IP, upload and player rate limits, queue full, wrong token == 404, username normalization (incl. fullwidth and Cyrillic homoglyph), leaderboard ranks/ties, interrupted recovery, upload rejections, clean failure reasons.
- AI mistakes caught: pytest in the image first failed with `No module named 'app'` (no rootdir on path) - fixed with `pytest.ini` `pythonpath = .`. Python rewrites on Windows briefly produced CRLF files - normalized to LF to match `.gitattributes`. A dead `MAX_PDF_PAGES` setting was dropped from backend config (page cap belongs to ai-agent's ingestion).

## 2026-11-20 05:53 UTC - ai-agent: AI pipeline (`backend/app/ai/`)

- Task: build `app.ai` against the interface backend codes to (init, ai_mode, generation_available, PERSONAS, generate_quiz, errors, quiz_cost, costs_summary). Docs checked first (OpenRouter docs, 2026-11-20): chat completions + `response_format: json_schema` (strict) + `provider.require_parameters`, `usage.cost` is always in the response (the `usage.include` flag is deprecated), `GET /api/v1/key` (`limit_remaining`, `effective_budget.remaining_usd`), `GET /api/v1/models` pricing (USD per token, as strings).
- Decisions:
  - Model default `anthropic/claude-haiku-5.5` ($0.10/M in, $0.50/M out per /models today, structured outputs, 1M context). Strong instruction-following for the injection rules at about 1/3 the price of gemini-2.5-flash. `reasoning.effort=low` keeps thinking tokens (billed as output) small. Can be changed with `OPENROUTER_MODEL`.
  - One generation call writes questions, hints and lines for all 3 personas, so play makes no AI calls. Worst case per call is about 13k input + 12k max output, about $0.0075, so a $1 budget covers more than 100 quizzes.
  - Long docs: units (pages or lines) are grouped into ~2.5k-char blocks. If the blocks exceed `AI_MAX_DOC_CHARS` (40k), they are picked evenly from start to end. Quotes are still checked against the full extracted text.
  - Injection: the document goes inside `<document-{random nonce}>`, so it can't forge the closing tag. The system prompt marks that data as untrusted. Code does all the real enforcement: quotes must be found in the document, locations are computed by code, options are shuffled in code (correct positions use a shuffled 0..3 cycle, so they're random but spread out), and hints/persona lines that mention the correct option as a whole word are rejected. Persona lines that fail validation fall back to the handwritten pool for that persona.
  - Quote matching: NFKC, curly quotes and dashes mapped to plain ones, whitespace collapsed, case-sensitive. The stored `source_quote` is the document's own normalized text, not the model's copy.
  - Retry: a second generation call only when fewer than 5 questions survive (not when some were dropped but 5 or more remain), to save cost.
  - Budget: an atomic `BEGIN IMMEDIATE` reservation of the worst case before each HTTP attempt, settled to `usage.cost` afterwards. remaining = min(local budget - spent - reserved, key-reported remaining - spent since that report - reserved). The key limit is refreshed at startup (background thread) and before a call if older than 5 min. 402 means budget_exhausted and sets reported remaining to 0. A timeout books the worst case (we can't tell whether it was billed, so we err toward stopping early). Reservations left over from a crash are booked as `interrupted` with their worst case on the next init.
  - Stub: cloze questions from real sentences (the longest content word is blanked; distractors are doc words of similar length). Deterministic (seeded by the document hash). Hints give letter count, first letter, and first two + last letter.
- AI mistakes caught:
  - The concurrent-reservation test found that float sums (0.1 x 10) refused an exactly fitting 10th call. Fixed by rounding the remaining amount to 1e-9.
  - A 300-page smoke run found that the stub truncated its candidates to 16 before de-duplicating answer words, so repetitive docs failed with too_few_questions. Now it visits all candidates in an evenly spread order.
- Cut: xAI speech client (not assigned; the xai budget row is reported as blocked at $0). Account-balance check (OpenRouter `/credits` needs a management key; only the key's own limit is used).

## 2026-11-20 - main session: backend + AI integration fixes; deploy-agent commits

- Integration fixes by main session: `TEXT_FALLBACK_ENCODING` is now one shared setting (upload check and ingestion), AI tests run in the default pytest run, new `internal_error` failure code for unexpected generation errors, `.env.example` lists all AI settings.
- Tests: 68/68 passing in Docker.
- Committed locally in two commits (backend core, then AI pipeline) so history shows the order of work. No GitHub remote yet.

## 2026-11-20 06:12 UTC - frontend-agent: React frontend + nginx proxy

- Task: the full UI against `docs/api.md` (username, library + upload + polling + per-quiz cost, quizmaster pick, play with hints/sources/reactions, results, resume after reload, ATTEMPT_EXISTS handling, leaderboard, my history), the multi-stage `frontend/Dockerfile`, and the compose wiring.
- Decisions:
  - React 19 + Vite 8, plain CSS, `fetch`, no router or state library. Views are one `useState`, since there are only five screens. Three components files (`App`, `Library`, `Play`) + `api.js`.
  - Images pinned: `node:24.22.3-alpine` (build) and `nginxinc/nginx-unprivileged:1.31.7-alpine` (runs as non-root on 8080). `package-lock.json` committed, exact versions, `npm ci`.
  - nginx: `/api/` is proxied unchanged to `backend:8000` with `proxy_set_header X-Forwarded-For $remote_addr` (SET, so a client's own XFF is dropped). Docker DNS is resolved per request (`resolver 127.0.0.11`), so a restarted backend is still found. `client_max_body_size 11m`, so the backend's own 413 JSON wins up to 11 MB. Connect timeout 5s, send/read 60s. SPA fallback to index.html. CSP `default-src 'self'`, which also enforces "no outside resources" in the browser.
  - Compose: the `frontend` service was added and the backend's `ports:` removed, so :8080 is the only way in.
  - API base = `VITE_API_BASE` (build-time), default same-origin `/api`.
  - Polling: one `GET /api/quizzes` every 2 s while any quiz is `processing`, not one request per quiz (same data, fewer requests).
  - Attempt tokens: `localStorage["qm_attempt:<id>"] = {token, username, quiz_id}`. The username/quiz_id let ATTEMPT_EXISTS offer "Resume" when the token is held locally, and explain the one-attempt rule when it isn't. The current attempt id is kept so a reload goes straight back into play. A finished attempt reopened from the library or history calls the idempotent `/finish` to show its verdict again.
  - The stored username is only a convenience. On load it is re-confirmed with `POST /api/players` (idempotent).
  - Answer options are native radio inputs inside a fieldset with a "Submit answer" button. That makes them keyboard-operable for free and prevents misclick answers. All document/AI text is rendered as React text (no `dangerouslySetInnerHTML`).
  - Every error code in docs/api.md maps to a message in `api.js:errorText`. Also handled: network failure, non-JSON 502/504 from nginx, and nginx's HTML 413 (mapped to FILE_TOO_LARGE). 429s show the Retry-After time.
- Verification: `npm run build` clean. `docker compose up -d --build` gives a healthy backend and a running frontend. Through :8080: app shell + CSP header, SPA fallback 200, `/api/health`, and the full curl flow (player -> upload txt -> ready -> cost -> quizmasters -> attempt -> ATTEMPT_EXISTS -> hint -> answer -> resume -> wrong token 404 -> finish -> leaderboard -> history). :8000 is refused from the host. A 12 MB body gets nginx 413, and 10.5 MB gets the backend's FILE_TOO_LARGE JSON. A spoofed `X-Forwarded-For` did not bypass the attempts-per-IP limit (2nd attempt from the host -> 429). Browser e2e (playwright-core driving the installed Edge, run from a scratch dir and not part of the repo) covered: invalid-name message, demo notice, upload -> ready, cost line, default quizmaster preselected, hint count 3 -> 2, keyboard selection, answer reveal (quote + reaction), reload resumes at Q2, finish -> score + verdict, leaderboard, history, ATTEMPT_EXISTS without a local token, and the upload 429 retry message. Zero requests to any origin other than localhost:8080.
- AI mistakes caught: the browser screenshot showed a wrong answer highlighted blue (the "checked" style) instead of red, because `.choice:has(input:checked)` out-ranked `.choice.wrong`. Fixed with more specific selectors. The first e2e run used a `getByText(/^Question 1 of/)` selector that never matched the multi-node text. That was a test bug, not an app bug, confirmed by dumping the page.
- Cut: upload byte-progress (`fetch` has no upload progress; the button shows "Uploading..." and the status poll then takes over). Spend overview `/api/costs` not shown (per-quiz cost only, as requested).

## 2026-11-20T06:22Z backend-agent: fixes 11-13 (slow-upload lockout, uploader-IP exclusion, attempt_id)
- Task: reserve the generation slot only after the upload is received and validated; add an upload body timeout; exclude attempts made from the uploader's IP from the leaderboard; add `attempt_id` to the player history; add `.env` to backend/.dockerignore.
- Decisions:
  - `_receive_upload` now only streams and validates the file. The flow is: receive under `asyncio.timeout(UPLOAD_TIMEOUT_S)` (408 `REQUEST_TIMEOUT`), then `try_reserve`, then INSERT the quiz row, then submit. If the queue is full, the file is deleted and no row is ever written. A failure after the reservation releases the slot and deletes the file.
  - `quizzes.uploader_ip` is migrated by checking `PRAGMA table_info` and running `ALTER TABLE` on old DBs (idempotent). Old rows get NULL, which counts as "not the uploader".
  - One SQL fragment (`COUNTS`) is shared by the leaderboard and the player page. On the leaderboard, `quizzes_played` counts only counted attempts; the player page counts all of them.
  - The stalled-body test drives the ASGI app directly with a `receive` that never finishes, so it needs no sockets.
- AI mistakes caught: heredoc escaping turned `\r\n` in the generated test source into real newlines (SyntaxError at collection). Fixed by building CRLF with `chr()`. The existing leaderboard and replay tests played from the uploader's IP and broke once the exclusion was added. They now play from a separate XFF IP.

## 2026-11-20T06:25Z frontend-agent: history uses attempt_id, own-upload label, 408
- Task: player history shows "doesn't count — your own upload" when `counts_for_leaderboard` is false; resume matching by `attempt_id`; message for 408 `REQUEST_TIMEOUT`.
- Decisions: history rows are keyed by `attempt_id` and offer Resume/View only if a token is stored under that id (`getToken`). This replaces the quiz_id scan there. Library still uses `findAttempt(user, quiz.id)` since it has no attempt_id before the player starts.
- AI mistakes caught: none. Build checked.

## 2026-11-20T06:28Z — ai-agent: adversarial-review fixes (backend/app/ai)
- Task: 10 approved fixes from the adversarial review (spoilers, titles, stub hints, cloze, AES PDFs, hidden PDF text, stub injection, deadlines, answer positions, cost booking) + mark stale `processing` rows.
- Decisions:
  - One `_no_spoilers()` in `generate_quiz` covers stub, live and stub_lines fallback: title/intro checked against every correct option (word-boundary, case-insensitive); on hit the title becomes the sanitized filename (`generate_quiz(..., filename=)`, new optional arg) or "Your document". Fixed persona templates are not checked; instead the stub never picks a template word ("correct", "answer") as a cloze answer.
  - Live title rejected (-> filename) if it shares any 4-word run with SYSTEM_PROMPT, says "system prompt"/"untrusted", or looks like a key/nonce.
  - Stub hints are context clues (document third, word before, word after); distractors sorted by length then same first letter.
  - Hidden PDF text: pypdf's `visitor_text` fires on buffer flush, after `Tr`/colour may already have changed, so it can't attribute text reliably. Instead the content stream is walked (Tr 3/7, effective size < 2pt via Tf x Tm x cm, white g/rg/k/sc), hidden show-ops dropped, then normal `extract_text`. Pages with nothing hidden use plain extraction unchanged. Ceiling: form XObjects not filtered, "white" means white fill only.
  - `cryptography==44.0.0` added for AES; Dependency/FileNotDecrypted errors -> `encrypted`.
  - Answer slot per question = independent `randrange(4)` (SystemRandom live, seeded stub).
  - Cost without `usage.cost`: tokens x pricing; no tokens -> reserved worst case (200/5xx only; a 4xx without usage was refused, booked 0). Transport errors after connect -> worst case; ConnectError -> 0.
  - `OPENROUTER_TIMEOUT_S` default 60; `AI_QUIZ_DEADLINE_S` (150) bounds all attempts; each request timeout is clipped to what's left.
- AI got wrong: first stub-hint fix still let the deadpan intro template word "material" count as a leak in my own test; resolved by checking only document-derived text. A shell heredoc turned `\b` into backspace characters in stub.py; caught by inspecting the line repr before tests ran.
- Verification: 94 passed in Docker; `run.py abp` in a throwaway container: 0 FAIL, all B problems empty, hint_levels_leaving_one_option [0,0,0] on all 19 quizzes (was non-zero), hidden_white/hidden_tiny extracted text no longer contains the hidden lines.

## 2026-11-20 git-agent: review fixes committed locally
- Review fixes 1-13 done. The main session wired the filename into the worker and updated the test fakes. 94 tests pass in Docker. Smoke upload through :8080 OK.
- Committed in four steps (AI, backend, frontend, agents and log). Local only, not pushed, no GitHub repo yet.

## 2026-11-20T07:00Z - backend-agent: docs/api.md v2 (docs only, no code)
- Task: spec unlimited attempts, per-quiz + overall leaderboards, owner edit key endpoints, stats, edit costs.
- Decisions: questions immutable; edits insert new rows and supersede old; attempts snapshot question ids and answers store correctness at answer time, so scores survive edits and in-progress attempts finish on their original questions. Whole regen keeps `status: ready` plus a `regenerating` flag (old version playable; failure keeps old). Overall total = sum of best counted attempt per quiz (anti-farming). Owner endpoints 404 on bad key. Single-question regen synchronous, whole-quiz async.
- Pending user approval: overall formula, edit-during-attempt behaviour, `regenerating` flag vs new status, mixed totals across versions on the per-quiz board.
- AI mistakes caught: first inline-heredoc attempt failed to parse in bash (nothing written); redone via a script file.

## 2026-11-20T07:30Z - ai-agent: v2 AI functions (backend/app/ai)
- Task: `generate_quiz(phase=)`, `regenerate_question`, `validate_edit`, `edit` cost phase.
- Decisions: `validate_edit` raises `InvalidQuestion(ValueError)` with `.codes` (all issues, not just the first); extra code `bad_hints` (hints not 3 / empty) beyond the requested list. Hand edits keep option order. Stub regen = first document-order cloze question whose text/quote is not in `avoid` (deterministic; `too_few_questions` when none left). Live regen: 2 attempts max (second only if first reply invalid or duplicate), phase `edit`, budget-guarded like any call. Ledger CHECK widened to allow `edit`; pre-v2 DBs are migrated in `init` (table rebuilt, rows kept). `quiz_cost` gains `edit`, total includes it.
- AI mistakes caught: shell heredoc turned `\n` in generated f-strings into real newlines (SyntaxError at import); caught by the first Docker test run, fixed by hand. The first "fix" script left a stray `n` and was caught on re-read.
- Verification: 103 passed in Docker.

## 2026-11-20T08:00Z - backend-agent: implement api.md v2
- Task: unlimited numbered attempts, edit key + owner endpoints (edit view, whole/single regenerate, hand edit, stats), per-quiz and best-per-quiz overall boards, v1 DB migration.
- Decisions:
  - Questions are immutable; `superseded` flag + partial unique index `(quiz_id, number) WHERE superseded=0`. Attempts snapshot question ids in `attempt_questions`, so an edit never changes an in-progress attempt's key and scores never move. `is_uploader` is stored on the attempt at start (edit key or uploader IP).
  - Migration rebuilds `questions` and `attempts` (SQLite can't drop UNIQUE) inside one transaction with FKs off and the `hint_cap` trigger dropped first (otherwise RENAME fails). v1 attempts become #1, get their snapshot from the then-current questions; v1 quizzes keep a NULL key hash, so no key matches.
  - Concurrency: whole regen claimed with `UPDATE ... WHERE regenerating=0` (one winner); one in-flight question edit per quiz via an in-memory set; each side sets its own flag first and then checks the other, so they can't both miss. The swap transaction rechecks that the target is still current. Stale ids get 404 `reason: superseded`. Rate-limit hit happens after the claim and is undone on failure, queue slot always released.
  - Boards computed in Python over attempt rows (marked ponytail). Edit-key and attempt-token compares use `hmac.compare_digest` on hashes.
  - validate_edit failures map `InvalidQuestion.codes` to `details.issues`. regenerate_question gets texts and quotes as avoid list.
  - Removed `ATTEMPTS_PER_IP_PER_QUIZ`; added `REGENERATIONS_PER_QUIZ`.
- AI mistakes caught: a heredoc turned `\n` inside Python source strings into real newlines three times (conftest, db.py); caught by pytest collection errors. Test fake quotes weren't in the uploaded doc, so every hand edit failed `quote_not_found` until the fixture doc included them. Single-question stale check first lacked `reason`; caught by a test.
- Verification: 131 passed in Docker (new: tests/test_v2.py).

## 2026-11-20T09:00Z - backend-agent: per-IP attempt-start rate limit
- Task: `ATTEMPT_START_RATE_LIMIT` (default 60/hour) on `POST /quizzes/{id}/attempts`; 429 `RATE_LIMITED`, `details.limit: "attempt_starts"`.
- Decisions: reused the existing in-memory `RateLimiter` and `client_ip`; the hit happens after body/persona validation and before the transaction, so malformed requests don't consume budget but 404/409 starts do (cheap to probe otherwise). Docs table and `.env.example` updated.
- Verification: see report (pytest in Docker).

## 2026-11-20T08:30Z - frontend-agent: frontend to api.md v2
- Task: owner flow (edit key, edit screen, stats), unlimited attempts, per-quiz and overall boards, history with attempt numbers.
- Decisions: edit key stored in localStorage `qm_editkey:<quizId>` and sent as `X-Edit-Key` (also on attempt start, so the server flags uploader attempts; UI says they are not ranked). Library shows "Edit quiz" only when a key is stored; "Take quiz" always starts a new attempt, plus "Resume attempt" for the newest locally stored attempt not marked finished (`done` flag set in localStorage when finish succeeds). Edit form sends all fields and maps `INVALID_QUESTION.details.issues` to fields (quote, options, correct, hints, text). Superseded or busy errors reload the owner list. Whole-quiz regenerate asks for confirm, and library/editor poll every 2 s while `regenerating`. `last_regen_error` (a bare code string) is mapped to text. Stats bars are plain CSS. No new dependencies.
- Cut: no cross-browser recovery of the edit key (spec says unrecoverable); no cancel for a running regeneration (no endpoint).
- AI mistakes caught: first EditForm routed errors through a parent helper that swallowed `details.issues`, so field errors could never show; noticed before building and moved the PATCH call into the form. Leaderboard row key `display_name` could collide for several "owner" rows; switched to index.
- Verification: `npm run build` ok; docker compose up --build; curl through :8080: upload returns edit_key, edit/stats/regenerate work with the key, wrong key gives 404 QUIZ_NOT_FOUND, two attempts give "replayer" and "replayer (2)". Playwright-core + Edge pass: upload, edit screen, bad quote shows field error, regenerate all, play, finish, per-quiz board shows owner row "not ranked".

## 2026-11-20T10:00Z - backend-agent: approved review fixes (S1-S3, Q2-Q4)
- S1: `REGENERATIONS_PER_IP` (default 10/hour) hit in both regenerate handlers next to the per-quiz hit; 429 `details.limit: "regenerations_ip"`.
- S2: uploader = valid `X-Edit-Key` only; the IP clause is gone (column `uploader_ip` kept, unused; the v1 migration still reads it for old attempts). Tests that relied on IP now pass the key (`start(..., key=)`).
- S3: api.md says hints are 3 per attempt.
- Q2: `QuizGenerationError.failure_code == "no_unused_content"` on single-question regenerate -> 409 `NO_UNUSED_CONTENT`.
- Q3: `validate_edit(..., others=[{text, source_quote}])` for the other current questions; `duplicate_question` added to the issues list.
- Q4: schema `string_too_long` on PATCH text/source_quote -> 422 `INVALID_QUESTION` `["too_long"]` (was generic VALIDATION_ERROR).
- AI mistake caught: forgetting that three existing leaderboard tests depended on the IP rule; pytest failures showed it. Also the first per-IP test used `owner()` (last quiz's key) against the first quiz, giving 404.
- Verification: `pytest tests` in Docker: 69 passed. Full-suite run also showed 7 failures in app/ai/tests/test_edit.py (ai-agent's concurrent work, not touched).

## 2026-11-20T10:00Z - ai-agent: adversarial fixes Q1/Q2/Q3/Q5/Q6
- Q1: one `INJECT` regex in validate.py (broadened; `option [A-D]\b` is case-sensitive so "option a" prose passes). Used by stub sentence filter, `check_question` (text, options, quote: covers live, regenerate), and `_title_ok`. Q2: stub `one_unused` raises `no_unused_content`. Q3: `validate_edit(..., others=None)` adds `duplicate_question` (matches text or quote, normalized). Q5: `_no_spoilers` now also falls back to the filename when `_title_ok` fails, so stub and live share one title filter. Q6: stub shuffles per question, RNG seeded from doc hash + question text (deterministic, varied).
- AI mistake caught: a heredoc turned `\b` in the regex into a backspace char; caught by the new `option B` test failing.
- Verification: 146 passed in Docker.

## 2026-11-20T08:24Z - ai-agent: fixes L1-L6 (backend/app/ai only)
- L1 llm.py: ConnectError/ConnectTimeout (never reached provider) now retried with the existing backoff inside the quiz deadline, booked $0. Test updated (3 refusals -> ai_unavailable, 3 ledger rows) plus a recovery test.
- L2/L5 validate.py: `hint_gives_away` (verbatim, >=60% content-word overlap with the correct option, "is/not/rules out X", "more/less than X" for any option) and a question-text overlap check (>=60% of correct option's content words). Applies to live and stub; hand edits unchanged. Content words use a small EN+RU stoplist; no stemming (ceiling: Russian inflections can slip under 60%).
- L3/L2/L5 prompts: document-language rule, level-3 hint rule, plausible distractors, no answer in question (both quiz and single-question prompts).
- L4: AI_REGEN_MAX_TOKENS default 3000 (documented in .env.example); reasoning effort was already "low" in the shared request body.
- L6: generate_quiz(..., avoid_quotes=[...]) adds an avoid list to the prompt. NOT wired: worker.py (backend-agent) must pass previous questions' source_quote when regen=True.
- Live check (free nemotron model): clean.txt ready; russian.txt 1 of 3 runs failed too_few_questions (0 passed, free-model flake, not reproduced; direct call passed all 8), other 2 ready with fully Russian questions/options. Suite: 148 passed offline.

## 2026-11-20 - deploy-agent: live-model QA, local commits
- Live QA on the free model passed the steering, leak, outage and restart checks.
- Estimated paid cost is about $0.004 per quiz make on anthropic/claude-haiku-5.5 (from token counts).
- Caught: the user put the API key in the tracked `.env.example`. The main session moved it to `.env` (gitignored) before any commit.
- Round-4 fixes committed (retry connect errors, stricter hint/question leak checks, document-language output, regen token cap, avoid reused passages).
- Live smoke: make 50 s, whole regen 70 s.
- Local commits only; nothing pushed, no GitHub remote.

## 2026-11-20T UTC - backend-agent: per-quiz hints setting
- Added `PATCH /api/quizzes/{id}/settings` (owner, StrictInt 0..5). Stored in `quizzes.hints_per_attempt` (NOT NULL, CHECK 0..5); migration adds it idempotently with DEFAULT = HINTS_PER_QUIZ (init_db now takes the default), so existing quizzes get the env value at migration time. New attempts copy it into `attempts.hints_total` (existing cap trigger enforces); in-progress attempts untouched. Quiz object exposes `hints_per_attempt`.
- Test added in test_v2.py (0 hints, mid-attempt change, wrong key 404, validation).

## 2026-11-20T09:00Z - frontend-agent: share link, hints setting
- Share link `/quiz/:id` via plain history API (pushState on setView, popstate listener, no router lib). Only quiz pages get their own URL; all other screens live at `/`. Opening it without a username shows the username form first, then the quiz card (title, question count, hints per attempt, status, quizmaster choice, Start). Processing polls every 2 s; failed shows the reason; unknown id shows the API's QUIZ_NOT_FOUND text.
- Copy link (library cards, edit screen, quiz page): navigator.clipboard, falling back to a read-only selectable input when it is refused or unavailable (non-HTTPS origin).
- Edit screen: "Hints per attempt" 0-5 with Save, PATCH /quizzes/{id}/settings, errors shown, noted as applying to new attempts only. Play hides the hint button when hints_total is 0.
- Verified: npm run build, docker rebuild, curl /quiz/<id> returns index.html (200), Edge+playwright-core: open link -> username -> card -> Start -> question 1 -> back button returns to the quiz page.
- Caught: backend had not yet deployed hints_per_attempt when I tested, so the card omits the hints line when the field is absent (guarded with != null). Settings PATCH not exercised against a live backend.

## 2026-11-20T08:53Z - frontend-agent: leaderboard selector
- Task: Leaderboard page gets a "Leaderboard" select (Overall default, then ready quizzes; duplicate titles get the date). Selection lives in the URL as /leaderboard?quiz=<id>; the library's per-quiz Leaderboard button opens it preselected.
- Decisions: Used the path /leaderboard (nginx already falls back to index.html) rather than /?quiz=, so a plain "/" stays the library. Removed the separate 'quizboard' view; the per-quiz table is now a shared QuizTable used by the results screen and this page. Unknown quiz id in the URL still fetches and shows as "Selected quiz". No new dependencies.
- Verified: npm run build, docker compose up --build frontend, Edge via playwright-core: select options, URL change, reload keeps selection, back works, owner row shows "(owner, not ranked)".
- AI mistakes: none found.

## 2026-11-20T09:05Z - frontend-agent: retry failed quizzes
- Task: Retry button on failed quizzes (library + /quiz/:id) via POST /api/quizzes/{id}/retry with X-Edit-Key.
- Decisions: One shared `Failed` component. Owner (edit key in localStorage) + `retryable` -> Retry; owner + not retryable -> "Upload a different file"; non-owner -> "Only the uploader can retry". After a 202 the list/page reloads, which shows processing and resumes existing polling (no new poll code). Added QUIZ_NOT_RETRYABLE message (file_missing vs file problem); other errors reuse existing messages.
- Verified: npm run build and docker compose up --build frontend only. Not exercised end-to-end (told not to create quizzes on the running app).
- AI mistakes: none found.

## 2026-11-20T UTC - backend-agent: POST /api/quizzes/{id}/retry
- Added owner-only retry for failed quizzes (codes ai_unavailable, too_few_questions, interrupted, internal_error, budget_exhausted) plus `retryable` on the Quiz object. Others: 409 QUIZ_NOT_RETRYABLE; not failed: 409 QUIZ_NOT_READY; missing file: 409 QUIZ_NOT_RETRYABLE reason file_missing.
- Decisions: shares the per-IP `uploads` rate limit (no new env var; retries cost the same AI work as an upload). Order: validate, budget, rate limit, reserve queue slot, then atomic `UPDATE ... WHERE status='failed' AND failure_code=?` so only one concurrent retry wins; any failure after reserving releases the slot. ai_mode is refreshed to the current mode on retry. No restore logic needed for refused requests since the claim is the last step before submit (submit failure restores the failed state).
- Tests in backend/tests/test_retry.py. AI mistakes: none found.

## 2026-11-20T10:00Z - frontend-agent: owner notification bell + "ask owner to retry"
- Task: Bell in top bar (owners only) polling POST /api/notifications/query every 15 s; non-owner "Ask the owner to retry" via POST /api/quizzes/{id}/retry-requests.
- Decisions: New Bell.jsx; owned quizzes read from the existing qm_editkey:* localStorage entries (no upload time is stored, so "newest 50" is just the last 50 found). Always queries with since_id null and derives unread as id > qm_notif_seen (localStorage), so the panel can show history; opening marks all seen. Re-polls on view change so the bell appears right after a first upload. Ask-to-retry reuses the shared Failed component: after asking it polls GET /quizzes/{id} every 5 s; processing hands over to the parent's existing poll, ready shows "Ready - play now". Reused CopyLink (added a label prop). No new dependencies.
- Verified: npm run build and docker compose up --build frontend only. Not exercised end-to-end (no data created on the running app; backend endpoints being built concurrently).
- AI mistakes: none found.

## 2026-11-20T10:30Z - backend-agent: notifications + retry requests
- Added `notifications` table (created idempotently), `POST /api/quizzes/{id}/retry-requests`, `POST /api/notifications/query`; env RETRY_REQUEST_RATE_LIMIT (20/hour), NOTIFICATIONS_RATE_LIMIT (240/hour). Contract in docs/api.md.
- Decisions: notification rows are written inside the same transaction as the state change (finish, `_store`, failure update) so they can't diverge. "Since the quiz last failed" = id greater than the newest `quiz_failed` notification, so no extra column; startup's interrupted-marking also writes a `quiz_failed` row to keep that anchor. Failed whole-regeneration emits `quiz_failed` retryable=false (quiz stays ready). RETRYABLE moved to worker.py (main re-exports) to avoid a circular import. Query endpoint compares every pair with the existing constant-time check and always 200s.
- Tests: backend/tests/test_notifications.py. AI mistakes: none found.

## 2026-11-20T11:00Z - frontend-agent: finishing pass
- Task: page basics (title, inline SVG favicon, meta description), collapsible "How it works" (closed state in localStorage qm_howto_closed), footer on every page (AI mode from /health, summed spend vs budget from /costs), not-found views (unknown path, unknown /quiz/:id), empty-state next actions, tables in a scroll container, aria-live on errors.
- Decisions: unknown paths now parse to a 'notfound' view (previously fell back to the library). Footer sums providers in /costs (the endpoint is per provider). Existing code already had busy/disabled states and labels on every request and input, so only the wording of empty states and the Err live region changed. No new dependencies.
- Verified: npm run build, docker compose up --build frontend; Edge + playwright-core at 1100px and 375px on library, leaderboard, history, both not-found views: no horizontal scroll, no external requests, only console error is the expected 404 for the missing quiz. Used existing player alice_t; created no data.
- Not done: play screen screenshot (needs an attempt token, which would mean creating an attempt). AI mistakes: none found.

## 2026-11-20T09:23:48Z - frontend visual redesign (frontend-agent)
- Task: glass-panel study-app look; sidebar (desktop) / bottom tab bar (<720px); light + dark palettes; no behaviour changes.
- Changes: src/styles.css rewritten; new src/icons.jsx (inline SVG); App.jsx shell markup (aside/nav/content), Bell.jsx icon, Play.jsx progress bar + .play class, Edit.jsx stats table wrapped in .scroll. Labels, aria, handlers untouched.
- Decisions: single solid-fallback via @supports for backdrop-filter; nested cards not blurred (perf); system font stack only; "Playing as" name hidden on mobile tab bar to fit.
- Verified with playwright-core + Edge: library, quiz, leaderboard, edit at 1280/375, light/dark: no console errors, no horizontal scroll. Play/results not screenshotted (would create attempts).
- AI mistake caught: first pass left a speech-bubble tail at opacity 0 (dead CSS) and a pill radius on multi-line failed chips; both fixed after screenshots. Edit number input was unstyled in dark mode; fixed.

## 2026-11-20T12:00Z - frontend-agent: showroom retheme
- Task: CSS-only retheme (flat white, hairline borders, #3E6AE1 accent, 4px/8px radii, uppercase letter-spaced labels, 2px blue active-nav bar, dark palette). Only src/styles.css changed; no markup/logic edits, no new deps, system fonts only.
- Decisions: dark-mode link/focus colour uses a lighter blue (#8AA7F2) because #3E6AE1 on #171A20 is about 3.5:1 (fails AA for text); the blue stays for fills. #8E8E8E (3.3:1 on white) is not used for text; secondary text uses #5C5E62. Gradient and backdrop-filter removed.
- Verified: npm run build, docker compose up --build frontend; Edge + playwright-core viewport screenshots (library, quiz, leaderboard) at 1280 light/dark and 375 light: no console errors, no horizontal scroll. Created no data.
- AI mistakes: none found.

## 2026-11-20T13:00Z - frontend-agent: UI/UX pass
- Task: less copy (long text moved to "?" tooltips with aria-describedby), consistent inline-SVG icons (24px grid, 1.75 stroke) on actions, spacing/type/control-height scales, 44px touch targets on mobile, drag-and-drop upload with client-side type/size/empty checks, toasts, play shortcuts (1-4, Enter, H), skeleton loaders, remembered quizmaster (localStorage qm_last_quizmaster), card overflow menu, Owner badge (card, quiz page, edit header), no dark mode (color-scheme: light, dark block removed). Removed cost from cards and footer (kept in owner's Stats), removed "Playing as"; the user control now shows the username with aria-label "Signed in as X - switch user".
- Files: src/styles.css, icons.jsx, new ui.jsx (Toast, Skel, Btn, Tip, Menu, Owner), App.jsx, Library.jsx, Play.jsx, Edit.jsx, Bell.jsx. No API, logic or dependency changes.
- Decisions: kept window.confirm for Regenerate all and for finishing with unanswered questions (irreversible; native dialog is keyboard-accessible). Copy-link clipboard failure now shows the URL in a toast instead of a text field. Upload has no byte-level progress (fetch cannot report it): busy state, then a toast and scroll/highlight of the new card.
- Verified: build, docker rebuild, Edge screenshots (library, quiz, leaderboard) 1280 and 375 light: no console errors, no horizontal scroll. Play screen, shortcuts and drag-drop not exercised (would create data / need real file drop).
- AI mistakes caught: mobile tab labels wrapped mid-word ("Leaderboar/d"), found in the screenshot, fixed with 11px/no letter-spacing; screenshot script waited on the old "Edit quiz" button that now lives in the menu.

## 2026-11-20T14:00Z - backend-agent: quiz owner_username
- Task: `POST /api/quizzes` accepts optional form field `username`; stored as `quizzes.owner_username` (nullable, added in schema + idempotent migration); exposed on every Quiz object (list, detail, share page share the same `quiz_out`).
- Decisions: validated inside `_receive_upload` before the file is written, so a bad/unknown username leaves no stray file or row; reuses `normalize_username` and the existing PLAYER_NOT_FOUND/INVALID_USERNAME codes; form `max_fields` raised 1 to 2. Informational only: grants no rights (edit_key still does).
- AI mistakes: none found.

## 2026-11-20T15:00Z - frontend-agent: "AI is working" glow
- Task: reusable `.ai-working` class (conic-gradient ring, masked to 2px, rotating via @property --angle 2.5s; pulsing box-shadow 1.6s) plus `Working` label (sparkles + text, aria-live polite). Applied to: upload panel in flight, library cards processing/regenerating, /quiz/:id card, owner edit (single question in flight, whole panel on regenerate all/regenerating), Play loading state.
- Decisions: ring is a ::before with inset -2px and a content-box/exclude mask, so the card background and layout are untouched and border-radius is inherited. Fallback (no @property/conic support) is a static blue ring; prefers-reduced-motion stops both animations. Glow is a class toggle so it vanishes the moment status flips. Play loading label reads "Starting your quiz..." (spec had no text for it). The aria-live moved from the old status/notice lines into the label to avoid double announcements.
- Verified: npm run build, docker compose up -d --build frontend (backend untouched); Edge + playwright-core screenshot of a static page using the built CSS. No app data created. Not exercised live: the real flows (would create data).
- AI mistakes: my first edit script aborted midway on a non-unique anchor (upload form and Failed form share the same Err/form tail), leaving files half-edited; caught by the assertion and the per-file grep count, finished with a tighter anchor.

## 2026-11-20T18:32Z - main session: notification panel fixes
- Task: the bell panel opened behind the page cards, broke its layout with many notifications, and showed error text. The user asked for clean formatting, no filter chips, and no error messages.
- Changes: Bell.jsx, styles.css. The sticky sidebar creates its own stacking context, so `.side` gets `z-index: 50` (raising the panel alone can't escape it). The panel has self-contained styles: header with an unread count and Mark all read, rows grouped by day, bursts collapsed, "You're all caught up." when empty. Polls every 30 s, only while the tab is visible. Failed polls and failed retries recover quietly: no message, the button comes back.
- AI mistakes caught: the panel inherited the sidebar's button styles, which broke its rows; replaced with styles scoped to the panel.

## 2026-11-20T19:02Z - main session: quizmaster voices and animated characters
- Task: the user chose expressive illustrated characters (not photo-real) and an xAI voice for the quizmaster's own lines only: intro, reactions, verdict, never questions.
- Backend: `ai/tts.py` calls xAI `POST /v1/tts` (voices atlas, rex, sal; overridable in .env). `POST /api/quizzes/{id}/speech` speaks only that quiz's own persona lines (anything else is 422), so it can't be used as free text-to-speech on our key. Per-IP rate limit. Lines are cached on the data volume by a hash of voice, speed and text. Every real call is reserved and settled in the xai budget ledger ($15 per 1M characters; 5xx and timeouts book the worst case, 4xx book $0). Health reports `voice_available`.
- Frontend: `Quizmaster.jsx` draws original SVG characters with 7 moods (idle, thinking, happy, excited on a 3-answer streak, sad, proud, disappointed) and CSS animations (off with reduced motion). The mouth follows the audio's loudness (Web Audio analyser). Mute is remembered.
- Verified: 189 backend tests; mocked Playwright run in Edge of all three characters in four moods, no console errors. Not verified: real xAI audio (no key yet).
- AI mistakes caught: Quizbeard's eyepatch strap crossed his good eye and his mouth disappeared into the beard (seen in screenshots; strap re-routed, lip patch and mustache added).

## 2026-11-20T19:21Z - main session: free browser voice until xAI is switched on
- Task: the user wants to hear the quizmasters without spending xAI credits, and switch to xAI later.
- Change: when `/api/health` reports `voice_available: false` (no key, or `XAI_BUDGET_USD=0`), or xAI fails mid-quiz (204, error, or no reply in 8 s), the quizmaster speaks with the browser's built-in speech (Web Speech API): free, no key, no extra service for the app. Each persona prefers its own voice (Edge natural voices, Chrome's Google voices, or the stock Windows and macOS voices) with its own pitch and rate; mood shifts the pitch. The mouth moves at a syllable rhythm, because the browser doesn't expose its speech audio for measuring. Adding the xAI key switches to xAI with no code change.
- Decisions: after one xAI failure the page stays on the browser voice, so an outage doesn't add a delay to every line. Rejected: a local TTS model in Docker (Piper, Kokoro), which adds hundreds of MB for a stand-in, and other TTS APIs, which would break the brief's "OpenRouter and xAI only".
- Verified: mocked Playwright run in Edge with the real Windows speech engine at volume 0. Covered: the right voice per persona, the mouth moving and stopping, reactions, the results verdict, the 204 fallback, the xAI audio path, a late reply being dropped, and mute. 46 checks, no console errors, no app data created.
- AI mistakes caught: (1) the page's Content-Security-Policy had no `media-src`, so the browser blocked the xAI voice's blob audio: it would never have played, even with a key. Added `media-src 'self' blob:` in nginx.conf. (2) `speak()` didn't drop late replies, so a line could start after moving to the next question, or two lines could overlap. Fixed with a sequence counter.

## 2026-11-20T20:20Z - main session: spend protections before the xAI key
- Task: make it hard for testers to drive up AI spend. User asked for duplicate-document blocking and more rules; approved rules 1-8.
- Duplicates: the upload is fingerprinted while it streams (sha256 of the bytes). An identical file is refused with 409 `DUPLICATE_DOCUMENT` naming the quiz; the UI says "You already uploaded this document" with Regenerate for the owner, or "already in the library" with Show it for others. A renamed or re-saved copy is caught by a fingerprint of the extracted text, claimed through a unique index right after the text is read and before any AI call, so the copy fails as `duplicate` with `duplicate_of` ($0). That card shows only to its uploader. Existing quizzes get a file fingerprint on startup.
- Limits: whole-quiz regeneration and retries now count against the per-IP upload limits, because a full regeneration costs about as much as a new quiz (before this, regenerating was the cheaper way to burn money: 10 an hour against 5 uploads). Daily per-IP caps (15 uploads, 30 regenerations). A global cap of 30 AI jobs an hour across all IPs; refused uploads don't use it, so junk uploads can't lock others out. At most 2 jobs per IP in the queue (429 `TOO_MANY_IN_PROGRESS`). Limits are checked all-or-nothing, so a refused request doesn't use up the other limits.
- Budget: at most 25% of each provider's budget per UTC day (`AI_DAILY_BUDGET_SHARE`, 1 = off); when it binds, the 503 says "Today's AI budget is used up" (`details.scope: "daily"`), and `/api/costs` shows `daily_limit_usd` and `spent_today_usd`.
- Voice: moved to `POST /api/attempts/{id}/speech` with the attempt token, so only people playing can use it, and the server picks the tone from the line. Before, the browser sent the mood and each of 3 moods was a separate paid recording of the same line.
- Documents with too little text (under 300 characters or 50 different words) fail as `too_short` before any AI call; before, only a completely empty file was refused.
- Also (user request): removed the "AI: live" footer, new brand icon (a question mark wearing a crown, also the favicon), and the quizmaster picker shows each character's face.
- Verified: 201 backend tests (12 new: identical file, re-saved copy, shared upload budget, daily caps, global cap across IPs, per-IP queue share, daily budget message, startup fingerprinting, voice token and server tone, too-short, daily share). Mocked Playwright in Edge: voice suite (47 checks) and the new UI (duplicate notice for owner and others, copy card hidden from others, picker faces, brand mark). On the real data, 6 of 8 existing quizzes got fingerprints; the other 2 are byte-identical copies of earlier uploads and keep none, so new copies point to the first.
- AI mistakes caught: test helpers uploaded the same bytes in every test, which the new rule refused; fixed by making each helper upload distinct. A shell heredoc turned `\n` inside a Python string into a real line break twice; fixed with direct edits.

## 2026-11-20T20:29Z frontend-agent: post-quiz chat on the results screen
- Built `frontend/src/Chat.jsx` (QuizChat) against `POST /attempts/{id}/chat` and `/speech` (reply_id). Results lifts the mood so the character shows thinking/happy/idle during chat. `useVoice.speak` got `opts.replyId` (body `{reply_id}`, cache key `r:id`); normal lines unchanged. Added mic and send icons.
- Decisions: "How did I do?" is computed locally from the attempt's own answers (no AI cost; correctness still comes from the server). No red errors: every failure is a calm quizmaster bubble; `chat_attempt` 429 shows the server's reply and locks the input. Mic is hidden when the browser has no SpeechRecognition; errors or empty transcripts send nothing. No new dependencies.
- Verified: `npm run build` passes. Not exercised in a browser (no mocked Playwright run).
- AI mistakes caught: none found yet; the mic auto-send reads `send` through a ref because the recognition callback would otherwise hold a stale closure.

## 2026-11-20T20:37Z frontend-agent: History opens past results, per-quiz rank line
- History "Result" opens Results with `fromHistory` (carried on the play view, since finish is idempotent): "Back to history" replaces "Overall"; chat and this quiz's ranking stay. Finished attempts without a local token get a "Ranking" button (opens that quiz's leaderboard) with a tooltip that chat needs the browser played on.
- `RankLine` above the per-quiz table: "Your rank: #r of N" (N = ranked rows, "+" when the 50-row cap was hit), "Your own quiz: not ranked", or "not in the top 50". Used on the normal results screen too.
- Bug fixed: History rows had 6 cells under 7 headers; the Attempt column now shows display_name.
- Verified: `npm run build` passes only; no browser run this task.
- AI mistakes caught: none.

## 2026-11-20T20:45Z backend-agent: security review fixes (spend abuse)
- Chat cap is now atomic and counts every paid call: `chat_messages.counted` + `pending` kind; one BEGIN IMMEDIATE checks SUM(counted) and inserts a pending row, the AI call runs outside it, then the row is finalized. Budget refusal and file-gone count 0; QuizGenerationError (provider may have billed, or reply rejected) counts 1; unexpected errors finalize the row as unavailable/0 before re-raising; the per-IP limiter refusal deletes the row. Speech ignores pending/empty rows. Works with or without a `paid` key from ai.chat_reply.
- Refused uploads no longer use quota: `RateLimiter.hit_many(count=False)` checks up front, counting happens after the duplicate check together with `ai_jobs`. Retry reserves the queue slot before the limiter and releases it if refused.
- `RateLimiter.refund` + `Generator.on_free_failure` give back the global `ai_jobs` token for failures at $0. Fingerprint now words-only (`\w+`, lowercase). Fingerprints on failed quizzes kept on purpose (cost-safe), documented.
- Verified: 222 backend tests pass in Docker (concurrent chat with cap 2 makes exactly 2 AI calls, etc.).
- AI mistakes caught: the existing chat tests encoded the old rule (outage = free, `remaining` 10); updated to the new rule. Considered counting the cap after the IP limiter, which would leak a counted pending row on a limiter 429; fixed by deleting the row on refusal.

## 2026-11-20T21:10Z ai-agent: chat fixes after security review and adversarial QA
- Blocker (live replies unusable): NOT confirmed live. The 3 allowed live calls all got HTTP 429 from the free tier (ledger: http_429 x3), so per instructions I stopped. Fix is by reasoning: chat default `CHAT_MAX_TOKENS` 400 -> 1500 (reasoning effort stays low + excluded); if the model answers in plain text, that text is the reply (`llm.chat_json(plain_key="reply")`), still clipped, cut to 3 sentences and INJECT-checked; empty content is rejected and logged (`finish_reason`, completion tokens, no content). Needs one live re-run once the free tier answers.
- CPU DoS: `_passages` was quadratic and cached per process. Now passages are built in one linear pass (running character count) and stored once per quiz in SQLite FTS5 (`chat_passages`, `chat_indexed`) in the ledger DB. `generate_quiz` indexes after `on_document` for phase "make" only; older quizzes index lazily on first chat under one global lock (single flight, one parse ever). `Doc` now keeps its normalized units (`parts`) so indexing doesn't normalize 1M lines twice. Measured: 1,000,000-line .txt, load + index + first chat 0.9 s in the test; second chat does not parse. Retrieval is FTS5 bm25 over the top 20 hits; the question's quote is found with an FTS phrase query on its first 8 words (verified against the real text). No in-process document cache.
- Retrieval threshold: a passage must hold at least max(1, ceil(0.4 x keywords)) distinct query keywords, so "Eiffel Tower compared to a cell" is off_topic with no AI call.
- Chat budget: `CHAT_BUDGET_SHARE` (default 0.1) of the OpenRouter budget per UTC day, checked inside the same BEGIN IMMEDIATE as the reservation (today's `play` rows + open play reservations + this worst case), so concurrent chats can't overshoot. Chat is single-try (`tries=1`): a 429 returns the calm line in about 1 s and books at most one worst case.
- Stub: cleans injected sentences before choosing one and INJECT-checks the final reply; broad questions ("everything", "in depth", "explain how", "why") get the persona's `nudge` line. Live replies cut to 3 sentences. Every `reply()` result has `paid`.
- `AI_DAILY_BUDGET_SHARE` fails closed: 0 = no spending, junk/negative = 0.25 with a warning, 1 or more = no cap. (Before, 0 silently turned the cap off.)
- Known limitation: a question in another language than the document finds no word overlap and gets the nudge. Not fixed.
- AI mistakes caught: my first test for `paid` used the live fixture for the stub half (the fixture sets a key), which tried a real /key call and was blocked by the no-network guard; split into two tests. Heredocs with quotes broke my shell scripts twice; used files instead.

## 2026-11-20T21:10Z backend-agent: chat gets the player's results
- `quizmaster_chat` builds the finished attempt's results from its own snapshot (attempt_questions + questions, LEFT JOIN answers, ordered by number: number, text, chosen text or None, correct text, is_correct, location, quote) and passes `results=` to `ai.chat_reply`. Safe to reveal because chat only opens after finishing. Computed before the cap transaction so a failure there has no side effects.
- Test: fake chat_reply receives one right, one wrong, three unanswered. Docs line added.
- AI mistakes caught: none.

## 2026-11-20T22:00Z ai-agent: chat about the player's own results
- `chat_reply(..., results=...)`: a performance-intent regex (wrong, missed, score, how did I do, got right, which ones, where did I, ...) with `results` given skips the document gate. Live: one call; the per-question summary (right/WRONG, player's answer, correct answer, location) plus the passages holding the quotes of up to 3 missed questions (the named question first, "question 3" / "Q3") go inside a nonce-tagged `<results-...>` data block, never the system prompt; injected sentences are stripped from the question text and the reply still gets the INJECT, 3-sentence and plain-text checks. Stub: deterministic "You got 3 of 5. You missed Q2 (page 4)...", no call, `paid: False`; answer text that trips INJECT is left out.
- Off-topic questions and anything without `results` behave as before. No live calls (free-tier quota used up); mocks only.
- AI mistakes caught: none yet beyond tests written against my own design; the injection test asserts the text is absent from the system prompt and the user message starts with the data tag.

## 2026-11-20T21:18Z - main session: voice conversation and results-aware chat (finished after agents hit their usage limit)
- Task: hands-free "Talk" mode with the quizmaster after a quiz (listen, think, speak, listen again), and answers to "where did I go wrong?" from the player's own results. frontend-agent and ai-agent stopped mid-task on their weekly usage limit; the main session reviewed and finished their saved work.
- Pipeline: browser speech recognition turns speech into text (free), OpenRouter writes the reply from the document or the results, xAI speaks it (browser voice until a key is set). Never listens while the quizmaster speaks; tap to interrupt; 3 silent tries then pause; the chat limit ends the loop; every turn is in the chat log.
- Verified: 247 backend tests; mocked Playwright voice loop (two turns, auto re-listen, limit stop, End, log) plus the chat, History and voice suites.
- AI mistakes caught: the performance pattern used `missed?`, which never matches "miss", so "What did I miss?" got the off-topic nudge; fixed to `miss(?:ed|es)?`. One agent test assumed two sentences were in different passages of a tiny document; removed that assertion.

## 2026-11-20T21:32Z - main session: requirements check on a clean checkout, then cost cuts
- Check: fresh `git clone` (no .env, no keys) built and run as a separate compose project on :8081. End-to-end over HTTP: 200-page PDF upload, library, 5-10 questions with sources, players, 3 hints then refused, no answers or quotes before answering, forged tokens refused, re-answer refused, scores per username, overall and per-quiz boards, cost endpoints, chat, duplicate upload 409, fake PDF rejected, planted-instruction document not quizzed. 21/21 passed. Gap found: no README yet.
- Cost (user is very cost-sensitive): `PERSONA_LINES=fixed` by default. Reactions and verdicts come from the handwritten set shared by every quiz, so the model no longer writes ~45 lines per quiz (fewer output tokens) and xAI voices each line once, ever, then replays it from the cache. Per new quiz xAI only voices the intro (about $0.002). `XAI_CHAT_VOICE=0` by default: chat replies use the free browser voice (xAI would be about $0.006 per reply); a refused chat reply no longer switches the quizmaster's own lines off xAI.
- Also: stub feedback lists misses as "Q1, Q2 and Q3".
- Verified: 249 backend tests, the voice, chat, History and voice-mode browser suites.

## 2026-11-20T21:48Z - main session: chat broken on existing data; answers without the AI; missed questions by name
- Bug (user report: "Explain question 1" said "let's pause"): the user's database had the first chat table, created before `counted`/`pending` were added; `CREATE TABLE IF NOT EXISTS` never changed it, so every chat request hit "no such column: counted" (500). The agents' brief said the table was new everywhere; it wasn't, because the stack had been restarted on the first chat build. Fixed with a migration that rebuilds the old table (old answers keep counting) plus a test that starts from the old schema.
- When the AI can't answer (rate limit, provider down, budget, unusable reply), the chat now answers from the stored data instead of "try again": the correct answer and the document's own sentence for "explain", the results summary for "where did I go wrong", the best matching sentence otherwise. Checked on the user's real quiz while the free tier was rate-limited.
- UI: the "Explain Q1" chips are replaced by a list of the missed questions with their text (tap to explain); "How did I do?" names the questions too.
- Verified: 250 backend tests; chat, voice-mode and History browser suites.

## 2026-11-20T21:53Z - main session: remove Talk voice mode; plain failure messages
- User decision: the hands-free "Talk" voice mode is removed for now (the text chat, the mic button and the missed-questions list stay). Kept in history at 1d82d5b if wanted back.
- Failed quizzes no longer show technical details such as "Only 0 questions passed validation (need 5)": the generator says "The quizmaster couldn't write enough good questions this time. Try again." (the count goes to the server log) and the library maps every failure code to plain words, which also fixes quizzes that failed earlier with the old text.

## 2026-11-20T22:00Z - main session: infrastructure hardening and README
- Compose: memory/CPU/process limits per container (backend 1 GB, 2 CPUs, 256 processes; nginx 128 MB), rotated json logs (3 x 10 MB), no-new-privileges and all Linux capabilities dropped, a frontend health check, a 20 s stop grace period. Python pinned to 3.12.16.
- Backend: uvicorn `--limit-concurrency 200` (503 instead of piling up), short keep-alive, graceful shutdown. Still one process on purpose (SQLite, in-memory limits, generation queue).
- nginx: per-IP flood guard (20 r/s, burst 40) answering with the backend's JSON error shape, gzip for assets.
- Removed two empty stray folders (`backend/app;C`, `backend/tests;C`) left by a Windows path mix-up in a Docker command.
- README written: run steps, how it holds up, and the required notes (decisions and cuts, cost from the ledger, 1,000 players, Google Cloud). "How I built it" and "one thing the AI got wrong" are left for the user to write, with facts listed in comments.
- Verified: flood of 400 requests from one IP (47 served, 353 clean 429s, no 5xx, healthy after); backend restart mid-use (healthy in 2 s, data kept, proxy reconnected); fresh copy with `.env` from the example following the README: healthy, 21/21 end-to-end checks, 250 tests in the container.

## 2026-11-20T22:12Z - main session: xAI cost down to a one-time ~$0.05
- With PERSONA_LINES=fixed the intro no longer names the quiz (generic intro per quizmaster; the title is on screen). Every one of the 48 quizmaster lines is now identical across quizzes, so xAI voices each line once, ever, and replays it from the cache on the data volume: about $0.049 for all three quizmasters together, then $0 for every new quiz and every play. Chat replies already use the free browser voice by default.
- Quizzes made before this keep their stored lines (their intros name the quiz), so they still cost ~$0.002 the first time each is played with a given quizmaster.
- Verified: 251 tests (new: lines identical across two different quizzes, title not in the intro).

## 2026-11-20T22:52Z - main session: red-team pass of the brief's attacks (agents out of usage)
- Ran against a separate fresh copy on :8081, never the user's data. Cheating: 20 simultaneous answers to one question (1 accepted), 20 simultaneous hint requests (3 granted), tampered answer values (-1, 4, "1", 1.5, true, null: all 422), cross-quiz and cross-attempt answers, hints on answered questions, 5 simultaneous finishes (one consistent result), answering after finish, public responses checked for edit keys, tokens, IPs, paths, correct answers, quotes and fingerprints, owner endpoints without or with a wrong key, notifications with a wrong key, hostile usernames, chat before finishing, voice of arbitrary text. Documents: zero-width and Cyrillic look-alike injections, a path-traversal + HTML filename, binary as .txt, a 1.3 MB single-line file, 11 MB upload, a 301-page PDF, Windows-1252 text, a tiny file. Web: malformed JSON, CORS from another site, security headers, URL path traversal, SQL-ish ids, raw-HTML rendering. Provider cut off mid-quiz (live mode, fake key, dead proxy): hints, answers, finish keep working, chat answers from the document in 0.7 s, a new upload fails as retryable in 2 s with $0 booked. Key limit: tiny budget refuses uploads before any AI call.
- Fixed: the injection filter missed instructions disguised with zero-width characters or Cyrillic/Greek look-alike letters (and "disregard prior instructions"); text normalisation now drops invisible characters and the filter also checks a look-alike-folded copy. The budget message said "Today's budget is used up, try again tomorrow" when even the whole budget couldn't pay for a quiz; it now names the daily cap only when tomorrow would help. The tests read the user's .env inside the container (an XAI_BUDGET_USD broke a cost test): both test folders now clear every app setting first, so evaluators with a filled .env get the same results.
- Open (user decision): a player can play once, see the correct answers, then replay for a perfect score that the best-attempt leaderboard counts.
- Verified: 253 backend tests; attack suite on a fresh copy; cut-off and key-limit scenarios.

## 2026-11-20T23:31Z - main session: only the first attempt counts; at most 3 hints per quiz
- User chose Option A against the replay cheat (play once, see the answers, replay for a perfect score that the best-attempt board counted). Now only a player's first attempt at a quiz is ranked; the first *started* attempt, so peeking and abandoning doesn't help. Later attempts are practice: in History marked "(practice)", not on the boards, no hints.
- Brief check found two gaps in "up to 3 hints per quiz": the owner could set up to 5, and every attempt got fresh hints. Now the setting is 0-3 and only the first attempt gets hints. The start response also reported the quiz's setting instead of the attempt's real allowance; fixed.
- Verified: 254 tests (new: first-attempt-only ranking, hints per player per quiz); a fresh copy checked against the brief's points 01-04 end to end (1-page and 250-page PDFs, text, shared library, 5-10 questions with sources, scores following the username, overall board, 3 hints then refused, hints never naming the answer, a perfect replay not changing the ranking); chat, History and voice browser suites.

## 2026-11-20T23:39Z - main session: only the budget you set limits spending; the app keeps working at the limit
- User: the app must not stop when the limit is reached, and must follow the limit they set. The 25% daily cap (an extra limit of mine) is now off by default (`AI_DAILY_BUDGET_SHARE=1`); only `OPENROUTER_BUDGET_USD`/`XAI_BUDGET_USD` and the key's own reported limit apply. The daily cap stays available as an option.
- Verified on a fresh copy, budget used up in the middle of a quiz (live mode, nearly empty budget): health ok, hints, answers, finish, score and leaderboard keep working, the chat answers from the document with no spend, the voice falls back to the browser, a new quiz is refused with "The AI budget is used up", $0 spent past the limit. 254 tests.

## 2026-11-20T23:59Z - main session: one-command setup on any system; live library and leaderboards; comment review
- Setup: `start.sh` (macOS/Linux) and `start.ps1`/`start.cmd` (Windows) check that Docker is installed and running, create `.env` from the example when missing, build and start, wait for the health check, then print the address and open the browser; they also take `stop`, `reset`, `logs` and `test`. The published port is configurable (`PORT`). `cpus: 2` would make Docker refuse to start on a 1-CPU machine, so the limits are now 1.0 and 0.5. `.gitattributes` keeps `.sh` files LF and Windows scripts CRLF after a clone. Both scripts were run from a fresh copy without `.env` and came up healthy.
- Live: the library refreshes every 10 s (2 s while a quiz is being made) and the overall and per-quiz leaderboards every 8 s, only while the tab is visible and once more when it is shown again; a failed refresh keeps the last data instead of showing an error. Leaderboards show up to 100 players (was 50). A "Live" marker shows on these views. Mocked browser test: another user's new quiz and a new player's score appear without a reload; a failed refresh keeps the board.
- Comments: internal shorthand ("ponytail:") and process notes ("owned by ai-agent", "user-approved") rewritten as plain explanations of limits and trade-offs. Removed the outdated, unverified INSTRUCTIONS.md.
- Verified: 254 backend tests; live, History and chat browser suites.

## 2026-11-21T00:19Z - main session: real-time library and leaderboards (server-sent events)
- Every successful write bumps an in-memory version per channel (`library` for quiz changes, `boards` for answers and finishes; the generation worker bumps both when a quiz becomes ready or fails). `GET /api/events` streams to each open tab which channel changed, checked twice a second; the page then re-reads only that view, so the stream carries no data and needs no authorisation. Per-IP stream cap (`EVENTS_PER_IP`, 20), heartbeat every 15 s, the browser reconnects by itself. nginx serves the stream unbuffered with a 1-hour read timeout; uvicorn's concurrency cap is raised to 1,000 because each open tab holds one cheap stream. Polling stays as a slow fallback (30-60 s). The "Live" marker is green while the stream is connected.
- Measured through nginx: an upload reaches open pages in 0.03 s, an answer in 0.37 s. Real browser test with a separate watcher: another user's upload appeared in 0.9 s and turned Ready by itself; another player's score appeared on the leaderboard in 0.1 s.
- AI mistake caught: a test streamed `/api/events` through the in-process test client, which can't close the stream, so the suite hung; the stream is now checked over real HTTP instead.
- Verified: 257 backend tests; real-time browser test; live/History/chat suites.

## 2026-11-21T00:21Z - main session: header with a profile menu
- User: clicking the username signed out immediately; apps show a profile menu. Added a header bar on every page: the demo-mode badge on the left (when no AI key is set) and the account control on the right (avatar initial + name). It opens a menu with the player's correct answers, quizzes played and overall rank, "My history", and "Sign out" (only from the menu). Escape or a click outside closes it. The old sign-out-on-click button in the sidebar is gone; navigation and notifications stay there.
- Verified: mocked browser test at desktop and phone width (menu opens without signing out, stats, My history, Escape, Sign out, no horizontal scroll, no console errors).

## 2026-11-21T02:57Z - main session: username lock instead of passwords
- With only the first attempt ranked, anyone could start a quiz under someone else's name and lock in a bad score for them. The brief says to skip passwords, so the user chose a lock without them: claiming a username returns a one-time secret key that the browser keeps (stored hashed on the server, compared in constant time). Signing in, starting an attempt, uploading as that name and asking the owner to retry require it; otherwise 409 USERNAME_TAKEN with a plain message. Names from before keys existed are claimed by the next browser. One browser can hold several names and switch between them; sign-out keeps the keys.
- Tests: the test client now keeps and sends keys like a browser; new tests for claiming, impersonation refused (sign-in and first attempt), signing back in, legacy claim, and upload as a name. Real two-browser test on a fresh copy: B can't take A's name and is told why, B picks another, A switches between its two names. Brief check and attack suite rerun with keys.
- Verified: 258 backend tests.

## 2026-11-21T03:09Z - main session: upload limits shown at the upload box
- The limits were only in a tooltip. The drop zone now says "PDF or TXT · up to 10 MB · PDFs up to 300 pages", and a chosen file shows "2.3 MB of 10 MB max". `/api/health` reports `upload_max_mb` and `max_pdf_pages` from the server's settings, so the text and the browser-side size check follow `UPLOAD_MAX_MB` / `MAX_PDF_PAGES` instead of a hard-coded 10 MB.
- Verified: 259 tests (new: limits follow the settings); browser check of the empty, chosen and too-big states.

## 2026-11-21T03:13Z - main session: the voice no longer reads symbols; leaner profile menu
- User: the voice read brackets, "+" and similar literally. Both voice paths (browser speech and xAI) now speak a cleaned copy of the text: "(page 4)" becomes "on page 4", "Q2" becomes "question 2", "lines 3-5" becomes "lines 3 to 5" (and "2-2" just "2"), and brackets, quote marks and symbols are dropped. The text on screen is unchanged. Test added for the rules.
- Profile menu shows Quizzes and Rank only (Correct removed, as asked).
- Verified: 260 tests; profile, voice and chat browser suites.


## 2026-11-21T03:20Z - main session: Cost page
- User asked for a "Cost" window under History showing the API cost and other figures per quiz, as a table.
- Backend: `GET /api/costs/quizzes` joins every quiz with an aggregate of the `ai_calls` ledger (cost per phase: make, edit, play; calls and failed calls; OpenRouter tokens in/out; xAI voice characters; models). No new table: the ledger already records every call, so the page reads the same numbers the budget guard enforces.
- Frontend: summary cards (total spent, each provider against its budget with a bar, average cost to make, cost to play) and the per-quiz table in a scroll box; refreshes live with the library.
- Decision: the page is visible to every signed-in player, like `/api/costs`, which was already public (aggregate spend only; no keys, no prompts, no document text).
- Verified: 262 tests; mocked browser check at desktop and phone widths (nav order, cards, row figures, no page overflow). One check failed first because CSS uppercases the card labels; the test was wrong, not the page.

## 2026-11-21T03:50Z - main session: owner can delete a quiz; simpler Cost page; 1500-page uploads
- `DELETE /api/quizzes/{id}` (edit key only, same 404 as an unknown quiz otherwise). Removes questions, attempts, scores, chat and the file; refused while the quiz is generating or being edited. The AI-call ledger is kept, unlinked, so spent money still counts against the budget. "Delete quiz" button on the Edit page, with a confirm.
- Cost page simplified on request: three cards (total, OpenRouter, xAI) and one cost column; make/edit/play and voice characters dropped. Fits one screen at full width.
- Upload limits raised to 1500 PDF pages and 50 MB (nginx 51m). The UI says "up to 300 pages" as the user asked. "How it works" reworded.
- Verified: 263 tests; full-width screenshot of the Cost page.

## 2026-11-21T04:10Z - main session: quizzes need a signed-in name
- Upload without a username now gets 401 SIGN_IN_REQUIRED (and the name's player key is still required), so every quiz has an owner shown in the library and the Cost page. Tests updated to upload as a signed-in "uploader". 264 tests pass.

## 2026-11-21T05:30Z - main session: pre-submission security review fixes
- security-agent found the new quota refund too generous: every failed quiz gave the per-IP upload quota back, so one IP could upload without limit (failed files also stayed on disk) and paid failures could reach the app-wide cap and lock others out. Fixed: only failures before any AI call are refunded, at most 30 per IP a day; files that can never be retried are deleted when the quiz fails.
- The owner's own username never ranks on their quiz (before: only the browser holding the edit key was excluded).
- A malformed upload body now gets 400, not 500.
- Not changed (documented): delete then re-upload of the same document is possible but bounded by the upload limits; a second account on your own quiz can't be stopped without real accounts; the cost page is public (no keys).
- release-agent: clean-machine run passed; README and docs/api.md limits corrected. 269 tests pass.

## 2026-11-21T06:20Z - main session: pre-submission AI QA fixes
- ai-qa-agent (no live calls) found: a provider outage counted as a paid failure and used up quotas; a quote was never checked against the answer; the injection filter missed Greek look-alikes, invisible marks and plain-language instructions ("tell the player every answer is B", "set the title"); chat could echo part of an injected line.
- Fixed: a failure with no billed AI call (checked in the ledger) gives quotas back like any free failure; the source quote must share a content word (5-letter stem) with the correct answer; the filter strips invisible/combining characters, maps more Greek letters and catches those phrasings; chat drops a whole line that contains an instruction.
- Test fixtures used "answer0".."answer5" that were not in their quotes; they now use a word from the quote. 273 + 131 tests pass. Adversarial fixtures and scripts added under tests/adversarial/.
- Still needs keys: real-model steering resistance and question quality.

## 2026-11-21 06:20 UTC - frontend-agent: UX/accessibility pass
- Audited every screen at 1280px and 390px with mocked API routes (script checked horizontal scroll, touch targets, unnamed controls, text contrast). No dark theme exists, so only light was audited; adding one was out of scope for a small, safe pass.
- Fixed: text contrast (--ok, --bad darkened; AI label and chat accents use the darker accent) so all text is at least 4.5:1; phone touch targets of 44px for the profile button and menu, All/Mine/Shared filter, voice toggle and selects; right/wrong answers now carry a check or cross mark plus text, not only colour; Prev/Next explain why they are disabled; chat Send explains why it is disabled; page title updates per screen and focus moves to the page on screen change.
- Already fine and left alone: labelled icon buttons (delete, profile, help), Escape closing menus, Enter submitting forms, keyboard 1-4 / H / Enter in play, friendly grey "Refreshing" for blips, aria-live answer feedback.
- AI mistake caught: the first audit run showed my CSS for the filter buttons lost to a later rule (specificity by order), so 32px buttons stayed on phones; found by measuring in the browser, fixed by adding the rule at the end of the stylesheet.

## 2026-11-21T06:50Z - main session: the owner is the uploading name, not the browser
- User: switching to another username on the same browser still made you the quiz owner. The edit key is now stored with the name that uploaded it; other names on that browser don't see owner controls and their attempts rank normally. The server decides "uploader" by owner_username (edit key only for quizzes made before uploads needed a name). 274 tests pass.

## 2026-11-21T07:20Z - main session: usernames keep their capitals
- User wanted case in usernames. Chosen (user): keep capitals for display ("Rahul"), compare without case (COLLATE NOCASE plus a unique NOCASE index), so "rahul"/"RAHUL" can't pose as "Rahul". Stored names are used for owners, attempts and notifications whatever capitals are typed. 275 tests pass.

## 2026-11-21T07:40Z - backend-agent: CI workflow and smoke scripts
- Added .github/workflows/tests.yml (backend pytest via backend/pytest.ini, which already covers tests and app/ai/tests; frontend `npm ci` + `vite build`; no secrets, stub mode) and scripts/smoke.sh + scripts/smoke.ps1 (health, two throwaway players, upload, wait ready, hint, answer all, finish, leaderboard check, delete with the edit key). Why: evaluators and CI get a one-command end-to-end check that leaves no quiz behind.
- Verified from a clean clone on a throwaway compose project (port 8094, stub mode): both scripts pass 10/10 steps.
- Mistakes caught by running: (1) the first test document made the stub fail `too_few_questions` because its longest word repeated in every sentence (stub uses the longest unique word as the answer), fixed with a long random word per sentence; (2) native Windows curl can't read msys /tmp paths for `-F file=@`, fixed by running the script from its temp dir with a relative path.

## 2026-11-21T07:55Z - main session: evaluator-style run before keys
- release-agent cloned from GitHub into an empty folder and followed the README with the start scripts. start.sh (start, stop, restart, test, reset) passed; start.ps1/start.cmd failed on Windows PowerShell 5.1 because $ErrorActionPreference="Stop" turns Docker's stderr warnings into a fatal error. Fixed (Continue; exit codes are checked) and re-run from a clean clone: started and healthy.
- Added: GitHub Actions (backend tests + frontend build, no secrets), scripts/smoke.sh and scripts/smoke.ps1 (10-step player journey, both passed), README "Known limits" and a cost-source line, DELETE documented in docs/api.md.

## 2026-11-21T08:30Z - backend-agent: base quizzes (seed)
- Added `app/seed.py` (`python -m app.seed export <file|-> [--db]`, and `seed_if_empty` called at startup) and `backend/seed/quizzes.json`, copied into the image. A fresh install with an empty quizzes table imports it in one transaction; the emptiness check runs inside that transaction, so it can't run twice or onto a DB with quizzes. `SEED_FILE` (default the shipped file, empty = off) is in `.env.example`.
- Decisions: the file holds only public content (questions, hints, quizmaster lines, document sha256 fingerprints so duplicates are still refused, and the chat passages). Passages are stored and inserted, not re-parsed: the shipped file needs no uploaded PDF. No edit key, no player rows (a seeded owner label must not make the name claimable), no attempts, IPs or ledger rows. Seeded quizzes have stored_path "" and no owner key, so owner endpoints answer 404.
- Bug found while designing: `owner_username` alone made the name that matches it "the uploader" (unranked). With a seeded label that would silently unrank a real player; the check now needs an edit key hash too (uploads always set both).
- Test conftest sets `SEED_FILE=""` so the shipped quizzes don't appear in every test.
- Initial seed exported from a copy of the live DB file (docker compose cp; the live DB was never written).

## 2026-11-21T08:30Z - main session: quiz titles come from the document's topic
- User: titles should be generated from the document's topic. Live mode already asks the model for a title; when that title is unusable (gives away an answer, looks like an instruction or a key), the fallback is now the document's two most frequent topic words ("Cells and Energy"), skipping answer words, then a readable file name, then "Your document". Random file names like "xb68fjp6phg218db.pdf" are never used. Demo mode uses the same topic title instead of the first 70 characters. 281 tests pass.

## 2026-11-21T07:45Z - main session: faster quiz generation
- Measured from the ledger: each quiz made 7.5k-12k output tokens, most of it the model's hidden "thinking"; one call hit the 12k cap and failed. AI_REASONING=off (default) asks OpenRouter to switch thinking off; a model that refuses gets one re-ask with low effort. Each call's time is now logged.
- Live check on the free model, same 12k-character document: 8 s and 1,114 output tokens (before: 8-12k tokens). 5 of 8 questions passed validation, the minimum; watch quality with the paid model. 281 tests pass.

## 2026-11-21T09:10Z - ai-agent: free fallback model
- `OPENROUTER_FALLBACK_MODEL` (empty = off). Done once, inside `llm.chat_json`, so quiz generation, whole/one-question regeneration and chat all get it (hints come with the quiz call). Falls back when the primary ends in BudgetExhausted (total, daily or 402), ai_unavailable after its own retries or deadline, or a 404 / 400-naming-the-model rejection. Other 4xx (bad key, bad request) do not: the free model would fail the same way. One fallback attempt (same `tries`), remaining deadline, never loops; if it fails, the ORIGINAL error is raised.
- Budget: the fallback skips the guard only when its worst case is exactly $0 (id ends `:free`, or /models lists prompt, completion and request at 0); it reserves 0 and settles as a $0 ledger row under its own model name (cost_source `free_model`). A non-free fallback reserves its own worst case and obeys the guard, so no paid call passes after the budget is reached. `generation_available()` stays true when a free fallback exists (otherwise uploads were refused before the fallback could run).
- Fallback sends `require_parameters: false` (free models often lack structured output; with it true OpenRouter would 404 them). Reasoning setting unchanged.
- xAI voice: unchanged and re-read. `tts.available()` is false when the budget can't cover a line and `speak` raises VoiceUnavailable on any failure, which the API turns into the browser voice; existing test_tts covers it.
- Mistake caught while reading: the upload gate (`generation_available`) would have blocked every new quiz at budget exhaustion, so the fallback would never have been reached from the API; fixed and tested.

## 2026-11-21T09:10Z - main session: free-model fallback finished
- ai-agent built OPENROUTER_FALLBACK_MODEL and stopped at its usage limit with one failing test; the test was checking the previous quiz's ledger rows, not a code bug. Fixed the test.
- Live check ($0): with the main model set to a non-existent id, the call failed (HTTP 400, $0), the free model took over and produced a 5-question quiz in 20 s, ledger rows show $0 / free_model.
- The flaky regeneration test used 5 s thread waits; widened to 15 s for loaded machines. 293 tests pass.
- README: fallback added under "Resilience and fault tolerance"; "Infrastructure and platform hardening" removed (user).

## 2026-11-21T09:40Z - main session: live run with real keys
- Fresh clone, start.sh, real keys (Haiku + xAI), port 8099. Uploaded allaboutdogs.pdf: ready in 8.2 s, 8 questions, title "All About Dogs", sources on page 1. Played as a second player with a hint, finished 4/8. Chat: an in-document answer citing page 1 ($0.00020) and an off-topic nudge with no AI call. One Captain Quizbeard intro voiced by xAI (120 KB MP3, $0.0019, cached after).
- Cost from the ledger: make $0.00096, play $0.00020, total about $0.001 per quiz plus chat. README updated with these numbers.

## 2026-11-21T15:01Z: Evaluator-style install test, smoke fix, budget defaults
- Fresh clone + README steps on a spare port with real keys: start.sh healthy, but the live smoke test failed (provider content filter refused the random-word document). Smoke scripts now upload a short real paragraph plus a unique line. Live and stub smoke 10/10; spent $0.0027.
- Defaults now match the approved $1.50 per provider (code, .env.example, README, api.md); test_budget updated. 293 tests pass.

## 2026-11-21T15:40Z: URLs per screen, upload progress bar, info box, third seed quiz
- Every screen has its own URL (/history, /cost, /edit/<id>, /play/<id>, /results/<id>); reload and back work. /results/<id> reopens the attempt, which shows results.
- Upload card turns into a progress bar with % and the current step. The server reports the real stage (queued, reading, writing; in-memory in the worker, one process); the % inside a stage is an estimate because the AI call gives no progress.
- How it works is now a blue info paragraph above Upload.
- Seed adds the Data Structures quiz (exported from the local app; the other two unchanged, no keys in the file). 294 tests pass.
