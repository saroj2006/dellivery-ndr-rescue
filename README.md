# Dellivery NDR Rescue

AI-powered WhatsApp-style rescue agent that recovers failed cash-on-delivery (NDR) shipments in English, Hinglish, Hindi, and Tamil — reducing RTO losses (₹150–₹200/shipment) while respecting legacy TMS constraints and strict brand/legal guardrails.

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
Customer Chat & Ops Console (Day 3–4)
```

## 5-Day Build Progress

- [x] **Day 1 (Commit 1):** Discovery note ([docs/discovery.md](docs/discovery.md)), brand configs, SQLite schema, M6 safety guardrails, M2 resilient TMS client (30 rpm rate limiter, `429 Retry-After`, exponential backoff on 5xx, pagination, pincode cache, persistent idempotency + lost-response recovery), NDR poller/webhook ingester, unit tests.
- [ ] **Day 2 (Commit 2):** Multilingual conversation agent (EN/Hinglish/HI/TA), orchestrator, FastAPI backend + eval hooks, 300-conversation eval harness.
- [ ] **Day 3:** WhatsApp-style customer chat UI & Ops console (filters, conversation view, human takeover, rescue metrics).
- [ ] **Day 4:** Full eval report, brand config editor, bonus features (pincode checker UI & outbound voice-call escalation simulator).
- [ ] **Day 5:** Deployment config, E2E stress tests, walkthrough guide.

## Quickstart (Backend)

```bash
cd backend
python -m venv ../.venv
# Windows PowerShell: ..\.venv\Scripts\Activate.ps1
# Linux/macOS: source ../.venv/bin/activate
pip install -r requirements.txt
pytest -v
```

Copy `.env.example` to `.env` and configure `TMS_BASE_URL` and `TMS_API_KEY`.
