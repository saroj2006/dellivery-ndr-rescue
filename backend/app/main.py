"""FastAPI application exposing eval hooks, TMS webhooks, chat API, and ops console endpoints."""

from __future__ import annotations

import json
import statistics
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import DEFAULT_BRAND_CONFIGS, Settings, get_settings
from .db import Database
from .orchestrator import Orchestrator
from .poller import ingest_ndr_event, poll_tms_ndrs
from .tms_client import TMSClient, TMSError, create_sandbox_tenant

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


DEMO_SEED_EVENTS: List[Dict[str, Any]] = [
    {
        "ndr_id": "NDRDEMO0001",
        "awb": "DLVDEMO1001",
        "brand": "Bewakoof",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off, no answer at door",
        "attempt_no": 1,
        "cod_amount": 649,
        "customer": {"name": "Aarav Sharma", "phone": "9811122233", "preferred_language": "hinglish"},
        "address": {"line1": "24, Sector 15", "city": "Delhi", "pincode": "110016"},
        "items": [{"sku": "SKU101", "name": "Graphic T-shirt", "qty": 1}],
    },
    {
        "ndr_id": "NDRDEMO0002",
        "awb": "DLVDEMO1002",
        "brand": "Plum",
        "reason_code": "ADDRESS_ISSUE",
        "courier_remark": "Address incomplete, house number missing",
        "attempt_no": 2,
        "cod_amount": 899,
        "customer": {"name": "Ananya Nair", "phone": "9845011122", "preferred_language": "en"},
        "address": {"line1": "Indiranagar 2nd Stage", "city": "Bengaluru", "pincode": "560038"},
        "items": [{"sku": "SKU202", "name": "Vitamin C Serum", "qty": 1}],
    },
    {
        "ndr_id": "NDRDEMO0003",
        "awb": "DLVDEMO1003",
        "brand": "boAt",
        "reason_code": "COD_NOT_READY",
        "courier_remark": "Customer did not have cash",
        "attempt_no": 1,
        "cod_amount": 1299,
        "customer": {"name": "Rohan Verma", "phone": "9755099887", "preferred_language": "hi"},
        "address": {"line1": "118, Civil Lines", "city": "Lucknow", "pincode": "226010"},
        "items": [{"sku": "SKU303", "name": "Airdopes 141", "qty": 1}],
    },
    {
        "ndr_id": "NDRDEMO0004",
        "awb": "DLVDEMO1004",
        "brand": "Mamaearth",
        "reason_code": "FUTURE_DELIVERY_REQUESTED",
        "courier_remark": "Customer asked to come later",
        "attempt_no": 1,
        "cod_amount": 549,
        "customer": {"name": "Karthik Sundaram", "phone": "9444012345", "preferred_language": "ta"},
        "address": {"line1": "42, Anna Salai", "city": "Chennai", "pincode": "600018"},
        "items": [{"sku": "SKU404", "name": "Ubtan Face Wash", "qty": 1}],
    },
    {
        "ndr_id": "NDRDEMO0005",
        "awb": "DLVDEMO1005",
        "brand": "Snitch",
        "reason_code": "CUSTOMER_REFUSED",
        "courier_remark": "Customer says not ordered",
        "attempt_no": 2,
        "cod_amount": 1499,
        "customer": {"name": "Vikram Kulkarni", "phone": "9822012399", "preferred_language": "en"},
        "address": {"line1": "9, Koregaon Park", "city": "Pune", "pincode": "411001"},
        "items": [{"sku": "SKU505", "name": "Linen Shirt", "qty": 1}],
    },
]


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class MessageRequest(BaseModel):
    text: str


class TakeoverRequest(BaseModel):
    enabled: bool = True
    agent_name: str = "Gurugram Ops"


class OpsReplyRequest(BaseModel):
    text: str
    agent_name: str = "Gurugram Ops"


class DemoCreateNdrRequest(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "hinglish"
    brand: str = "boAt"
    customer_name: str = "Demo Customer"
    city: str = "Delhi"
    cod_amount: float = 799


class ConnectSandboxRequest(BaseModel):
    name: str = "dellivery-ops-console"
    api_key: Optional[str] = None


class BrandConfigUpdateRequest(BaseModel):
    tone: str = "friendly"
    allowed_actions: List[str] = ["reattempt", "address_update", "prepaid", "rto"]
    languages: List[str] = ["en", "hinglish", "hi", "ta"]
    allow_prepaid_switch: bool = True
    max_reminders: int = 1
    ops_note: str = ""


class VoiceSimulateRequest(BaseModel):
    outcome: str = "answered_reattempt"


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def create_app(
    settings: Optional[Settings] = None,
    db: Optional[Database] = None,
    tms_client_factory=None,
) -> FastAPI:
    cfg = settings or get_settings()
    database = db or Database(cfg.sqlite_path)
    orchestrator = Orchestrator(database, cfg, tms_client_factory=tms_client_factory)

    app = FastAPI(title="Dellivery NDR Rescue API", version="0.3.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.settings = cfg
    app.state.db = database
    app.state.orchestrator = orchestrator

    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/")
    def serve_ui():
        index_path = FRONTEND_DIR / "index.html"
        if index_path.exists():
            return FileResponse(str(index_path))
        return {"service": "Dellivery NDR Rescue API", "version": "0.3.0"}

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "eval_hooks_enabled": cfg.enable_eval_hooks,
            "tms_base_url": cfg.tms_base_url,
            "tms_connected": bool(cfg.tms_api_key),
        }

    # ── Automated evaluation hooks (exact contract, env-gated) ────────────────

    @app.post("/api/eval/conversations")
    def eval_start_conversation(req: EvalStartRequest) -> Dict[str, Any]:
        if not cfg.enable_eval_hooks:
            raise HTTPException(status_code=404, detail="Eval hooks are disabled")
        try:
            return orchestrator.start_conversation_for_awb(req.awb, req.tms_api_key)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TMSError as exc:
            raise HTTPException(status_code=502, detail=f"TMS error: {exc}") from exc

    @app.post("/api/eval/conversations/{conversation_id}/messages")
    def eval_send_message(conversation_id: str, req: MessageRequest) -> Dict[str, Any]:
        if not cfg.enable_eval_hooks:
            raise HTTPException(status_code=404, detail="Eval hooks are disabled")
        try:
            return orchestrator.process_customer_message(conversation_id, req.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ── TMS ingestion (webhook + manual/scheduled polling) ────────────────────

    @app.post("/api/webhooks/tms")
    def tms_webhook(payload: Dict[str, Any]) -> Dict[str, Any]:
        event = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        inserted = ingest_ndr_event(database, event, source="webhook")
        return {"ok": True, "inserted": inserted}

    @app.post("/api/ndrs/sync")
    def sync_ndrs(max_pages: int = Query(default=2, ge=1, le=50)) -> Dict[str, Any]:
        if not cfg.tms_api_key:
            raise HTTPException(status_code=400, detail="TMS_API_KEY is not configured")
        tms = orchestrator._tms_client_factory(cfg.tms_api_key)
        try:
            return poll_tms_ndrs(database, tms, status="open", max_pages=max_pages)
        except TMSError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # ── Ops console & chat endpoints ──────────────────────────────────────────

    @app.get("/api/ndrs")
    def list_ndrs(
        status: Optional[str] = None,
        brand: Optional[str] = None,
        reason_code: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if brand:
            clauses.append("brand = ?")
            params.append(brand)
        if reason_code:
            clauses.append("reason_code = ?")
            params.append(reason_code)
        if search:
            clauses.append("(awb LIKE ? OR customer_name LIKE ? OR pincode LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with database.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM ndrs {where} ORDER BY created_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return {"items": [dict(r) for r in rows], "count": len(rows)}

    @app.get("/api/conversations")
    def list_conversations(
        state: Optional[str] = None,
        brand: Optional[str] = None,
        language: Optional[str] = None,
        reason_code: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if state:
            clauses.append("c.state = ?")
            params.append(state)
        if brand:
            clauses.append("c.brand = ?")
            params.append(brand)
        if language:
            clauses.append("c.language = ?")
            params.append(language)
        if reason_code:
            clauses.append("c.reason_code = ?")
            params.append(reason_code)
        if search:
            clauses.append(
                "(c.awb LIKE ? OR c.brand LIKE ? OR c.city LIKE ? OR COALESCE(n.customer_name, '') LIKE ? OR COALESCE(n.pincode, '') LIKE ?)"
            )
            like = f"%{search}%"
            params.extend([like, like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with database.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*,
                       n.customer_name,
                       n.customer_phone_masked,
                       n.pincode,
                       n.courier_remark,
                       n.attempt_no,
                       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.conversation_id) AS message_count,
                       (SELECT m.text FROM messages m WHERE m.conversation_id = c.conversation_id ORDER BY m.id DESC LIMIT 1) AS last_message_preview,
                       (SELECT m.sender FROM messages m WHERE m.conversation_id = c.conversation_id ORDER BY m.id DESC LIMIT 1) AS last_sender
                FROM conversations c
                LEFT JOIN ndrs n ON n.ndr_id = c.ndr_id
                {where}
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        return {"items": [dict(r) for r in rows], "count": len(rows)}

    # ── Ops console demo & sandbox connection helpers ─────────────────────────

    @app.post("/api/demo/seed")
    def seed_demo_data() -> Dict[str, Any]:
        seeded = 0
        started: List[str] = []
        for event in DEMO_SEED_EVENTS:
            inserted = ingest_ndr_event(database, event, source="demo")
            with database.connection() as conn:
                existing_conv = conn.execute(
                    "SELECT conversation_id FROM conversations WHERE awb = ?",
                    (event["awb"],),
                ).fetchone()
            if inserted or not existing_conv:
                seeded += 1 if inserted else 0
                if not existing_conv:
                    res = orchestrator.start_conversation_for_awb(event["awb"])
                    started.append(res["conversation_id"])
        return {"ok": True, "seeded_ndrs": seeded, "started_conversations": started}

    @app.post("/api/demo/create-ndr")
    def create_demo_ndr(req: DemoCreateNdrRequest) -> Dict[str, Any]:
        if cfg.tms_api_key:
            tms = orchestrator._tms_client_factory(cfg.tms_api_key)
            try:
                created = tms.create_sandbox_ndr(
                    reason_code=req.reason_code,
                    language=req.language,
                    customer_name=req.customer_name,
                )
                res = orchestrator.start_conversation_for_awb(created["awb"], cfg.tms_api_key)
                return {"source": "tms_sandbox", "awb": created["awb"], **res}
            except TMSError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc

        suffix = uuid.uuid4().hex[:6].upper()
        awb = f"DLVDEMO{suffix}"
        city_pins = {
            "Delhi": "110016",
            "Bengaluru": "560038",
            "Mumbai": "400013",
            "Chennai": "600018",
            "Coimbatore": "641012",
            "Lucknow": "226010",
            "Pune": "411021",
            "Hyderabad": "500037",
        }
        ev = {
            "ndr_id": f"NDRDEMO{suffix}",
            "awb": awb,
            "brand": req.brand,
            "reason_code": req.reason_code,
            "courier_remark": f"Simulated {req.reason_code.lower().replace('_', ' ')}",
            "attempt_no": 1,
            "cod_amount": req.cod_amount,
            "customer": {
                "name": req.customer_name,
                "phone": "9876543210",
                "preferred_language": req.language,
            },
            "address": {
                "line1": "12, Main Road",
                "city": req.city,
                "pincode": city_pins.get(req.city, "560038"),
            },
            "items": [{"sku": "SKUDEMO", "name": "Order Item", "qty": 1}],
        }
        ingest_ndr_event(database, ev, source="demo")
        res = orchestrator.start_conversation_for_awb(awb)
        return {"source": "local_demo", "awb": awb, **res}

    @app.post("/api/demo/connect-sandbox")
    def connect_sandbox(req: ConnectSandboxRequest) -> Dict[str, Any]:
        if req.api_key:
            cfg.tms_api_key = req.api_key.strip()
            return {"ok": True, "tms_connected": True, "tenant_id": "provided_key"}
        try:
            tenant = create_sandbox_tenant(cfg.tms_base_url, req.name)
            cfg.tms_api_key = tenant["api_key"]
            return {
                "ok": True,
                "tms_connected": True,
                "tenant_id": tenant.get("tenant_id"),
                "ndr_events": tenant.get("ndr_events"),
            }
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to connect sandbox: {exc}") from exc

    @app.post("/api/conversations/start")
    def start_conversation(body: Dict[str, Any]) -> Dict[str, Any]:
        awb = body.get("awb")
        if not awb:
            raise HTTPException(status_code=400, detail="awb is required")
        try:
            return orchestrator.start_conversation_for_awb(awb, body.get("tms_api_key"))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/conversations/{conversation_id}")
    def get_conversation(conversation_id: str) -> Dict[str, Any]:
        conv = orchestrator.get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return conv

    @app.post("/api/conversations/{conversation_id}/messages")
    def send_message(conversation_id: str, req: MessageRequest) -> Dict[str, Any]:
        try:
            return orchestrator.process_customer_message(conversation_id, req.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/conversations/{conversation_id}/takeover")
    def takeover(conversation_id: str, req: TakeoverRequest) -> Dict[str, Any]:
        try:
            return orchestrator.set_human_takeover(conversation_id, req.enabled, req.agent_name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/conversations/{conversation_id}/ops-reply")
    def ops_reply(conversation_id: str, req: OpsReplyRequest) -> Dict[str, Any]:
        try:
            return orchestrator.send_ops_reply(conversation_id, req.text, req.agent_name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/conversations/{conversation_id}/remind")
    def remind(conversation_id: str) -> Dict[str, Any]:
        try:
            return orchestrator.send_reminder_or_escalate(conversation_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/shipments/{awb}/timeline")
    def shipment_timeline(awb: str) -> Dict[str, Any]:
        return {"awb": awb, "timeline": database.get_timeline(awb)}

    @app.get("/api/pincodes/{pincode}")
    def check_pincode(pincode: str) -> Dict[str, Any]:
        pin = str(pincode).strip()
        if cfg.tms_api_key:
            tms = orchestrator._tms_client_factory(cfg.tms_api_key)
            try:
                data = tms.check_pincode(pin)
                return {**data, "source": "tms_live"}
            except TMSError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        valid = len(pin) == 6 and pin.isdigit() and not pin.startswith("0")
        return {
            "pincode": pin,
            "valid": valid,
            "serviceable": valid and pin != "999999",
            "source": "local_format_only",
        }

    @app.get("/api/brands")
    def list_brands() -> Dict[str, Any]:
        overrides = database.list_brand_config_records()
        items: List[Dict[str, Any]] = []
        for brand_name, b in DEFAULT_BRAND_CONFIGS.items():
            ov = overrides.get(brand_name)
            if ov:
                items.append({**ov, "customized": True})
            else:
                items.append(
                    {
                        "brand": b.brand,
                        "tone": b.tone,
                        "allowed_actions": list(b.allowed_actions),
                        "languages": list(b.languages),
                        "allow_prepaid_switch": b.allow_prepaid_switch,
                        "max_reminders": b.max_reminders,
                        "ops_note": b.ops_note,
                        "customized": False,
                    }
                )
        for brand_name, ov in overrides.items():
            if brand_name not in DEFAULT_BRAND_CONFIGS:
                items.append({**ov, "customized": True})
        return {"brands": items}

    @app.put("/api/brands/{brand}")
    def update_brand(brand: str, req: BrandConfigUpdateRequest) -> Dict[str, Any]:
        valid_tones = {"friendly", "concise", "formal", "warm"}
        if req.tone not in valid_tones:
            raise HTTPException(status_code=400, detail=f"tone must be one of {sorted(valid_tones)}")
        saved = database.upsert_brand_config(
            brand=brand,
            tone=req.tone,
            allowed_actions=req.allowed_actions,
            languages=req.languages,
            allow_prepaid_switch=req.allow_prepaid_switch,
            max_reminders=req.max_reminders,
            ops_note=req.ops_note,
        )
        return {**saved, "customized": True}

    @app.get("/api/eval/report")
    def eval_report() -> Dict[str, Any]:
        report_path = Path(__file__).resolve().parents[1] / "eval" / "latest_report.json"
        if not report_path.exists():
            raise HTTPException(status_code=404, detail="Eval report not found; run eval/run_eval.py first")
        return json.loads(report_path.read_text(encoding="utf-8"))

    # ── Bonus: Outbound voice-call escalation queue ───────────────────────────

    @app.get("/api/voice-calls")
    def list_voice_calls(status: Optional[str] = None) -> Dict[str, Any]:
        items = database.list_voice_calls(status=status)
        return {"items": items, "count": len(items)}

    @app.post("/api/conversations/{conversation_id}/voice-call")
    def queue_voice_call(conversation_id: str) -> Dict[str, Any]:
        try:
            return orchestrator.queue_voice_escalation(conversation_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/voice-calls/{call_id}/simulate")
    def simulate_voice_call(call_id: str, req: VoiceSimulateRequest) -> Dict[str, Any]:
        allowed = {"answered_reattempt", "answered_prepaid", "no_answer", "customer_refused"}
        if req.outcome not in allowed:
            raise HTTPException(status_code=400, detail=f"outcome must be one of {sorted(allowed)}")
        try:
            return orchestrator.complete_voice_escalation(call_id, outcome=req.outcome)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/metrics")
    def metrics() -> Dict[str, Any]:
        with database.connection() as conn:
            convs = conn.execute("SELECT * FROM conversations").fetchall()
            total_cost = conn.execute("SELECT COALESCE(SUM(cost_inr), 0) AS c FROM cost_logs").fetchone()["c"]

        contacted = len(convs)
        resolved = sum(1 for c in convs if c["state"] == "resolved")
        rescued = sum(
            1
            for c in convs
            if c["state"] == "resolved"
            and c["outcome_action"] in {"reattempt", "address_update", "prepaid"}
        )
        rto = sum(1 for c in convs if c["outcome_action"] == "rto")
        opted_out = sum(1 for c in convs if c["state"] == "opted_out")
        escalated = sum(1 for c in convs if c["state"] == "escalated")
        abusive_closed = sum(1 for c in convs if c["state"] == "closed_abusive")

        resolve_seconds: List[float] = []
        for c in convs:
            if c["first_contact_at"] and c["resolved_at"]:
                t0 = _parse_iso(c["first_contact_at"])
                t1 = _parse_iso(c["resolved_at"])
                if t0 and t1:
                    resolve_seconds.append(max(0.0, (t1 - t0).total_seconds()))

        median_ttr = statistics.median(resolve_seconds) if resolve_seconds else 0.0
        cost_per_rescued = (float(total_cost) / rescued) if rescued > 0 else 0.0
        return {
            "contacted": contacted,
            "resolved": resolved,
            "rescued": rescued,
            "rescued_pct": round((rescued / contacted) * 100.0, 1) if contacted else 0.0,
            "rto": rto,
            "opted_out": opted_out,
            "escalated": escalated,
            "abusive_closed": abusive_closed,
            "median_time_to_resolve_sec": round(median_ttr, 2),
            "total_cost_inr": round(float(total_cost), 2),
            "cost_per_rescued_inr": round(cost_per_rescued, 2),
            "estimated_rto_savings_inr": rescued * 175,
            "voice_calls_queued": len(database.list_voice_calls(status="queued")),
        }

    return app


app = create_app()
