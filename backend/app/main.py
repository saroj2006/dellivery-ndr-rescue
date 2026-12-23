"""FastAPI application exposing eval hooks, TMS webhooks, chat API, and ops console endpoints."""

from __future__ import annotations

import statistics
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .config import DEFAULT_BRAND_CONFIGS, Settings, get_settings
from .db import Database
from .orchestrator import Orchestrator
from .poller import ingest_ndr_event, poll_tms_ndrs
from .tms_client import TMSClient, TMSError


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

    app = FastAPI(title="Dellivery NDR Rescue API", version="0.2.0")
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

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "eval_hooks_enabled": cfg.enable_eval_hooks,
            "tms_base_url": cfg.tms_base_url,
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
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if state:
            clauses.append("state = ?")
            params.append(state)
        if brand:
            clauses.append("brand = ?")
            params.append(brand)
        if language:
            clauses.append("language = ?")
            params.append(language)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with database.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM conversations {where} ORDER BY updated_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return {"items": [dict(r) for r in rows], "count": len(rows)}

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
        if not cfg.tms_api_key:
            raise HTTPException(status_code=400, detail="TMS_API_KEY is not configured")
        tms = orchestrator._tms_client_factory(cfg.tms_api_key)
        try:
            return tms.check_pincode(pincode)
        except TMSError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/brands")
    def list_brands() -> Dict[str, Any]:
        return {
            "brands": [
                {
                    "brand": b.brand,
                    "tone": b.tone,
                    "allowed_actions": b.allowed_actions,
                    "languages": b.languages,
                    "allow_prepaid_switch": b.allow_prepaid_switch,
                    "max_reminders": b.max_reminders,
                    "ops_note": b.ops_note,
                }
                for b in DEFAULT_BRAND_CONFIGS.values()
            ]
        }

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
        }

    return app


app = create_app()
