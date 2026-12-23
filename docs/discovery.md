# Dellivery NDR Rescue — Discovery & Scoping Note

**Prepared by:** Forward Deployed Engineer (5-day pilot placement)  
**Client sponsor:** Ritu Malhotra, Head of Last-Mile Operations, Dellivery  
**Key stakeholders:** Karan (TMS Engineering), Fatima (NDR Desk Lead, Gurugram), Legal & Compliance, Pilot D2C Brands

---

## 1. The Problem & Business Context

Dellivery ships COD orders for ~2,000 D2C brands. Approximately **18% of COD orders fail on the first delivery attempt** (NDR). Analysis of the 2,000-event pilot feed (`2026-12-11` to `2026-12-16`) shows:

- **Total COD value at risk:** ₹18,52,500 (median order ₹899, range ₹199–₹1,649).
- **Direct RTO freight penalty:** ₹150–₹200 per returned shipment → **₹3.0L–₹4.0L** freight exposure per 2,000 NDRs.
- **Failure breakdown:**
  - `CUSTOMER_NOT_REACHABLE` — 757 (37.9%)
  - `ADDRESS_ISSUE` — 462 (23.1%): pincode mismatch (176), missing house no. (151), landmark needed (135)
  - `FUTURE_DELIVERY_REQUESTED` — 270 (13.5%)
  - `CUSTOMER_REFUSED` — 266 (13.3%): refused at door (136), "not ordered" (130)
  - `COD_NOT_READY` — 245 (12.3%)
- **Attempt split:** Attempt 1 = 985 (49.3%), Attempt 2 = 1,015 (50.7%).
- **Language mix:** Hindi `hi` (33.8%), English `en` (22.6%), Tamil `ta` (13.0%), unspecified `null` (30.7%).
  - When `preferred_language` is `null`, city is a reliable initial prior (Chennai/Coimbatore → Tamil; Delhi/Jaipur/Lucknow/Patna/Mumbai → Hindi/Hinglish; Bengaluru/Hyderabad/Pune → English), switching immediately to the customer's reply language.

## 2. Users & Today's Process

| User | Role | Current Pain Point |
|---|---|---|
| **End Customer** | COD shopper across Tier 1–2 India | Misses unknown calls; frustrated when couriers return orders without asking on chat in their language (English, Hinglish, Hindi script, Tamil script). |
| **NDR Desk Agent (40 staff, Gurugram)** | Manual outreach from spreadsheets | Reaches only ~35% of NDRs, often after courier has already initiated RTO; handles abusive calls manually; lacks unified shipment timeline. |
| **Ritu (Ops Head)** | Owns RTO %, desk SLA, brand retention | Needs live rescue rate, time-to-resolve, human override, and proof that cost per rescued shipment stays **below ₹10/shipment**. |
| **Karan (TMS Engineer)** | Maintains legacy TMS API | API is capped at 30 req/min/key, returns intermittent 5xx, drops webhooks, and has previously suffered **double-booked re-attempts** when vendors retried writes without `Idempotency-Key`. |
| **Legal & Brand Teams** | Compliance & brand margin | Strictly forbids customer phone numbers/addresses in third-party LLM logs, forbids unauthorised discounts/refunds/free delivery promises, and mandates immediate `STOP` opt-out. |

**Current workflow:** Courier logs failed attempt in TMS → Ops exports spreadsheet → Gurugram team calls sequentially hours later → ~65% go unreached or hit RTO → manual entry back into TMS.

## 3. Pilot Solution & Architecture

`TMS (poll + webhook) → Ingestion & Dedupe → Safety Layer (PII mask + Opt-out + Guardrails) → Multilingual Agent Orchestrator → WhatsApp-style Customer Chat → Idempotent TMS Write-Back → Ops Console & Timeline`

- **Ingestion:** Poll paginated `GET /v1/ndr` (50/page) *and* accept `POST /api/webhooks/tms` because webhooks can drop events.
- **Channel:** WhatsApp-style web chat (plus eval hook endpoints for automated multi-turn testing).
- **Agent:** Reason-specific openers, 4 languages (EN, Hinglish, HI script, TA script), structured slot/address/prepaid/RTO collection, live TMS pincode check, explicit customer confirmation before any write, single reminder on silence, polite close on abuse, immediate opt-out on `STOP`.
- **TMS Safety:** Sliding-window rate limiter (≤30 req/min), `429 Retry-After` support, exponential backoff on 5xx, persistent deterministic `Idempotency-Key` on every write, and read-after-timeout verification when responses are lost.
- **Economics:** Deterministic multilingual NLU handles structured intents at **₹0 LLM cost**; optional LLM fallback is strictly PII-masked and token-budgeted, keeping cost per rescued shipment well under ₹10 (target < ₹1.50).

## 4. Scope vs. Non-Scope (5-Day Pilot)

**In scope:**
- Resilient TMS client with rate limiting, retries, pagination, pincode validation, and idempotent write-backs.
- Multilingual conversation agent (EN, Hinglish, HI, TA) covering all 5 NDR reason codes and edge cases (abuse, discount bait, off-topic, no-reply, `STOP`).
- Strict safety layer: PII masking in LLM prompts/logs, banned promise filter, opt-out enforcement.
- Ops console: live NDR queue with filters, conversation transcript, human takeover, per-shipment timeline, rescue metrics, brand config.
- Automated eval harness on the 300 sample conversations + ₹ cost per rescued shipment calculator.
- Bonus: live pincode serviceability checker, Hindi & Tamil script replies, outbound voice-call escalation workflow simulation for non-responders.

**Out of scope (post-pilot):**
- Production WhatsApp Business API (Meta BSP template approval, billing, green-tick verification).
- Live payment gateway settlement webhooks (TMS generates & sends the prepaid link).
- Automated courier route re-sequencing or carrier penalty dispute automation.
- Voice telephony carrier provisioning (outbound call queue is modeled & stubbed in ops console).
- Multi-region HA deployment and SSO/RBAC for all 40 desk agents.

## 5. Success Metrics (4-Week Pilot Target)

| Metric | Baseline | 4-Week Target | How Measured |
|---|---|---|---|
| **RTO rate (pilot brands)** | 31% | **< 24%** | Closed shipments with `RTO` / total dispatched COD |
| **Re-attempt success rate** | ~50% (est.) | **> 70%** | Delivered re-attempts / total scheduled re-attempts |
| **Outreach reach SLA** | Manual (>4 hrs, 35% reached) | **100% contacted < 30 min** | `first_message_at - attempted_at` |
| **Median time to resolve** | > 4 hrs | **< 2 hours** | `resolved_at - first_message_at` |
| **Cost per rescued shipment** | ~₹25–₹40 (manual desk) | **< ₹10** | `(LLM cost + messaging cost) / rescued_count` |
| **Double-reschedule incidents** | >0 (past vendor bug) | **0** | Audit of duplicate write-back keys in TMS timeline |
| **PII leaks / banned promises** | Unmonitored | **0** | Automated safety log & eval assertions |

## 6. Key Risks & Mitigations

1. **Duplicate re-attempts / courier penalties** → Persist deterministic `Idempotency-Key` (`ndr:{awb}:{action}:{hash}`) in SQLite *before* calling TMS; retry with the exact same key; on dropped responses, call `GET /v1/shipments/{awb}` to verify state before retrying.
2. **Legacy TMS rate limits & 5xx flakiness** → Central token/sliding-window limiter (<30 req/min/key), honor `Retry-After`, exponential backoff with jitter, graceful fallback to local queue when TMS is down.
3. **Unserviceable or malformed pincodes** → Always validate via `GET /v1/pincodes/{pincode}` before calling `/address`; reject invalid/unserviceable pincodes politely and re-prompt in the customer's language.
4. **PII exposure to third-party LLMs** → Regex + entity masking replaces phone numbers, emails, street addresses, and names with placeholders (`[PHONE]`, `[ADDRESS]`) before any LLM prompt or audit log write.
5. **Wrong reschedule or unauthorized brand promise** → Require explicit customer confirmation before write-back; post-generation guardrail blocks refund/discount/free-delivery promises; ops head can take over any thread in one click.
6. **Customer harassment / spam fatigue** → Strict max **1 reminder** before escalating to Gurugram ops desk; `STOP` immediately triggers `/opt-out` and permanently blocks outbound messages.

## 7. Week-1 Real Rollout & Walkthrough Notes

- **Week 1 telemetry:** Contact rate (<30m), reply rate by language & brand, confirmation-to-write-back accuracy (spot-checked by Fatima's desk), TMS 429/5xx error budget, false RTOs, opt-out rate, abusive-thread rate, and ₹/rescued shipment.
- **Explaining a wrong reschedule to Ritu:** Own it immediately without blaming the customer or TMS; show the exact per-shipment timeline (`CUSTOMER_MSG → PARSED_INTENT → CONFIRMATION → IDEMPOTENCY_KEY → TMS_RESPONSE`), verify whether it was a date/slot parse error, confirmation skip, or courier-side mismatch; issue immediate correction/human callback; add the failing transcript to the regression eval suite.
