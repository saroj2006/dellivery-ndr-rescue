# Architecture — Dellivery NDR Rescue

A single-container FastAPI + SQLite (WAL) + static SPA system built to rescue failed COD deliveries across English, Hinglish, Hindi (Devanagari), and Tamil (Tamil script) while protecting a flaky, rate-limited legacy TMS.

---

## 1. System Diagram

```mermaid
flowchart LR
    TMS["Legacy TMS API<br/>(30 rpm, 5xx, paginated)"]
    POLLER["NDR Poller & Webhook<br/>(poller.py)"]
    DB[("SQLite WAL<br/>(db.py)")]
    SAFETY["Safety Layer<br/>(safety.py)<br/>PII mask · STOP · No-promise"]
    ORCH["Orchestrator<br/>(orchestrator.py)"]
    AGENT["Multilingual Agent<br/>(agent.py)<br/>EN · Hinglish · HI · TA"]
    LLM["Optional LLM Fallback<br/>(PII-masked)"]
    CLIENT["Resilient TMS Client<br/>(tms_client.py)<br/>28 rpm · Retry · Idempotency-Key"]
    UI["Ops Console &<br/>WhatsApp Chat UI (/)"]
    EVAL["Eval Test Hooks<br/>(/api/eval/conversations*)"]
    VOICE["Voice Escalation Queue<br/>(voice_calls)"]

    TMS -- "GET /v1/ndr (50/page)" --> POLLER
    TMS -- "POST /api/webhooks/tms" --> POLLER
    POLLER --> DB
    EVAL --> ORCH
    UI --> ORCH
    ORCH --> SAFETY
    ORCH --> AGENT
    AGENT -. "unclear intent only" .-> LLM
    ORCH --> DB
    ORCH --> CLIENT
    CLIENT -- "POST reattempt/address/<br/>payment-mode/rto/opt-out" --> TMS
    ORCH -- "no reply after 1 reminder" --> VOICE
```

### Lost-Response Idempotency Flow

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant DB as SQLite (idempotency_keys)
    participant T as TMSClient
    participant API as Legacy TMS

    O->>T: schedule_reattempt(awb, date, slot)
    T->>DB: Check deterministic key ndr:{awb}:{action}:{hash16}
    alt Already succeeded
        DB-->>T: Return cached response (_idempotent_replay=true)
    else New write
        T->>DB: Insert status='pending'
        T->>API: POST /reattempt (Idempotency-Key)
        API-->>T: Timeout / 5xx (write may have committed!)
        T->>API: Retry with SAME Idempotency-Key
        API-->>T: Timeout / 5xx
        T->>API: GET /v1/shipments/{awb} (state verification)
        API-->>T: next_attempt matches!
        T->>DB: Update status='succeeded'
        T-->>O: Return recovered=true (0 double reschedules)
    end
```

---

## 2. Data Model (SQLite WAL — `backend/app/db.py`)

| Table | Primary Key / Unique Indexes | Purpose & PII Handling |
|---|---|---|
| `ndrs` | `PK (ndr_id)`, idx `(awb, status, brand)` | Deduplicated NDR feed from poll/webhook/eval. Stores `customer_phone_masked` (`******3210`) & SHA-256 `customer_phone_hash`; raw phone is stripped from `raw_json`. |
| `conversations` | `PK (conversation_id)`, idx `(awb, state)` | Per-shipment chat state machine (`awaiting_customer`, `awaiting_pincode`, `awaiting_confirmation`, `resolved`, `human_takeover`, `escalated`, `opted_out`, `closed_abusive`), `pending_action_json`, `outcome_action`, `reminder_count`, `human_takeover`, timestamps (`first_contact_at`, `resolved_at`). |
| `messages` | `PK (id)`, idx `(conversation_id)` | Full transcript for Ops/Chat UI (`text`) **plus** `masked_text` (phone, email, and street address redacted via `safety.mask_pii`). |
| `timeline_events` | `PK (id)`, idx `(awb)` | Immutable per-shipment audit trail (`NDR_INGESTED`, `CONVERSATION_STARTED`, `CUSTOMER_MESSAGE`, `AGENT_*`, `TMS_WRITE_SUCCEEDED`, `TMS_WRITE_FAILED`, `REMINDER_SENT`, `ESCALATED_TO_OPS`, `VOICE_CALL_QUEUED`, `VOICE_CALL_COMPLETED`, `HUMAN_TAKEOVER`). Customer text and `address_update.line1` are PII-masked. |
| `idempotency_keys` | `PK (idempotency_key)`, `UNIQUE (awb, action, payload_hash)` | Prevents duplicate writes locally across retries/restarts and persists the exact key sent to TMS. |
| `opt_outs` | `PK (awb)`, `phone_hash` | Permanent opt-out registry populated on `STOP` (also calls TMS `POST /v1/shipments/{awb}/opt-out`). |
| `cost_logs` | `PK (id)`, idx `(conversation_id)` | Tracks per-channel cost in INR (`whatsapp`, `llm` input/output tokens, `voice`) to compute real-time **₹ / rescued shipment**. |
| `brand_configs` | `PK (brand)` | Runtime-editable brand overrides (`tone`, `allowed_actions_json`, `languages_json`, `allow_prepaid_switch`, `max_reminders`, `ops_note`) enforced live inside `agent.py`. |
| `voice_calls` | `PK (call_id)`, idx `(conversation_id, status)` | Bonus outbound voice-call escalation queue auto-populated after 1 unanswered reminder, with localized EN/Hinglish/HI/TA scripts and simulated outcomes. |
| `sync_state` | `PK (key)` | Tracks last paginated NDR poll cursor/stats. |

---

## 3. Core Module Responsibilities

| File | Responsibility |
|---|---|
| `backend/app/config.py` | Env settings (`TMS_BASE_URL`, `ENABLE_EVAL_HOOKS`, rate limits, retries, cost rates) + defaults for all 10 pilot D2C brands. |
| `backend/app/safety.py` | PII masking (phone, email, address), normalized Indian phone hashing, multilingual `STOP` opt-out, abuse & discount/refund detection, outbound banned-promise guardrail. |
| `backend/app/tms_client.py` | Sliding-window 28 rpm limiter, `429 Retry-After`, exponential backoff + jitter on 5xx/timeouts, automatic pagination (`next_page`), TTL-cached pincode checks, persistent `Idempotency-Key` writes, and live-TMS-verified read-after-timeout recovery (`PREPAID_PENDING`, `PAYMENT_LINK_SENT`, `RTO_CONFIRMED`, `CUSTOMER_OPTED_OUT`). |
| `backend/app/dates.py` | IST date window (`today..today+3`), Sunday skipping, localized slot formatting (EN/Hinglish/HI/TA). |
| `backend/app/agent.py` | Reason-specific openers, auto language detection & switching, multi-turn day/slot merging, address parsing + live pincode validation, explicit confirmation before writes, per-brand config enforcement, optional PII-masked LLM fallback. |
| `backend/app/orchestrator.py` | Connects agent outcomes to idempotent TMS write-backs (including surfacing live `payment_link`), single-reminder escalation + voice queueing, human takeover, ops replies, and timeline logging. |
| `backend/app/poller.py` | Paginated NDR polling & webhook ingestion with deduplication and phone masking. |
| `backend/app/main.py` | FastAPI server exposing exact eval hooks (`ENABLE_EVAL_HOOKS`-gated), ops/chat/brand/voice/pincode/eval APIs, and serving `frontend/` at `/`. |
| `backend/eval/run_eval.py` | Reproducible eval harness over the 300 sample conversations (outputs JSON report to `backend/eval/latest_report.json`). |
| `frontend/` | Zero-build static SPA with Ops Console, WhatsApp Chat Simulator, Eval & Tools (report, pincode checker, voice queue), and Brand Config Editor. |

---

## 4. Key Trade-Offs & Scaling Path

| Decision | 5-Day Pilot Choice | Why | Post-Pilot Production Path |
|---|---|---|---|
| **NLU strategy** | Deterministic multilingual NLU + optional PII-masked LLM fallback | Achieves **300/300 (100%)** eval accuracy, **₹1.57/rescued** (vs. ₹10 budget), zero latency, zero hallucinated promises. | Route only ambiguous/long-tail messages (`redirect` with low confidence) to Gemini Flash / GPT-4o-mini with strict token caps & PII masking. |
| **Storage** | SQLite (WAL mode) | Zero external infra; single-container deploy; atomic unique index on `(awb, action, payload_hash)`. | Migrate to managed Postgres (RDS/Neon) + Redis rate limiter for multi-replica horizontal scaling across 2,000 brands. |
| **TMS ingestion** | Both paginated polling (`50/page`) and webhook endpoint | Webhooks minimize reach latency (<30 min), while polling guarantees zero dropped events. | Add background APScheduler/Celery worker with dead-letter retry queue. |
| **UI delivery** | Zero-build HTML/CSS/JS served by FastAPI | No Node build step, no external CDN failure risk, 1-image deploy on Render/Docker. | Move to React/Next.js + WebSockets once 40+ Gurugram agents need live multi-user presence and RBAC/SSO. |
| **Voice escalation** | Localized script queue + outcome simulator | Proves exact escalation workflow without carrier KYC lead time. | Integrate Exotel / Knowlarity / Twilio Voice webhook callbacks. |
| **Auth** | Open pilot console (no login required) | Fastest reviewer & ops walkthrough in 5 days; eval hooks remain strictly gated by `ENABLE_EVAL_HOOKS`. | Add SSO/OIDC + per-brand RBAC before exposing outside VPN. |
