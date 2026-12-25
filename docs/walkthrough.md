# Dellivery NDR Rescue — Walkthrough & Ops Rollout Guide

Prepared for the Day-5 placement walkthrough with **Ritu Malhotra** (Head of Last-Mile Ops), **Karan** (TMS Engineering), and **Fatima** (NDR Desk Lead).

---

## 1. Role-Play: Explaining a Wrong Reschedule to Ritu

> *"Ritu, I own this completely—let's not guess or blame the customer or the courier.*
>
> *First, let's open the shipment's timeline in the Ops Console. Every single step is logged immutably: `NDR_INGESTED → CONVERSATION_STARTED → CUSTOMER_MESSAGE → AGENT_REATTEMPT → CONFIRMATION → TMS_WRITE_SUCCEEDED` along with the exact `Idempotency-Key`.*
>
> *That tells us within 30 seconds which of three things happened:*
> 1. **Parse error** (e.g. a tricky Hinglish/regional date phrase we misread — though the explicit confirmation step catches most of these).
> 2. **Customer changed their mind after confirming** (the timeline proves what they confirmed and when).
> 3. **TMS / courier sync mismatch** (our `Idempotency-Key` proves we sent one exact write, never a double reschedule).
>
> *Immediate action: Fatima's team clicks **Take Over**, calls the customer to apologise and book the right slot, and updates the shipment. If it was our parser, I add that exact anonymised transcript as a regression test in `backend/eval/` before the next deploy so the same failure cannot happen twice."*

---

## 2. Key Scoping Trade-Offs

| Decision | Choice for 5-Day Pilot | Trade-Off & Post-Pilot Upgrade |
|---|---|---|
| **NLU Engine** | Deterministic multilingual NLU + optional PII-masked LLM fallback | **Why:** ₹1.57/rescued shipment (well under ₹10), deterministic, zero hallucinations, 300/300 eval accuracy, zero latency. **Trade-off:** less conversational flair on unusual prose → upgrade by routing only `unclear` intents to GPT-4o-mini/Gemini Flash with strict token caps. |
| **Database** | SQLite (WAL mode) with normalized schema | **Why:** zero-infra single-container deploy, atomic idempotency unique index `(awb, action, payload_hash)`. **Trade-off:** single-writer scaling ceiling → migrate to Postgres on RDS/Neon before scaling to all 2,000 brands. |
| **Frontend Channel** | Vanilla HTML/CSS/JS SPA served by FastAPI | **Why:** zero Node build pipeline, loads instantaneously with zero CDN dependencies, ships in 1 Docker image. **Trade-off:** manual DOM updates → move to React/Next.js once 40+ Gurugram agents need real-time WebSocket queues & RBAC. |
| **TMS Ingestion** | Paginated polling (`50/page`) **+** webhook receiver | **Why:** Karan warned webhooks drop events, so polling guarantees completeness while webhooks cut latency under 30 min. |
| **Voice Escalation** | Queued localized script + outcome simulator | **Why:** models the exact post-reminder escalation path without needing telephony carrier KYC in 5 days → plug Exotel/Knowlarity in Week 2. |

---

## 3. What We Measure in Week 1 of a Real Rollout

**Operational KPIs (checked daily with Fatima & Ritu):**
- **Reach SLA:** % of NDRs sent first message within **30 min** of `attempted_at`.
- **Reply rate by language & brand:** flag drops in Tamil/Hindi script or specific brand openers.
- **Re-attempt success rate** (target **> 70%**) and **RTO rate** (baseline **31%** → target **< 24%**).
- **Median time to resolve** (target **< 2 hrs**).
- **Cost per rescued shipment** (target **< ₹10**; pilot simulated **₹1.57**).

**Safety & Engineering Guardrails (go / no-go gates):**
- **Double-reschedule incidents:** must stay **0** (audited via `idempotency_keys` & TMS timelines).
- **Wrong-reschedule disputes:** spot-check **50 resolved threads/day** in Week 1 with Gurugram ops.
- **PII leak audit:** verify **0** raw phones/addresses in LLM prompts or `masked_text` logs.
- **Banned promise audit:** **0** refund/discount/free-delivery promises.
- **Opt-out & abuse rate:** immediate `/opt-out` execution on `STOP`; track if reminder cadence causes complaints.
- **TMS health:** 429 count, 5xx retry success rate, and lost-response recovery count.

---

## 4. Requirement Coverage Checklist

| Req | Deliverable | Status |
|---|---|---|
| **M1** | Discovery note (`docs/discovery.md`, ≤ 2 pages) | Done |
| **M2** | TMS client: rate limit (28 rpm), `429 Retry-After`, backoff on 5xx, pagination, idempotency + lost-response recovery | Done |
| **M3** | Multilingual agent (EN/Hinglish/HI/TA), reason openers, pincode check, confirm back, 1 reminder, polite abuse close | Done |
| **M4** | Idempotent TMS write-backs + full per-shipment timeline | Done |
| **M5** | Ops console: live filters, conversation view, 1-click takeover, metrics | Done |
| **M6** | PII masking, banned promise guardrail, `STOP` opt-out | Done |
| **G1** | 300-conversation eval harness (**300/300 = 100.0%**, **₹1.57/rescued**) + UI report | Done |
| **G2** | Persistent per-brand config editor enforced live by agent | Done |
| **Bonus** | Outbound voice-call escalation queue, pincode serviceability checker UI, Hindi & Tamil script replies | Done |
| **Eval hooks** | `POST /api/eval/conversations` & `POST /api/eval/conversations/{id}/messages` (`ENABLE_EVAL_HOOKS`) | Done |
