"""Conversation orchestrator (M4): coordinates agent turns, TMS write-backs, timeline, and reminders."""

from __future__ import annotations

import json
import uuid
from typing import Any, Callable, Dict, List, Optional

from .agent import (
    NDRConversationAgent,
    build_opening_message,
    build_ops_handoff_message,
    build_reminder_message,
    build_voice_call_script,
    pick_initial_language,
)
from .config import BrandConfig, Settings, get_brand_config
from .db import Database, utc_now_iso
from .poller import ingest_ndr_event
from .safety import mask_pii
from .tms_client import TMSClient, TMSError


class Orchestrator:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        tms_client_factory: Optional[Callable[[Optional[str]], TMSClient]] = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.agent = NDRConversationAgent(settings)
        self._tms_client_factory = tms_client_factory or self._default_tms_factory
        # Keep per-eval-conversation api key in memory (never log raw keys!)
        self._conv_api_keys: Dict[str, str] = {}

    def _default_tms_factory(self, api_key: Optional[str] = None) -> TMSClient:
        return TMSClient(
            base_url=self.settings.tms_base_url,
            api_key=api_key or self.settings.tms_api_key,
            db=self.db,
            rate_limit_per_min=self.settings.tms_rate_limit_per_min,
            max_retries=self.settings.tms_max_retries,
            timeout_seconds=self.settings.tms_timeout_seconds,
        )

    def resolve_brand_config(self, brand: Optional[str]) -> BrandConfig:
        base = get_brand_config(brand)
        if not brand:
            return base
        override = self.db.get_brand_config_record(brand)
        if not override:
            return base
        return BrandConfig(
            brand=override["brand"],
            tone=override["tone"],
            allowed_actions=override["allowed_actions"],
            languages=override["languages"],
            allow_prepaid_switch=override["allow_prepaid_switch"],
            max_reminders=override["max_reminders"],
            ops_note=override["ops_note"],
        )

    def _get_tms_for_conv(
        self, conversation_id: str, api_key_override: Optional[str] = None
    ) -> TMSClient:
        key = api_key_override or self._conv_api_keys.get(conversation_id) or self.settings.tms_api_key
        return self._tms_client_factory(key)

    def _save_message(
        self,
        conversation_id: str,
        sender: str,
        text: str,
        language: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        masked = mask_pii(text, mask_address=True)
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO messages (conversation_id, sender, text, masked_text, language, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    sender,
                    text,
                    masked,
                    language,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if not row:
                return None
            msgs = conn.execute(
                "SELECT id, sender, text, masked_text, language, metadata_json, created_at "
                "FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
        conv = dict(row)
        conv["pending_action"] = (
            json.loads(conv["pending_action_json"]) if conv.get("pending_action_json") else None
        )
        conv["outcome_payload"] = (
            json.loads(conv["outcome_payload_json"]) if conv.get("outcome_payload_json") else None
        )
        conv["messages"] = [
            {
                **dict(m),
                "metadata": json.loads(dict(m)["metadata_json"] or "{}"),
            }
            for m in msgs
        ]
        return conv

    def start_conversation_for_awb(
        self, awb: str, tms_api_key: Optional[str] = None
    ) -> Dict[str, Any]:
        """Fetch NDR from TMS if needed, persist, and send opening WhatsApp message."""
        # Track whether this conversation is backed by a real TMS key or local demo mode
        effective_key = tms_api_key or self.settings.tms_api_key
        has_custom_factory = self._tms_client_factory != self._default_tms_factory
        ndr_event: Optional[Dict[str, Any]] = None

        if effective_key or has_custom_factory:
            tms = self._tms_client_factory(tms_api_key)
            ndr_event = tms.get_ndr_by_awb(awb)

        if ndr_event is None:
            # Fallback to local DB if already ingested (e.g., seeded/local demo NDR)
            with self.db.connection() as conn:
                row = conn.execute(
                    "SELECT raw_json FROM ndrs WHERE awb = ? ORDER BY created_at DESC LIMIT 1",
                    (awb,),
                ).fetchone()
                if row:
                    ndr_event = json.loads(row["raw_json"])
        if ndr_event is None:
            raise ValueError(f"NDR event not found for AWB {awb}")

        ingest_ndr_event(self.db, ndr_event, source="eval" if tms_api_key else "api")

        conv_id = f"conv_{uuid.uuid4().hex[:12]}"
        if tms_api_key:
            self._conv_api_keys[conv_id] = tms_api_key

        customer = ndr_event.get("customer") or {}
        address = ndr_event.get("address") or {}
        lang = pick_initial_language(customer.get("preferred_language"), address.get("city"))
        reason_code = ndr_event.get("reason_code", "CUSTOMER_NOT_REACHABLE")
        now = utc_now_iso()
        key_ref = "custom" if tms_api_key else ("default" if (effective_key or has_custom_factory) else "local_demo")

        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO conversations (
                    conversation_id, awb, ndr_id, brand, reason_code, language, city,
                    cod_amount, state, reminder_count, human_takeover, tms_api_key_ref,
                    created_at, updated_at, first_contact_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'awaiting_customer', 0, 0, ?, ?, ?, ?)
                """,
                (
                    conv_id,
                    awb,
                    ndr_event.get("ndr_id"),
                    ndr_event.get("brand"),
                    reason_code,
                    lang,
                    address.get("city"),
                    float(ndr_event.get("cod_amount", 0)),
                    key_ref,
                    now,
                    now,
                    now,
                ),
            )

        # Respect prior opt-out
        if self.db.is_opted_out(awb):
            with self.db.connection() as conn:
                conn.execute(
                    "UPDATE conversations SET state='opted_out', updated_at=? WHERE conversation_id=?",
                    (utc_now_iso(), conv_id),
                )
            self.db.add_timeline_event(
                awb=awb,
                conversation_id=conv_id,
                event_type="OUTREACH_SUPPRESSED_OPT_OUT",
                detail="Skipped opening message because shipment is opted out.",
            )
            return {"conversation_id": conv_id, "messages": []}

        opening = build_opening_message(
            reason_code=reason_code,
            awb=awb,
            brand=ndr_event.get("brand"),
            cod_amount=float(ndr_event.get("cod_amount", 0)),
            language=lang,
            address_line1=address.get("line1"),
            city=address.get("city"),
        )
        self._save_message(conv_id, "agent", opening, language=lang, metadata={"kind": "opening"})
        self.db.log_cost(
            channel="whatsapp",
            cost_inr=self.settings.whatsapp_msg_cost_inr,
            conversation_id=conv_id,
            awb=awb,
            provider="whatsapp_template",
        )
        self.db.add_timeline_event(
            awb=awb,
            conversation_id=conv_id,
            event_type="CONVERSATION_STARTED",
            detail=f"Sent opening message ({reason_code}, lang={lang})",
            payload={"language": lang, "reason_code": reason_code},
        )
        return {"conversation_id": conv_id, "messages": [{"text": opening}]}

    def process_customer_message(
        self, conversation_id: str, text: str
    ) -> Dict[str, Any]:
        conv = self.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")

        self._save_message(conversation_id, "customer", text, language=conv.get("language"))
        self.db.add_timeline_event(
            awb=conv["awb"],
            conversation_id=conversation_id,
            event_type="CUSTOMER_MESSAGE",
            detail=mask_pii(text, mask_address=True)[:160],
        )

        # If a human ops agent has taken over, do not auto-reply
        if conv.get("human_takeover"):
            return {"messages": []}

        is_local_demo = conv.get("tms_api_key_ref") == "local_demo" and not self.settings.tms_api_key
        if is_local_demo:
            def _local_pin_check(pin: str) -> Dict[str, Any]:
                digits = str(pin).strip()
                valid = len(digits) == 6 and digits.isdigit() and not digits.startswith("0")
                return {"pincode": digits, "valid": valid, "serviceable": valid and digits != "999999"}

            check_pin_fn = _local_pin_check
            tms = None
        else:
            tms = self._get_tms_for_conv(conversation_id)
            check_pin_fn = tms.check_pincode

        brand_cfg = self.resolve_brand_config(conv.get("brand"))
        result = self.agent.handle_customer_turn(
            text=text,
            conversation=conv,
            check_pincode_fn=check_pin_fn,
            brand_config=brand_cfg,
        )

        if result.cost_inr > 0:
            self.db.log_cost(
                channel="llm",
                cost_inr=result.cost_inr,
                conversation_id=conversation_id,
                awb=conv["awb"],
                provider=result.llm_provider,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )

        # Execute TMS write-back idempotently if confirmed / opt-out
        write_error: Optional[str] = None
        write_resp: Optional[Dict[str, Any]] = None
        if result.execute_action:
            action = result.execute_action["action"]
            payload = result.execute_action.get("payload") or {}
            audit_payload = dict(payload)
            if action == "address_update" and audit_payload.get("line1"):
                audit_payload["line1"] = mask_pii(str(audit_payload["line1"]), mask_address=True)
            if is_local_demo:
                idem_key, _ = TMSClient.build_idempotency_key(conv["awb"], action, payload)
                self.db.add_timeline_event(
                    awb=conv["awb"],
                    conversation_id=conversation_id,
                    event_type="TMS_WRITE_SUCCEEDED",
                    detail=f"[DEMO] {action} recorded locally",
                    payload={
                        "action": action,
                        "payload": audit_payload,
                        "idempotency_key": idem_key,
                        "demo_mode": True,
                    },
                )
                if action == "opt_out":
                    self.db.record_opt_out(conv["awb"])
            else:
                try:
                    assert tms is not None
                    write_resp = self._execute_tms_write(tms, conv["awb"], conversation_id, action, payload)
                    if action == "opt_out":
                        self.db.record_opt_out(conv["awb"])
                except TMSError as exc:
                    write_error = str(exc)
                    self.db.add_timeline_event(
                        awb=conv["awb"],
                        conversation_id=conversation_id,
                        event_type="TMS_WRITE_FAILED",
                        detail=f"{action} failed: {exc}",
                        payload={"action": action, "status_code": exc.status_code},
                    )

        now = utc_now_iso()
        new_state = "escalated" if write_error else result.next_state
        resolved_at = now if new_state in {"resolved", "opted_out", "closed_abusive"} else conv.get("resolved_at")
        outcome_action = result.execute_action["action"] if (result.execute_action and not write_error) else conv.get("outcome_action")
        outcome_payload_json = (
            json.dumps(result.execute_action.get("payload") or {}, ensure_ascii=False)
            if (result.execute_action and not write_error)
            else conv.get("outcome_payload_json")
        )

        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE conversations
                SET language = ?,
                    state = ?,
                    pending_action_json = ?,
                    outcome_action = ?,
                    outcome_payload_json = ?,
                    updated_at = ?,
                    resolved_at = ?
                WHERE conversation_id = ?
                """,
                (
                    result.language,
                    new_state,
                    json.dumps(result.pending_action, ensure_ascii=False) if result.pending_action else None,
                    outcome_action,
                    outcome_payload_json,
                    now,
                    resolved_at,
                    conversation_id,
                ),
            )
            if new_state == "resolved" and outcome_action:
                conn.execute(
                    "UPDATE ndrs SET status='closed', updated_at=? WHERE awb=?",
                    (now, conv["awb"]),
                )

        replies = list(result.replies)
        if write_error:
            replies = [
                f"We noted your request for order {conv['awb']}, but our transport system is temporarily unavailable. "
                "Our operations team has been alerted to complete this shortly."
            ]
        elif (
            write_resp
            and result.execute_action
            and result.execute_action.get("action") == "prepaid"
            and write_resp.get("payment_link")
            and replies
        ):
            replies[-1] = f"{replies[-1]} Payment link: {write_resp['payment_link']}"

        for r in replies:
            self._save_message(
                conversation_id,
                "agent",
                r,
                language=result.language,
                metadata={"detected_action": result.detected_action},
            )
            self.db.log_cost(
                channel="whatsapp",
                cost_inr=self.settings.whatsapp_msg_cost_inr,
                conversation_id=conversation_id,
                awb=conv["awb"],
                provider="whatsapp_session",
            )

        if result.detected_action:
            self.db.add_timeline_event(
                awb=conv["awb"],
                conversation_id=conversation_id,
                event_type=f"AGENT_{result.detected_action.upper()}",
                detail=f"state={new_state}, lang={result.language}",
                payload=result.metadata,
            )

        return {"messages": [{"text": r} for r in replies]}

    def _execute_tms_write(
        self,
        tms: TMSClient,
        awb: str,
        conversation_id: str,
        action: str,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        if action == "reattempt":
            resp = tms.schedule_reattempt(
                awb,
                payload["date"],
                payload["slot"],
                payload.get("note", "Rescheduled via WhatsApp NDR agent"),
            )
        elif action == "address_update":
            resp = tms.update_address(
                awb,
                payload["line1"],
                payload.get("landmark", ""),
                payload.get("city", ""),
                payload["pincode"],
            )
        elif action == "prepaid":
            resp = tms.switch_to_prepaid(awb)
        elif action == "rto":
            resp = tms.confirm_rto(awb, payload.get("reason", "customer_refused"))
        elif action == "opt_out":
            resp = tms.opt_out(awb)
        else:
            raise ValueError(f"Unsupported TMS action: {action}")

        audit_payload = dict(payload)
        if action == "address_update" and audit_payload.get("line1"):
            audit_payload["line1"] = mask_pii(str(audit_payload["line1"]), mask_address=True)
        flags = []
        if resp.get("_idempotent_replay"):
            flags.append("replayed")
        if resp.get("recovered"):
            flags.append("recovered")
        flag_str = f" ({', '.join(flags)})" if flags else ""
        self.db.add_timeline_event(
            awb=awb,
            conversation_id=conversation_id,
            event_type="TMS_WRITE_SUCCEEDED",
            detail=f"{action} succeeded{flag_str}",
            payload={
                "action": action,
                "payload": audit_payload,
                "idempotency_key": resp.get("_idempotency_key"),
                "replayed": bool(resp.get("_idempotent_replay")),
                "recovered": bool(resp.get("recovered")),
            },
        )
        return resp

    def send_reminder_or_escalate(self, conversation_id: str) -> Dict[str, Any]:
        """Enforce strictly 1 reminder for no-reply, then hand off to Gurugram ops."""
        conv = self.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")
        if conv["state"] in {"resolved", "opted_out", "closed_abusive", "escalated"}:
            return {"status": conv["state"], "messages": []}

        lang = conv.get("language") or "en"
        if int(conv.get("reminder_count", 0)) < 1:
            msg = build_reminder_message(lang, conv["awb"], conv.get("brand"))
            self._save_message(conversation_id, "agent", msg, language=lang, metadata={"kind": "reminder"})
            self.db.log_cost(
                channel="whatsapp",
                cost_inr=self.settings.whatsapp_msg_cost_inr,
                conversation_id=conversation_id,
                awb=conv["awb"],
                provider="whatsapp_reminder",
            )
            with self.db.connection() as conn:
                conn.execute(
                    "UPDATE conversations SET reminder_count = reminder_count + 1, updated_at = ? WHERE conversation_id = ?",
                    (utc_now_iso(), conversation_id),
                )
            self.db.add_timeline_event(
                awb=conv["awb"],
                conversation_id=conversation_id,
                event_type="REMINDER_SENT",
                detail="Sent single follow-up reminder for no-reply.",
            )
            return {"status": "reminded", "messages": [{"text": msg}]}

        # Already reminded once → escalate to ops desk + queue outbound voice call (no WhatsApp spam!)
        handoff = build_ops_handoff_message(lang, conv["awb"], self.settings.ops_support_phone)
        self._save_message(conversation_id, "system", handoff, language=lang, metadata={"kind": "ops_handoff"})
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE conversations SET state='escalated', updated_at=? WHERE conversation_id=?",
                (utc_now_iso(), conversation_id),
            )
        voice_call = self.queue_voice_escalation(conversation_id)
        self.db.add_timeline_event(
            awb=conv["awb"],
            conversation_id=conversation_id,
            event_type="ESCALATED_TO_OPS",
            detail=f"No reply after 1 reminder; queued for ops desk & outbound voice call ({voice_call['call_id']}).",
            payload={"voice_call_id": voice_call["call_id"]},
        )
        return {"status": "escalated", "voice_call": voice_call, "messages": [{"text": handoff}]}

    def queue_voice_escalation(self, conversation_id: str) -> Dict[str, Any]:
        conv = self.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")
        lang = conv.get("language") or "en"
        script = build_voice_call_script(
            lang, conv["awb"], conv.get("brand"), float(conv.get("cod_amount", 0))
        )
        call_id = f"vc_{uuid.uuid4().hex[:10]}"
        call = self.db.queue_voice_call(
            call_id=call_id,
            conversation_id=conversation_id,
            awb=conv["awb"],
            brand=conv.get("brand"),
            language=lang,
            script=script,
        )
        self.db.add_timeline_event(
            awb=conv["awb"],
            conversation_id=conversation_id,
            event_type="VOICE_CALL_QUEUED",
            detail=f"Outbound voice call {call['call_id']} queued ({lang}).",
            payload={"call_id": call["call_id"], "language": lang},
        )
        return call

    def complete_voice_escalation(
        self, call_id: str, outcome: str = "answered_reattempt"
    ) -> Dict[str, Any]:
        cost_inr = 1.80 if outcome != "no_answer" else 0.35
        updated = self.db.complete_voice_call(call_id, outcome=outcome, cost_inr=cost_inr)
        if not updated:
            raise KeyError(f"Voice call {call_id} not found")
        self.db.log_cost(
            channel="voice",
            cost_inr=cost_inr,
            conversation_id=updated["conversation_id"],
            awb=updated["awb"],
            provider="voice_simulator",
        )
        self.db.add_timeline_event(
            awb=updated["awb"],
            conversation_id=updated["conversation_id"],
            event_type="VOICE_CALL_COMPLETED",
            detail=f"Outbound voice call {call_id} completed (outcome={outcome}, cost=₹{cost_inr:.2f}).",
            payload={"call_id": call_id, "outcome": outcome, "cost_inr": cost_inr},
        )
        if outcome in {"answered_reattempt", "answered_prepaid"}:
            with self.db.connection() as conn:
                conn.execute(
                    "UPDATE conversations SET state='resolved', outcome_action=?, resolved_at=?, updated_at=? WHERE conversation_id=?",
                    (
                        "reattempt" if outcome == "answered_reattempt" else "prepaid",
                        utc_now_iso(),
                        utc_now_iso(),
                        updated["conversation_id"],
                    ),
                )
        return updated

    def set_human_takeover(
        self, conversation_id: str, enabled: bool, agent_name: str = "Gurugram Ops"
    ) -> Dict[str, Any]:
        conv = self.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")
        new_state = "human_takeover" if enabled else "awaiting_customer"
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE conversations
                SET human_takeover = ?, assigned_agent = ?, state = ?, updated_at = ?
                WHERE conversation_id = ?
                """,
                (1 if enabled else 0, agent_name if enabled else None, new_state, utc_now_iso(), conversation_id),
            )
        self.db.add_timeline_event(
            awb=conv["awb"],
            conversation_id=conversation_id,
            event_type="HUMAN_TAKEOVER" if enabled else "BOT_RESUMED",
            detail=f"{agent_name} {'took over' if enabled else 'resumed AI for'} conversation.",
        )
        return {"conversation_id": conversation_id, "human_takeover": enabled, "state": new_state}

    def send_ops_reply(
        self, conversation_id: str, text: str, agent_name: str = "Gurugram Ops"
    ) -> Dict[str, Any]:
        conv = self.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")
        self._save_message(
            conversation_id, "human_ops", text, language=conv.get("language"), metadata={"agent": agent_name}
        )
        self.db.add_timeline_event(
            awb=conv["awb"],
            conversation_id=conversation_id,
            event_type="HUMAN_OPS_REPLY",
            detail=mask_pii(text, mask_address=True)[:160],
        )
        return {"conversation_id": conversation_id, "messages": [{"text": text}]}
