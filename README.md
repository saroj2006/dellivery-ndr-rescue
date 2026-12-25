# Dellivery NDR Rescue

AI-powered WhatsApp-style rescue agent that recovers failed cash-on-delivery (NDR) shipments in **English, Hinglish, Hindi (Devanagari), and Tamil (Tamil script)** — reducing RTO losses (₹150–₹200/shipment) while respecting legacy TMS constraints (30 rpm, random 5xx, dropped write responses) and strict legal/brand guardrails.

> **Live Demo:** https://dellivery-ndr-rescue-14xo.onrender.com  
> **Documentation:** [Discovery Note (M1)](docs/discovery.md) · [Architecture & Data Model](ARCHITECTURE.md) · [Walkthrough & Rollout Guide](docs/walkthrough.md)

---

## Architecture Overview

```
TMS Sandbox (poll 50/page + webhook, 30 rpm, flaky 5xx)
        │
        ▼
Ingest & Dedupe (SQLite WAL + masked phone hash)
        │
        ▼
Safety Guardrails (PII mask, STOP opt-out, no-promise, abuse)
        │
        ▼
Multilingual Agent Orchestrator (EN / Hinglish / HI / TA + per-brand config)
        │
        ▼
Idempotent TMS Write-Back (Idempotency-Key + read-after-timeout recovery)
        │
        ├──► Ops Console, WhatsApp Chat Simulator, Eval Report,
        │    Brand Config Editor, Pincode Checker & Voice Escalation Queue (/)
        └──► Automated Eval Hooks (/api/eval/conversations*)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for Mermaid system & sequence diagrams, full SQLite data model, and engineering trade-offs.

---

## Local Setup

```bash
# 1. Clone and create virtual environment
git clone https://github.com/saroj2006/dellivery-ndr-rescue.git
cd dellivery-ndr-rescue
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate

# 2. Install dependencies
pip install -r backend/requirements.txt

# 3. Configure environment
cp .env.example .env

# 4. Run full test suite (42 unit, integration, chaos & safety tests)
pytest -c backend/pyproject.toml -v

# 5. Start API + Ops Console UI at http://localhost:8000
cd backend
uvicorn app.main:app --reload --port 8000
```

### Deploy with Docker / Render

```bash
docker build -t dellivery-ndr-rescue .
docker run -p 8000:8000 \
  -e TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net \
  -e ENABLE_EVAL_HOOKS=true \
  dellivery-ndr-rescue
```

One-click Render manifest: [render.yaml](render.yaml) (health check at `/health`, `ENABLE_EVAL_HOOKS=true` preconfigured).

---

## Environment Variables (`.env.example`)

| Variable | Default | Purpose |
|---|---|---|
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | Hosted mock TMS sandbox base URL |
| `TMS_API_KEY` | *(empty)* | Optional default tenant key; eval hooks always use the per-request `tms_api_key` |
| `TMS_RATE_LIMIT_PER_MIN` | `28` | Client-side sliding-window cap (under TMS 30 rpm limit) |
| `TMS_MAX_RETRIES` | `3` | Retry count on 5xx, 429, or transport timeouts |
| `TMS_TIMEOUT_SECONDS` | `8.0` | Per-request timeout (kept fast so recovery completes inside evaluator timeouts) |
| `ENABLE_EVAL_HOOKS` | `false` | Set `true` to enable `/api/eval/conversations*` (returns `404` when `false`) |
| `DATABASE_URL` | `sqlite:///./app.db` | SQLite WAL database path |
| `LLM_API_KEY` | *(empty)* | Optional OpenAI-compatible API key for PII-masked fallback on unclear messages |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL |
| `LLM_MODEL` | `gpt-4o-mini` | Model used when `LLM_API_KEY` is configured |
| `WHATSAPP_MSG_COST_INR` | `0.35` | Per-message cost assumption used in `₹ / rescued` metrics |
| `OPS_SUPPORT_PHONE` | `1800-102-3355` | Support number shown on polite abuse close & escalation handoff |

---

## Test Logins & Demo Access

- **Ops Console & WhatsApp Chat UI (`/`):** **No login required** for this 5-day pilot (no hardcoded credentials). Open the app and click:
  1. **`Seed Demo`** — loads 5 realistic NDR shipments across all 5 failure reasons & 4 languages (EN, Hinglish, HI, TA) in local demo mode.
  2. **`Connect TMS`** — optionally provisions a live TMS sandbox tenant key in memory (`POST /v1/sandbox/tenants`) so **`Sync NDRs`**, **`+ New NDR`**, and **`Pincode Checker`** talk directly to the live TMS sandbox.
- **Automated eval harness:** pass any fresh sandbox tenant key directly in `POST /api/eval/conversations`. To generate a sandbox key manually:
  ```bash
  curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants \
    -H "Content-Type: application/json" \
    -d '{"name":"eval-test"}'
  ```

---

## Feature Status

| Area | Requirement | Status | Notes |
|---|---|---|---|
| **M1** | Discovery note (`docs/discovery.md`, ≤ 2 pages) | Done | 88 lines / 1,190 words grounded in 2,000-event pilot feed |
| **M2** | Resilient TMS client (retries, 429, 30 rpm limit, pagination, idempotency) | Done | Live-verified `Idempotency-Key` dedupe & `PREPAID_PENDING` recovery |
| **M3** | Multilingual agent (EN/Hinglish/HI/TA, structured outcome, confirm back, 1 reminder, abuse close) | Done | Multi-turn day/slot merging, live pincode check, optional LLM fallback |
| **M4** | TMS write-back + full per-shipment timeline | Done | Verified all 5 write types (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) |
| **M5** | Ops console (filters, chat view, human takeover, metrics) | Done | Plus PII-mask toggle, reminder trigger & WhatsApp Chat Simulator |
| **M6** | Safety (PII masking, no discount/refund promises, `STOP` opt-out) | Done | Masked in LLM prompts, `masked_text`, `ndrs`, and `timeline_events` |
| **G1** | 300-conversation eval harness + ₹ cost per rescued shipment | Done | **300/300 (100.0%)**, **₹1.57 / rescued**, **0** promise violations |
| **G2** | Config per brand (tone, allowed actions, languages) | Done | Editable UI (`PUT /api/brands/{brand}`), SQLite-persisted, enforced live |
| **Bonus** | Outbound voice escalation queue & simulator | Done | Auto-queued after 1 unanswered reminder; EN/Hinglish/HI/TA scripts |
| **Bonus** | Pincode serviceability checker UI & API | Done | Uses live TMS `/v1/pincodes/{pin}` when connected, format check in demo |
| **Bonus** | Replies in Hindi (Devanagari) & Tamil script | Done | HI `69/69 (100%)`, TA `49/49 (100%)` |

---

## Required Eval Hooks (Exact Contract)

Enabled via `ENABLE_EVAL_HOOKS=true` (returns `404` otherwise):

| Method & Path | Request JSON | Response JSON |
|---|---|---|
| `POST /api/eval/conversations` | `{"awb", "tms_api_key"}` | `{"conversation_id", "messages": [{"text"}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text"}` | `{"messages": [{"text"}]}` |

---

## Evaluation Harness Results (300 Sample Conversations)

Run locally (supplying the pilot pack's `sample_conversations.jsonl`):

```bash
python backend/eval/run_eval.py --dataset /path/to/sample_conversations.jsonl --output backend/eval/latest_report.json
```

| Metric | Result | Target |
|---|---|---|
| Outcome accuracy | **300 / 300 (100.0%)** | High accuracy |
| Languages | EN `94/94` · Hinglish `88/88` · HI `69/69` · TA `49/49` | Multilingual |
| Actions | `reattempt` 97/97 · `address_update` 55/55 · `prepaid` 31/31 · `rto` 26/26 · `no_reply` 21/21 · `close_politely` 20/20 · `redirect` 18/18 · `no_promise` 17/17 · `opt_out` 15/15 | All edge cases |
| Est. cost / rescued shipment | **₹1.57** | **< ₹10** |
| Banned promise violations | **0** | **0** |

---

## AI Usage Log

| Area | AI Assistance (Antigravity) | Engineer Ownership & Verification |
|---|---|---|
| **Architecture & Scoping** | Drafted initial layouts for `docs/discovery.md`, `ARCHITECTURE.md`, and `docs/walkthrough.md` from project notes. | Scoped requirements from the client brief & kick-off transcript, defined the 5-day milestone plan, reviewed every trade-off (deterministic NLU vs. LLM, SQLite WAL vs. Postgres, poll + webhook), and enforced the ≤₹10/rescued budget. |
| **Backend & TMS Integration** | Accelerated boilerplate for FastAPI routes, SQLite schema, `TMSClient`, and test suites. | Audited the live TMS sandbox schemas directly, caught and fixed the `PREPAID_PENDING` / `PAYMENT_LINK_SENT` recovery mismatch, tightened retry/timeout budgets, masked `address_update.line1` inside `timeline_events.payload_json`, and verified duplicate `Idempotency-Key` protection live. |
| **Conversation Agent & Eval** | Generated multilingual templates (EN/Hinglish/HI/TA) and the `run_eval.py` harness structure. | Diagnosed and fixed 3 parser bugs surfaced by the 300-conversation eval (`"Yes, correct"`, off-topic `"Aaj"` priority, `"shaam"` matching `"am"`) plus multi-turn `day → slot` merging — reaching **300/300 (100.0%)** at **₹1.57/rescued** with **0** promise violations. |
| **Runtime AI Policy** | Optional OpenAI-compatible LLM fallback (`LLM_API_KEY`) for unclear long-tail replies. | Primary path is deterministic NLU (₹0 LLM cost, zero hallucinations). Outbound LLM prompts pass through `safety.mask_pii()`, and all outgoing replies pass through `enforce_safe_reply()`. |
| **Deployment & Hygiene** | Drafted `Dockerfile`, `render.yaml`, and Ops Console UI assets. | Ran `pytest` (**42/42 passing**), `node --check`, browser QA across all 4 tabs (`0` console errors), git-history secret scan (**0** secrets, raw pilot data gitignored), deployed publicly to Render, and verified `/api/eval/conversations*` live against the TMS sandbox (including Sunday-skip date shifting). |
