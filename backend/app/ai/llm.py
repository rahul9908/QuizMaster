"""OpenRouter client (httpx). Every HTTP attempt: reserve worst case -> call -> settle to the
cost reported in the response's `usage.cost`. Retries (max 2) only on 429, 5xx, timeout."""
import json
import logging
import os
import threading
import time

import httpx

from . import budget
from .models import BudgetExhausted, QuizGenerationError

BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
# Fallback USD per 1M tokens (in, out) if /models pricing can't be fetched. Haiku 5.5 list price 2026-11.
_FALLBACK_PRICE = ("0.10", "0.50")
TRANSPORT: httpx.BaseTransport | None = None  # tests inject httpx.MockTransport; never real network in tests
_price_cache: dict = {}
_lock = threading.Lock()
log = logging.getLogger(__name__)


def api_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def model() -> str:
    return os.environ.get("OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL


def fallback_model() -> str:
    """Free (or other) model tried once when the primary can't be used. Empty = no fallback."""
    return os.environ.get("OPENROUTER_FALLBACK_MODEL", "").strip()


_zero: dict = {}  # model id -> (listed at $0, fetched at)


def is_free(m: str, fetch: bool = True) -> bool:
    """True only when a call to `m` can cost exactly $0: id ends with ':free', or OpenRouter's model list
    prices prompt, completion and request at 0. Unknown = not free (it then obeys the budget)."""
    if m.endswith(":free"):
        return True
    with _lock:
        hit = _zero.get(m)
    if hit and time.time() - hit[1] < 3600:
        return hit[0]
    if not fetch:
        return False
    try:
        with _client() as c:
            r = c.get("/models", timeout=15)
        r.raise_for_status()
        for item in r.json().get("data", []):
            if item.get("id") == m:
                p = item.get("pricing") or {}
                z = all(p.get(k) is not None and float(p[k]) == 0 for k in ("prompt", "completion")) \
                    and float(p.get("request") or 0) == 0
                with _lock:
                    _zero[m] = (z, time.time())
                return z
    except Exception:
        pass
    return False


def _client(limit: float | None = None) -> httpx.Client:
    t = float(os.environ.get("OPENROUTER_TIMEOUT_S", "60"))
    if limit is not None:
        t = max(1.0, min(t, limit))
    return httpx.Client(base_url=BASE_URL, transport=TRANSPORT, timeout=httpx.Timeout(t, connect=min(10.0, t)))


def _auth() -> dict:
    return {"Authorization": f"Bearer {api_key()}"}


def pricing(fetch: bool = True, m: str | None = None) -> tuple[float, float, float]:
    """(usd per input token, usd per output token, usd per request) for the configured model (or `m`).
    From OpenRouter /models (cached 1h), else config fallback."""
    m = m or model()
    with _lock:
        hit = _price_cache.get(m)
    if hit and time.time() - hit[1] < 3600:
        return hit[0]
    if fetch:
        try:
            with _client() as c:
                r = c.get("/models", timeout=15)
            r.raise_for_status()
            for item in r.json().get("data", []):
                if item.get("id") == m:
                    p = item.get("pricing") or {}
                    val = (float(p.get("prompt") or 0), float(p.get("completion") or 0), float(p.get("request") or 0))
                    if val[0] > 0 or val[1] > 0:
                        with _lock:
                            _price_cache[m] = (val, time.time())
                        return val
        except Exception:
            pass
    pin = float(os.environ.get("OPENROUTER_PRICE_IN_PER_M", _FALLBACK_PRICE[0])) / 1e6
    pout = float(os.environ.get("OPENROUTER_PRICE_OUT_PER_M", _FALLBACK_PRICE[1])) / 1e6
    return (pin, pout, 0.0)


def worst_case(prompt_chars: int, max_tokens: int, fetch: bool = True, m: str | None = None) -> float:
    pin, pout, preq = pricing(fetch, m)
    est_in = prompt_chars // 3 + 300  # conservative: real tokenizers average ~4 chars/token
    return est_in * pin + max_tokens * pout + preq


def refresh_key_limit() -> None:
    """Store the key's provider-reported remaining credit (None = unlimited / unknown)."""
    try:
        with _client() as c:
            r = c.get("/key", headers=_auth(), timeout=15)
        r.raise_for_status()
        d = r.json().get("data") or {}
    except Exception:
        return  # keep the previous value; local budget still applies
    eb = d.get("effective_budget") or {}
    rem = eb.get("remaining_usd")
    if rem is None:
        rem = d.get("limit_remaining")
    budget.set_provider_remaining("openrouter", None if rem is None else float(rem))


def maybe_refresh_key_limit() -> None:
    if time.time() - budget.provider_fetched_at("openrouter") > float(os.environ.get("AI_KEY_REFRESH_S", "300")):
        refresh_key_limit()


def _actual_cost(usage: dict, worst: float, m: str | None = None) -> tuple[float, str]:
    """Provider-reported cost; else tokens x pricing; else the reserved worst case."""
    if usage.get("cost") is not None:
        return float(usage["cost"]), "provider"
    tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    if tin or tout:
        pin, pout, preq = pricing(fetch=False, m=m)
        return tin * pin + tout * pout + preq, "token_estimate"
    return worst, "reserved_estimate"


def _reasoning() -> dict:
    """Hidden "thinking" tokens are most of a reasoning model's output and most of the wait (a quiz reply is ~3k
    tokens; with thinking it was 8-12k). AI_REASONING=off (default) turns it off where the model allows it;
    low/medium/high keep it, never returned to us."""
    v = os.environ.get("AI_REASONING", "off").strip().lower()
    return {"enabled": False} if v in ("off", "none", "0", "") else {"effort": v, "exclude": True}


def chat_json(quiz_id: str, messages: list[dict], schema: dict, max_tokens: int, phase: str = "make",
              deadline: float | None = None, tries: int = 3, play_share: float | None = None,
              plain_key: str | None = None):
    """Returns the parsed JSON object from the model, or None if the reply wasn't valid JSON.
    `deadline` is a time.monotonic() value; no attempt starts or runs past it. `tries` = most HTTP attempts.
    `play_share`: cap on today's openrouter 'play' spend as a share of the budget (checked with the reservation).
    `plain_key`: if the model answers in plain text instead of JSON, return {plain_key: text}.
    If the primary model can't be used (budget, provider down, model unavailable) and OPENROUTER_FALLBACK_MODEL
    is set, that model is tried ONCE with the remaining deadline; if it fails too, the original error is raised.
    Raises BudgetExhausted or QuizGenerationError('ai_unavailable')."""
    args = (quiz_id, messages, schema, max_tokens, phase, deadline, tries, play_share, plain_key)
    try:
        return _chat_json(model(), *args)
    except QuizGenerationError as first:
        fb = fallback_model()
        if not fb or fb == model() or getattr(first, "no_fallback", False):
            raise
        log.warning("openrouter: %s failed (%s); trying fallback model %s", model(), first.failure_code, fb)
        try:
            return _chat_json(fb, *args, fallback=True)
        except QuizGenerationError as second:
            log.warning("openrouter fallback %s failed too: %s", fb, second.failure_code)
            raise first from second


def _chat_json(m: str, quiz_id, messages, schema, max_tokens, phase, deadline, tries, play_share, plain_key,
               fallback: bool = False):
    # The fallback skips the budget only when it can cost exactly $0; otherwise it obeys the guard like any call.
    free = fallback and is_free(m)
    body = {
        "model": m,
        "messages": messages,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_schema", "json_schema": {"name": "quiz", "strict": True, "schema": schema}},
        # a fallback model may not support structured output: let OpenRouter drop what it can't honour
        "provider": {"require_parameters": not fallback},
        "reasoning": _reasoning(),
    }
    maybe_refresh_key_limit()
    worst = 0.0 if free else worst_case(sum(len(x["content"]) for x in messages), max_tokens, m=m)
    backoff = float(os.environ.get("AI_RETRY_BACKOFF_S", "1.0"))
    for attempt in range(max(1, tries)):
        if attempt:
            time.sleep(backoff * 2 ** (attempt - 1))
        left = None if deadline is None else deadline - time.monotonic()
        if left is not None and left < 2:
            raise QuizGenerationError("ai_unavailable", "The AI provider took too long. Try again later.")
        rid = budget.reserve("openrouter", quiz_id, phase, m, worst, play_share, free=free)
        settled = False
        try:
            try:
                started = time.monotonic()
                with _client(left) as c:
                    r = c.post("/chat/completions", json=body, headers=_auth())
                if r.status_code == 400 and body["reasoning"].get("enabled") is False:
                    # This model can't switch thinking off: ask again with the lightest setting (refused = $0).
                    body["reasoning"] = {"effort": "low", "exclude": True}
                    with _client(left) as c:
                        r = c.post("/chat/completions", json=body, headers=_auth())
                log.info("openrouter %s: HTTP %s in %.1fs", phase, r.status_code, time.monotonic() - started)
            except (httpx.ConnectError, httpx.ConnectTimeout):  # never reached the provider: $0, retry
                budget.settle(rid, tokens_in=0, tokens_out=0, cost=0.0, cost_source="none", status="network_error")
                settled = True
                continue
            except httpx.TimeoutException:
                # Unknown whether the provider billed it: book the worst case (errs toward stopping early).
                budget.settle(rid, tokens_in=0, tokens_out=0, cost=worst, cost_source="reserved_estimate",
                              status="timeout")
                settled = True
                continue
            except httpx.TransportError:  # failed after sending: may have been billed
                budget.settle(rid, tokens_in=0, tokens_out=0, cost=worst, cost_source="reserved_estimate",
                              status="network_error")
                settled = True
                raise QuizGenerationError("ai_unavailable", "The AI provider could not be reached.")
            try:
                data = r.json()
            except ValueError:
                data = {}
            usage = (data.get("usage") if isinstance(data, dict) else None) or {}
            # A 4xx (incl. 429) without usage was refused before running: book 0. Anything else
            # without a reported cost may have been billed.
            if usage or r.status_code == 200 or r.status_code >= 500:
                cost, src = (0.0, "free_model") if free else _actual_cost(usage, worst, m)
            else:
                cost, src = 0.0, "none"
            budget.settle(rid, tokens_in=int(usage.get("prompt_tokens") or 0),
                          tokens_out=int(usage.get("completion_tokens") or 0),
                          cost=cost, cost_source=src,
                          status="ok" if r.status_code == 200 else f"http_{r.status_code}")
            settled = True
            if r.status_code == 402:
                budget.set_provider_remaining("openrouter", 0.0)
                raise BudgetExhausted("openrouter", "The OpenRouter key has no credit left.")
            if r.status_code == 429 or r.status_code >= 500:
                continue
            if r.status_code != 200:
                err = QuizGenerationError("ai_unavailable", "The AI provider rejected the request.")
                # only "this model isn't available" (404, or 400 naming the model) is worth a fallback
                err.no_fallback = not (r.status_code == 404 or (r.status_code == 400 and "model" in r.text.lower()))
                raise err
            choices = data.get("choices") or []
            if not choices:
                continue  # 200 with an error body = upstream failure; treat like 5xx
            content = (choices[0].get("message") or {}).get("content")
            obj = _parse_json(content)
            if obj is None and plain_key and isinstance(content, str) and content.strip():
                return {plain_key: content.strip()}
            if obj is None:
                log.warning("model returned no usable content (finish_reason=%s, completion_tokens=%s)",
                            choices[0].get("finish_reason"), usage.get("completion_tokens"))
            return obj
        finally:
            if not settled:  # unexpected exception: release the hold, record nothing billed
                budget.settle(rid, tokens_in=0, tokens_out=0, cost=0.0, cost_source="none", status="client_error")
    raise QuizGenerationError("ai_unavailable", "The AI provider is not responding. Try again later.")


def _parse_json(content):
    if not isinstance(content, str):
        return None
    s = content.strip()
    if s.startswith("```"):
        s = s.strip("`")
        s = s[s.find("{"):] if "{" in s else s
    try:
        obj = json.loads(s)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None
