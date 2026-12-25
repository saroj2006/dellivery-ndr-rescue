# Dellivery NDR Rescue

AI-powered WhatsApp-style rescue agent that recovers failed cash-on-delivery (NDR) shipments in English, Hinglish, Hindi (Devanagari), and Tamil (Tamil script) — reducing RTO losses (₹150–₹200/shipment) while respecting legacy TMS constraints and strict brand/legal guardrails.

## Architecture

```
TMS Sandbox (poll 50/page + webhook)
        │
        ▼
Ingest & Dedupe (SQLite + masked PII)
        │
        ▼
Safety Guardrails (PII mask, opt-out, no-promise, abuse)
        │
        ▼
Multilingual Agent Orchestrator (EN / Hinglish / HI / TA)
        │
        ▼
Idempotent TMS Write-Back (Idempotency-Key + read-after-timeout recovery)
        │
        ▼
FastAPI Eval Hooks, Chat API & Ops Console (Day 3–4 UI)
```

## 5-Day Build Progress

- [x] **Day 1 (Commit 1):** Discovery note ([docs/discovery.md](docs/discovery.md)), brand configs, SQLite schema, M6 safety guardrails, M2 resilient TMS client (30 rpm rate limiter, `429 Retry-After`, exponential backoff on 5xx, pagination, pincode cache, persistent idempotency + lost-response recovery), NDR poller/webhook ingester, unit tests.
- [x] **Day 2 (Commit 2):** Multilingual conversation agent (EN/Hinglish/HI/TA), IST Sunday-aware date rules, orchestrator with full shipment timeline & single-reminder escalation, FastAPI backend with exact eval hooks (`ENABLE_EVAL_HOOKS`), 300-conversation eval harness (**300/300 = 100.0%**, **₹1.57/rescued**, **0 promise violations**).
- [x] **Day 3 (Commit 3):** WhatsApp-style customer chat simulator & Ops Console UI (`/` served directly by FastAPI — live KPI metrics bar, filterable queue, PII-masked audit log toggle, 1-click human takeover & ops reply, single-reminder escalation, per-shipment timeline with idempotency badges, one-click multilingual test chips, and demo/live-TMS connect helpers).
- [x] **Day 4 (Commit 4):** Eval report dashboard (`GET /api/eval/report` + checked-in 300-conv summary), persistent per-brand config editor (`PUT /api/brands/{brand}` enforced live by the agent), bonus **live pincode serviceability checker** UI, and bonus **outbound voice-call escalation queue & simulator** (auto-queued after 1 unanswered reminder, with localized EN/Hinglish/HI/TA scripts, cost logging, and timeline events).
- [ ] **Day 5:** Deployment config, E2E stress tests, walkthrough guide.

## Quickstart (Backend)

```bash
cd backend
python -m venv ../.venv
# Windows PowerShell: ..\.venv\Scripts\Activate.ps1
# Linux/macOS: source ../.venv/bin/activate
pip install -r requirements.txt
pytest -v
python eval/run_eval.py --dataset /path/to/sample_conversations.jsonl
uvicorn app.main:app --reload --port 8000
```

## Eval Hooks (Enabled via `ENABLE_EVAL_HOOKS=true`)

- `POST /api/eval/conversations` — `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` — `{"text"}` → `{"messages": [{"text"}]}`

Copy `.env.example` to `.env` and configure `TMS_BASE_URL`, `TMS_API_KEY`, and `ENABLE_EVAL_HOOKS`.

## Latest Eval Harness Result (300 Sample Conversations)

| Metric | Result |
|---|---|
| Outcome accuracy | **300 / 300 (100.0%)** |
| Languages | EN 94/94 · HI 69/69 · Hinglish 88/88 · TA 49/49 |
| Rescued shipments | 183 |
| Est. cost / rescued shipment | **₹1.57** (target < ₹10) |
| Banned promise violations | **0** |
