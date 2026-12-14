# Architectural & Design Decisions

## What I Built

I built a minimal, production-oriented HTTP LLM gateway in Python (FastAPI + SQLAlchemy + PostgreSQL) that sits in front of Groq's chat completions API. Callers authenticate with gateway-issued virtual keys (`vk_live_...`, stored only as SHA-256 hashes), while the real `GROQ_API_KEY` remains strictly server-side in environment variables. Every request passes through atomic per-key USD budget reservation before hitting Groq, retries transient failures once before falling back to a faster/cheaper Groq model (`openai/gpt-oss-20b`), and synchronously records token usage and USD spend to PostgreSQL.

---

## Moving Parts & Request Lifecycle

```text
Caller
  │  POST /v1/chat/completions
  │  Authorization: Bearer vk_live_...
  ▼
Gateway (FastAPI)
  ├─ 1. Validate schema (reject stream=true, unknown models, > max_tokens_cap)
  ├─ 2. Hash Bearer token (SHA-256)
  ├─ 3. DB Transaction 1 (SELECT ... FOR UPDATE on virtual_keys)
  │       ├─ Invalid/inactive key ──────────────────────► 401 / 403
  │       ├─ budget - spent - reserved <= 0 ────────────► 402 budget_exceeded (blocked)
  │       └─ Reserve min(available, max_estimated_cost) ► Commit reservation
  ▼
Groq Provider Client (httpx.AsyncClient, 15s timeout)
  ├─ 4. Call requested model (openai/gpt-oss-120b)
  │       ├─ 400/401/403/404 ───────────────────────────► Fail fast (release reserve)
  │       └─ 429/5xx/timeout ─► Retry once ─► Fallback (openai/gpt-oss-20b)
  ▼
DB Transaction 2 (Synchronous Settlement)
  ├─ 5. Release reserved_usd, add actual USD cost (from served model pricing)
  ├─ 6. Insert row into usage_logs (tokens_in, tokens_out, cost, latency, fallback_used)
  ▼
Response (200 OpenAI-compatible JSON + X-Gateway-* spend/model headers)
```

---

## Key Decisions (Options, Choice, Tradeoffs)

### 1. Non-Streaming vs. Streaming
* **Options considered:** SSE streaming pass-through vs. non-streaming request/response.
* **Picked:** **Non-streaming only** (`stream: true` explicitly returns `400`).
* **Tradeoff accepted:** Higher time-to-first-byte (TTFB) for long completions. In exchange, we get exact `prompt_tokens` and `completion_tokens` from Groq before settling the response, and we can cleanly retry or fall back to a secondary model without corrupting a half-flushed SSE stream.

### 2. Budgeting in USD Cost vs. Requests or Raw Tokens
* **Options considered:** Request count cap, raw token cap, or USD cap computed from a server-side pricing table.
* **Picked:** **USD cap** (`budget_usd`, `spent_usd`, `reserved_usd` stored as `Numeric(14, 8)`), calculated from Groq's per-1M input/output token prices (`openai/gpt-oss-120b` at `$0.33/$0.71` vs `openai/gpt-oss-20b` at `$0.17/$0.36`, plus `qwen/qwen3.8-27b` at `$0.80/$4.00`).
* **Tradeoff accepted:** Pricing is hardcoded in `app/pricing.py` and must be updated if Groq changes prices or we add models; however, USD captures the 2x–10x cost differences across models, which raw request or token counts miss.

### 3. Synchronous Usage Logging vs. Async Queue
* **Options considered:** Fire-and-forget background task / queue vs. synchronous DB commit before returning the response.
* **Picked:** **Synchronous settlement** in the request path.
* **Tradeoff accepted:** Adds ~5–20ms of DB round-trip latency per request, in exchange for strong budget accuracy: a caller's spend is guaranteed to be durable and reflected immediately on the next request or `GET /usage` call without lost logs on process crash.

### 4. Minimal OpenAI-Compatible Schema vs. Custom Schema
* **Options considered:** Custom `{ "prompt": "..." }` endpoint vs. full OpenAI API surface vs. OpenAI-compatible subset.
* **Picked:** **OpenAI-compatible subset** (`POST /v1/chat/completions` accepting `model`, `messages`, `temperature`, `max_tokens`, `stream`).
* **Tradeoff accepted:** Tools/functions, vision inputs, and multi-choice (`n > 1`) are intentionally ignored/omitted; in return, standard `curl` payloads and OpenAI SDKs work out of the box, and `X-Gateway-*` headers report model/cost/fallback metadata without breaking the response schema.

### 5. PostgreSQL vs. SQLite
* **Options considered:** Embedded SQLite vs. managed PostgreSQL (Render Postgres).
* **Picked:** **PostgreSQL** in production (with SQLite supported for local dev and fast `pytest` runs).
* **Tradeoff accepted:** Requires provisioning a Postgres instance alongside the web service. On Render's free web tier, local disk is ephemeral and resets on redeploy/spin-down—SQLite would wipe keys and spend logs on every restart, whereas Postgres preserves state and provides native row-level locks (`SELECT ... FOR UPDATE`).

---

## First-Principles Question: Why Enforce Budgets at the Gateway Instead of Trusting Callers?

1. **Blast-radius & untrusted callers:** Callers (frontend apps, scripts, internal prototypes, or compromised client keys) are outside the trust boundary. If callers self-report usage or enforce their own limits, a single bug (an infinite retry loop), a malicious user modifying client code, or a leaked client token will silently drain the shared provider account.
2. **Credential isolation:** Only the gateway holds the raw `GROQ_API_KEY`. The provider itself has no concept of your internal teams/users (`vk_live_...`), only one global account/org limit—so per-key attribution and hard shutoffs *must* happen at the single chokepoint that holds the real credential.
3. **Authoritative metering:** Token usage is only trustworthy when read directly from the provider's response inside a server callers cannot tamper with.

---

## Concurrency: What Happens When Two Requests Hit a Near-Exhausted Key Simultaneously?

I **explicitly handled** this using a two-phase **Reserve -> Settle** flow:

1. **Reserve phase (`app/budget.py:reserve_budget`):** Before calling Groq, the gateway opens a short DB transaction and acquires a row lock on the key (`SELECT ... FOR UPDATE` in PostgreSQL; `BEGIN IMMEDIATE` in SQLite). It checks `available = budget_usd - spent_usd - reserved_usd`. If `available <= 0`, it immediately rejects with `402 budget_exceeded`. Otherwise it adds `min(available, estimated_max_cost)` to `reserved_usd` and commits *before* the slow network call to Groq (so DB locks are never held across 1–15s LLM calls).
2. **Settle phase (`app/budget.py:settle_budget_and_log`):** Once Groq responds (or fails), a second short locked transaction subtracts the reservation from `reserved_usd`, adds `actual_cost_usd` to `spent_usd`, and writes the `usage_logs` row.

This guarantees that two concurrent requests racing on a key with a tiny remaining balance serialize on the DB lock: the first reserves the remaining balance and proceeds, while the second sees `available == 0` and receives `402` (verified in `tests/test_budget.py::test_concurrent_requests_on_near_exhausted_key_do_not_double_spend`).

---

## Fallback Policy and Why

* **Timeout:** `15.0s` per upstream request (`UPSTREAM_TIMEOUT_SECONDS`), preventing slow provider stalls from exhausting web workers.
* **Transient failures (`429`, `500`, `502`, `503`, `504`, network errors, timeouts):** Retry **once** on the requested model after a short `0.25s` backoff (handles brief Groq rate-limit blips without hammering an overloaded upstream). If the retry also fails and `requested_model != fallback_model`, fall back **once** to `openai/gpt-oss-20b` (smaller, faster, half the token cost) and bill at `20b` pricing.
* **Client errors (`400`, `401`, `403`, `404`):** Fail fast immediately—retrying a malformed prompt wastes time and money.
* **Total failure:** Return sanitized `503 upstream_unavailable` and release `reserved_usd` (`cost_usd = 0`) so failed requests never consume caller budget.

---

## What I Deliberately Did NOT Build (and Why)

* **Frontend UI:** Explicitly out of scope; `GET /usage` and `GET /admin/keys` provide clean JSON inspection.
* **Streaming (SSE):** Cut so token metering and model fallback remain simple and atomic.
* **Multi-provider routing (Gemini/OpenRouter) & Semantic Caching:** Kept the core single-provider (Groq) with model-tier fallback so every component is well-tested and deployable within a weekend budget rather than half-finished.
* **Tests Decision:** I **did** write focused automated tests (`pytest` with `httpx.MockTransport` covering auth, budget blocking, concurrency, fallback, and usage endpoints) because silent regressions in budget math or error cleanup defeat the core purpose of a gateway.

---

## The Decision I'm Least Confident About (Both Sides)

**Allowing a final request when `0 < available < estimated_max_cost` (reserving `min(available, estimated_max_cost)`).**

* **Argument for doing it (what I chose):** Because `estimated_max_cost` assumes worst-case `max_tokens` output (default `512`), a key with `$0.0003` left would still be able to answer a short prompt costing `$0.00003`. Strictly requiring `available >= estimated_max_cost` would falsely block keys with usable remaining balance unless callers manually tune `max_tokens` down on every request.
* **Argument against it (the risk):** A key with `$0.0001` remaining could issue one final `max_tokens=2048` request on `openai/gpt-oss-120b`, costing `~$0.0015` and slightly overshooting the budget on that single final call before being blocked on the next request.
* **Mitigation:** `MAX_TOKENS_CAP=2048` bounds the maximum possible single-request overshoot to a fraction of a cent, and a cleaner future fix would dynamically clamp `effective_max_tokens` to fit within `available`.

---

## Where It Breaks, and What I'd Do With One More Week

1. **Orphaned reservations on hard process crash (`SIGKILL`):** If the server is killed mid-request while waiting on Groq, `reserved_usd` stays locked until cleared manually. *Next week:* store individual reservations in a `budget_reservations` table with a `expires_at` TTL so stale reservations auto-expire.
2. **Hardcoded pricing table & single upstream provider:** Adding new models or surviving a full Groq outage requires a code/config deploy. *Next week:* add a secondary provider adapter (e.g., Google Gemini) behind a circuit breaker and load model pricing from config/DB.
3. **High-QPS database contention:** Synchronous Postgres row locks per key work well at team scale, but hot shared keys under thousands of RPS would contend on row updates. *Next week:* move pre-flight rate/budget checks to atomic Redis Lua scripts with periodic Postgres reconciliation.
4. **No per-minute rate limiting (RPM/TPM):** Only total USD spend is capped today; a caller with a `$10` budget could still burst Groq's RPM limit. *Next week:* add sliding-window RPM/TPM limits per virtual key.
