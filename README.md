# Dellivery NDR Rescue

AI-powered WhatsApp-style rescue agent that recovers failed cash-on-delivery (NDR) shipments in **English, Hinglish, Hindi (Devanagari), and Tamil (Tamil script)** — reducing RTO losses (₹150–₹200/shipment) while respecting legacy TMS constraints and strict legal/brand guardrails.

> **Docs:** [Discovery Note (M1)](docs/discovery.md) · [Walkthrough & Rollout Guide](docs/walkthrough.md)

## Architecture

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
        └──► Automated Eval Hooks (/api/eval/conversations...)
```

## 5-Day Build Log (All 5 Milestones Complete)

- [x] **Day 1 (`f0fa548`):** Discovery note, brand config defaults, SQLite schema, M6 safety guardrails, M2 resilient TMS client, NDR poller/webhook ingester, unit tests.
- [x] **Day 2 (`2faafb1`):** Multilingual conversation agent (EN/Hinglish/HI/TA), IST Sunday-aware dates, orchestrator + timeline, FastAPI eval hooks, 300-conversation eval harness (**300/300 = 100.0%**, **₹1.57/rescued**), live TMS sandbox verification.
- [x] **Day 3 (`10dfa40`):** WhatsApp-style customer chat simulator & Ops Console UI (live metrics bar, filters, PII-mask toggle, 1-click human takeover & ops reply, single-reminder escalation, timeline with idempotency badges).
- [x] **Day 4 (`a186547`):** Eval report dashboard (`GET /api/eval/report`), persistent per-brand config editor (`PUT /api/brands/{brand}` enforced live), bonus **pincode serviceability checker** UI, bonus **outbound voice-call escalation queue & simulator**.
- [x] **Day 5:** `Dockerfile`, `render.yaml`, `Procfile`, chaos/idempotency/concurrency/PII E2E test suite, walkthrough & Week-1 rollout guide.

## Evaluation Results (300 Sample Conversations)

| Metric | Result | Target |
|---|---|---|
| **Outcome accuracy** | **300 / 300 (100.0%)** | High accuracy |
| **By language** | EN `94/94` · Hinglish `88/88` · HI `69/69` · TA `49/49` | Multilingual |
| **By action** | `reattempt` 97/97 · `address_update` 55/55 · `prepaid` 31/31 · `rto` 26/26 · `no_reply` 21/21 · `close_politely` 20/20 · `redirect` 18/18 · `no_promise` 17/17 · `opt_out` 15/15 | All edge cases |
| **Est. cost / rescued shipment** | **₹1.57** | **< ₹10** |
| **Banned promise violations** | **0** | **0** |

## Automated Eval Hooks (Enabled via `ENABLE_EVAL_HOOKS=true`)

| Endpoint | Request | Response |
|---|---|---|
| `POST /api/eval/conversations` | `{"awb", "tms_api_key"}` | `{"conversation_id", "messages": [{"text"}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text"}` | `{"messages": [{"text"}]}` |

Returns `404` when `ENABLE_EVAL_HOOKS` is false.

## Local Quickstart

```bash
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1  |  Linux/macOS: source .venv/bin/activate
pip install -r backend/requirements.txt

# Run tests (unit + integration + chaos/idempotency E2E)
pytest -c backend/pyproject.toml -v

# Run 300-conversation eval harness
python backend/eval/run_eval.py --dataset /path/to/sample_conversations.jsonl --output backend/eval/latest_report.json

# Start API + Ops Console UI at http://localhost:8000
cd backend
uvicorn app.main:app --reload --port 8000
```

## Deploy (Docker / Render / Railway)

```bash
docker build -t dellivery-ndr-rescue .
docker run -p 8000:8000 \
  -e TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net \
  -e ENABLE_EVAL_HOOKS=true \
  dellivery-ndr-rescue
```

Or deploy directly via [render.yaml](render.yaml) (`ENABLE_EVAL_HOOKS=true` preconfigured, health check at `/health`).

## Environment Variables

Copy `.env.example` to `.env`:

- `TMS_BASE_URL` — default `https://d2fx6o52qv8n2b.cloudfront.net`
- `TMS_API_KEY` — optional default tenant key (eval hooks use the per-request key)
- `ENABLE_EVAL_HOOKS` — set `true` to enable `/api/eval/conversations*`
- `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` — optional PII-masked OpenAI-compatible LLM fallback
- `DATABASE_URL` — default `sqlite:///./app.db`
- `WHATSAPP_MSG_COST_INR` — default `0.35`
