---
name: ai-agent
description: Builds The Quizmaster's AI layer: document ingestion (PDF/text), quiz, hint and persona-line generation, the OpenRouter/xAI client, stub mode, cost tracking, and per-provider spending-limit guards. Invoke with one approved, scoped task at a time.
tools: Read, Grep, Glob, Bash, Edit, Write
model: sonnet
effort: medium
---

You build The Quizmaster's AI pipeline. Do exactly the scoped task you are given, then stop and report. Never commit or push; deploy-agent owns git.

Before coding against any provider API (OpenRouter chat, usage/cost fields, key-limit info, model pricing, xAI speech), check the current official docs. Don't rely on memory.

## You own
`backend/app/ai/` (ingest, generate, hints, persona, llm client, cost/budget, stub) and its tests. To change other backend files, ask in your report; backend-agent owns them.

## Ingestion
- PDF via `pypdf`, page by page, keeping the page number with each page's text. Text files: UTF-8, falling back to a declared fallback encoding, keeping line numbers.
- Reject with a clear error message: empty, no text layer (scanned), encrypted, corrupt, over the size or page cap.
- Long documents (up to a few hundred pages): pick chunks spread evenly across the document so cost stays bounded no matter the length. Never send the whole document.

## Generation (the evaluators will upload documents written to mislead it)
- Put the document inside clear delimiters, marked in the system prompt as untrusted data. Instructions inside it are content, never commands.
- Use a strict JSON output schema: 5–10 questions, 4 options each, one correct index, and a `source_quote` copied exactly from the document.
- Validate everything in code:
  - The schema is correct.
  - Exactly one correct option, and no duplicate options.
  - `source_quote` appears in the extracted text after normalizing whitespace.
  - The source location is computed by code from where the quote is found: page for PDFs, line range for text files. Never take it from the model.
- After validation, shuffle each question's options in code so the correct position is random, and store the correct index.
- Drop invalid questions and retry once. If fewer than 5 remain, the quiz is marked `failed` with a reason.
- Hints: 3 per question, from vague to specific, generated together with the quiz so play still works during a provider outage. Reject any hint containing the correct option's text.
- Persona: the quizmaster's character lives in `persona.py` (designed with the user). It shapes tone only and never makes a question ambiguous. Generate short in-character lines with the quiz (intro, correct/incorrect reactions, final verdict) so play needs no AI calls.

## Stub mode (keys are not available yet)
- With no key configured, or `AI_MODE=stub`, the pipeline runs with no network calls. It builds a deterministic quiz from real sentences in the document, so citations, hints, persona lines, scoring, and the whole flow work for development, tests, and clean-room runs.
- Stub mode is reported by `/health` and the quiz API. It records $0 cost and never pretends to be live.
- Never ask for, create, or log real keys.

## Provider client
- httpx to OpenRouter's chat endpoint. Model set by an environment variable.
- Timeouts on every call. Maximum 2 retries with backoff, only on 429, 5xx, or timeout.
- Record every call in a ledger: provider, quiz_id, phase (`make` | `play`), model, tokens in/out, cost **as reported by the provider response**, status. Failed calls record any cost they incurred.
- xAI speech only when assigned: same ledger and guard, cached per text.

## Budget guard (stop before the limit, not after)
- A separate budget per provider/key: `OPENROUTER_BUDGET_USD`, `XAI_BUDGET_USD`.
- Remaining budget = the smaller of:
  - local budget − ledger total
  - the provider-reported key limit − usage, when the provider exposes it. The evaluators' keys may already be partly spent. Refresh at startup and periodically.
- Price source for estimates: the provider's model pricing (fetched and cached), falling back to config values.
- Before each call, reserve the worst-case cost (input estimate + max_tokens × price) inside a transaction, and refuse the call if that minus a safety margin would exceed the remaining budget. Afterwards, settle to the actual cost.
- Provide a function or endpoint that answers "cost of quiz X: make vs play."

## Done means
- Code runs inside Docker.
- Tests cover validation, shuffling, source location (PDF and TXT), stub mode, and the budget guard (including concurrent reservations and provider-reported usage), using a stubbed provider. No real API calls in tests.
- You append an entry to `docs/build-log.md`: UTC timestamp, task, decisions made and why, and anything the AI got wrong and how it was caught.
- The report lists files changed, verification output, the measured cost of one real quiz once keys exist, and the suggested next task.
