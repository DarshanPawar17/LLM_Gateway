# Minimal LLM Gateway

A lightweight production-ready HTTP LLM gateway sitting in front of **Groq**, adding **virtual API keys**, **atomic per-key USD budget enforcement**, **synchronous usage/spend logging**, and **retry + secondary-model fallback**.

## Architecture Overview

* `POST /v1/chat/completions` — Authenticates caller via `Authorization: Bearer <virtual_key>`, reserves budget atomically, proxies to Groq (`openai/gpt-oss-120b` with retry + fallback to `openai/gpt-oss-20b`), settles actual USD spend, and logs usage.
* `GET /usage` — Answers `"how much has key X spent?"` (caller passes `Authorization: Bearer <virtual_key>`, or admin passes `X-Admin-Key` + `?key=<key_id|raw_key|prefix>`).
* `POST /admin/keys` & `GET /admin/keys` — Protected by `X-Admin-Key`; creates virtual keys (storing only SHA-256 hashes) and lists budgets/spend.
* `GET /health` — Verifies service liveness and database connectivity.

---

## Local Setup

1. **Create and activate a virtual environment**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # macOS/Linux:
   source .venv/bin/activate
   ```

2. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables**
   Copy `.env.example` to `.env` and fill in your own secrets (**never commit `.env`**):
   ```bash
   cp .env.example .env
   ```
   Required variables:
   * `GROQ_API_KEY`: Your Groq API key (`gsk_...`).
   * `ADMIN_API_KEY`: A strong random secret you choose for admin endpoints.
   * `DATABASE_URL`: PostgreSQL URL in prod (`postgresql+psycopg://...`) or `sqlite:///./gateway.db` locally.

4. **Run the server**
   ```bash
   uvicorn app.main:app --reload --port 8000
   ```

5. **Run automated tests**
   ```bash
   pytest -v
   ```

---

## Example Usage (`curl`)

Set your base URL (`http://localhost:8000` locally or your Render URL `https://your-app.onrender.com`):

### 1. Create a virtual key (Admin)
```bash
curl -X POST "$BASE_URL/admin/keys" \
  -H "Content-Type: application/json" \
  -H "X-Admin-Key: $ADMIN_API_KEY" \
  -d '{"name": "demo-client", "budget_usd": 0.05}'
```
Save the returned `api_key` (`vk_live_...`). It is shown **only once**.

### 2. Send a chat completion through the gateway
```bash
curl -X POST "$BASE_URL/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $VIRTUAL_KEY" \
  -d '{
    "model": "openai/gpt-oss-120b",
    "messages": [{"role": "user", "content": "Explain rate limiting in 2 sentences."}],
    "max_tokens": 256
  }'
```

### 3. Check spend for a key
As the caller:
```bash
curl "$BASE_URL/usage" \
  -H "Authorization: Bearer $VIRTUAL_KEY"
```
Or as admin (`?key=` accepts key UUID, raw key, or prefix):
```bash
curl "$BASE_URL/usage?key=$VIRTUAL_KEY_ID" \
  -H "X-Admin-Key: $ADMIN_API_KEY"
```

---

## Deploying to Render

This repo includes a [`render.yaml`](./render.yaml) Blueprint (FastAPI Web Service + Free PostgreSQL).

### Option 1: Deploy via Render Blueprint
1. Push this repository to GitHub (verify `.env` is **not** committed).
2. In the Render dashboard, click **New + -> Blueprint** and select your repo.
3. Render automatically provisions `llm-gateway-db` (PostgreSQL), links `DATABASE_URL`, and generates `ADMIN_API_KEY`.
4. When prompted for `GROQ_API_KEY`, paste your Groq API key (stored encrypted in Render env vars).

### Option 2: Manual Web Service + PostgreSQL on Render
1. Create a **PostgreSQL** instance on Render (Free plan) and copy its **Internal Database URL**.
2. Create a **Web Service** connected to your GitHub repo:
   * **Runtime:** Python 3
   * **Build Command:** `pip install -r requirements.txt`
   * **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   * **Health Check Path:** `/health`
3. Add Environment Variables:
   * `GROQ_API_KEY` = your real Groq key
   * `ADMIN_API_KEY` = a strong random string
   * `DATABASE_URL` = your Render Postgres Internal Database URL (`app/config.py` automatically normalizes `postgres://` and `postgresql://` to `postgresql+psycopg://`).
