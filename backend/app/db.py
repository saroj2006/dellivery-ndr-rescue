"""SQLite persistence layer for NDRs, conversations, timelines, idempotency, and costs."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS ndrs (
    ndr_id TEXT PRIMARY KEY,
    awb TEXT NOT NULL,
    brand TEXT,
    reason_code TEXT NOT NULL,
    courier_remark TEXT,
    attempt_no INTEGER DEFAULT 1,
    attempted_at TEXT,
    payment_mode TEXT DEFAULT 'COD',
    cod_amount REAL DEFAULT 0,
    customer_name TEXT,
    customer_phone_masked TEXT,
    customer_phone_hash TEXT,
    preferred_language TEXT,
    address_line1 TEXT,
    city TEXT,
    pincode TEXT,
    items_json TEXT DEFAULT '[]',
    status TEXT DEFAULT 'open',
    raw_json TEXT DEFAULT '{}',
    source TEXT DEFAULT 'poll',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ndrs_awb ON ndrs(awb);
CREATE INDEX IF NOT EXISTS idx_ndrs_status ON ndrs(status);
CREATE INDEX IF NOT EXISTS idx_ndrs_brand ON ndrs(brand);

CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    awb TEXT NOT NULL,
    ndr_id TEXT,
    brand TEXT,
    reason_code TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    city TEXT,
    cod_amount REAL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'awaiting_customer',
    -- awaiting_customer | awaiting_pincode | awaiting_address | awaiting_confirmation
    -- resolved | opted_out | closed_abusive | escalated | human_takeover
    pending_action_json TEXT,
    outcome_action TEXT,
    outcome_payload_json TEXT,
    reminder_count INTEGER DEFAULT 0,
    human_takeover INTEGER DEFAULT 0,
    assigned_agent TEXT,
    tms_api_key_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    first_contact_at TEXT,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_conv_awb ON conversations(awb);
CREATE INDEX IF NOT EXISTS idx_conv_state ON conversations(state);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    sender TEXT NOT NULL, -- agent | customer | human_ops | system
    text TEXT NOT NULL,
    masked_text TEXT NOT NULL,
    language TEXT,
    metadata_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id)
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id);

CREATE TABLE IF NOT EXISTS timeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    awb TEXT NOT NULL,
    conversation_id TEXT,
    event_type TEXT NOT NULL,
    detail TEXT NOT NULL,
    payload_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_timeline_awb ON timeline_events(awb);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key TEXT PRIMARY KEY,
    awb TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL, -- pending | succeeded | failed
    response_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_idem_logical
    ON idempotency_keys(awb, action, payload_hash);

CREATE TABLE IF NOT EXISTS opt_outs (
    awb TEXT PRIMARY KEY,
    phone_hash TEXT,
    reason TEXT DEFAULT 'customer_stop',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cost_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT,
    awb TEXT,
    channel TEXT NOT NULL, -- llm | whatsapp | voice
    provider TEXT,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    cost_inr REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cost_conv ON cost_logs(conversation_id);

CREATE TABLE IF NOT EXISTS brand_configs (
    brand TEXT PRIMARY KEY,
    tone TEXT NOT NULL DEFAULT 'friendly',
    allowed_actions_json TEXT NOT NULL,
    languages_json TEXT NOT NULL,
    allow_prepaid_switch INTEGER NOT NULL DEFAULT 1,
    max_reminders INTEGER NOT NULL DEFAULT 1,
    ops_note TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS voice_calls (
    call_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    awb TEXT NOT NULL,
    brand TEXT,
    language TEXT NOT NULL DEFAULT 'en',
    status TEXT NOT NULL DEFAULT 'queued', -- queued | completed | failed
    script TEXT NOT NULL,
    outcome TEXT, -- answered_reattempt | answered_prepaid | no_answer | customer_refused
    cost_inr REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_voice_conv ON voice_calls(conversation_id);
CREATE INDEX IF NOT EXISTS idx_voice_status ON voice_calls(status);
"""


class Database:
    """Thread-safe SQLite database wrapper."""

    def __init__(self, path: str = "./app.db") -> None:
        self.path = path
        self._lock = threading.RLock()
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Keep a persistent connection when using :memory:
        self._shared_conn: Optional[sqlite3.Connection] = None
        if path == ":memory:":
            self._shared_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._shared_conn.row_factory = sqlite3.Row
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._shared_conn is not None:
            return self._shared_conn
        conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                if self._shared_conn is None:
                    conn.close()

    def init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)

    def add_timeline_event(
        self,
        awb: str,
        event_type: str,
        detail: str,
        conversation_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO timeline_events (awb, conversation_id, event_type, detail, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    awb,
                    conversation_id,
                    event_type,
                    detail,
                    json.dumps(payload or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def get_timeline(self, awb: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM timeline_events WHERE awb = ? ORDER BY id ASC",
                (awb,),
            ).fetchall()
        result: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
            result.append(item)
        return result

    def log_cost(
        self,
        channel: str,
        cost_inr: float,
        conversation_id: Optional[str] = None,
        awb: Optional[str] = None,
        provider: str = "deterministic",
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO cost_logs (conversation_id, awb, channel, provider, input_tokens, output_tokens, cost_inr, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    awb,
                    channel,
                    provider,
                    input_tokens,
                    output_tokens,
                    cost_inr,
                    utc_now_iso(),
                ),
            )

    def is_opted_out(self, awb: str, phone_hash: Optional[str] = None) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM opt_outs WHERE awb = ?", (awb,)
            ).fetchone()
            if row:
                return True
            if phone_hash:
                row = conn.execute(
                    "SELECT 1 FROM opt_outs WHERE phone_hash = ?", (phone_hash,)
                ).fetchone()
                if row:
                    return True
        return False

    def record_opt_out(
        self, awb: str, phone_hash: Optional[str] = None, reason: str = "customer_stop"
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO opt_outs (awb, phone_hash, reason, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (awb, phone_hash, reason, utc_now_iso()),
            )

    def upsert_brand_config(
        self,
        *,
        brand: str,
        tone: str,
        allowed_actions: List[str],
        languages: List[str],
        allow_prepaid_switch: bool = True,
        max_reminders: int = 1,
        ops_note: str = "",
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO brand_configs (
                    brand, tone, allowed_actions_json, languages_json,
                    allow_prepaid_switch, max_reminders, ops_note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    brand,
                    tone,
                    json.dumps(allowed_actions),
                    json.dumps(languages),
                    1 if allow_prepaid_switch else 0,
                    max(0, min(1, int(max_reminders))),
                    ops_note,
                    now,
                ),
            )
        return {
            "brand": brand,
            "tone": tone,
            "allowed_actions": allowed_actions,
            "languages": languages,
            "allow_prepaid_switch": bool(allow_prepaid_switch),
            "max_reminders": max(0, min(1, int(max_reminders))),
            "ops_note": ops_note,
            "updated_at": now,
        }

    def get_brand_config_record(self, brand: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM brand_configs WHERE brand = ?", (brand,)
            ).fetchone()
        if not row:
            return None
        return {
            "brand": row["brand"],
            "tone": row["tone"],
            "allowed_actions": json.loads(row["allowed_actions_json"] or "[]"),
            "languages": json.loads(row["languages_json"] or "[]"),
            "allow_prepaid_switch": bool(row["allow_prepaid_switch"]),
            "max_reminders": int(row["max_reminders"]),
            "ops_note": row["ops_note"] or "",
            "updated_at": row["updated_at"],
        }

    def list_brand_config_records(self) -> Dict[str, Dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM brand_configs").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            out[row["brand"]] = {
                "brand": row["brand"],
                "tone": row["tone"],
                "allowed_actions": json.loads(row["allowed_actions_json"] or "[]"),
                "languages": json.loads(row["languages_json"] or "[]"),
                "allow_prepaid_switch": bool(row["allow_prepaid_switch"]),
                "max_reminders": int(row["max_reminders"]),
                "ops_note": row["ops_note"] or "",
                "updated_at": row["updated_at"],
            }
        return out

    def queue_voice_call(
        self,
        *,
        call_id: str,
        conversation_id: str,
        awb: str,
        brand: Optional[str],
        language: str,
        script: str,
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT * FROM voice_calls WHERE conversation_id = ? AND status = 'queued'",
                (conversation_id,),
            ).fetchone()
            if existing:
                return dict(existing)
            conn.execute(
                """
                INSERT INTO voice_calls (
                    call_id, conversation_id, awb, brand, language,
                    status, script, outcome, cost_inr, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, NULL, 0, ?, NULL)
                """,
                (call_id, conversation_id, awb, brand, language, script, now),
            )
            row = conn.execute(
                "SELECT * FROM voice_calls WHERE call_id = ?", (call_id,)
            ).fetchone()
        return dict(row)

    def list_voice_calls(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM voice_calls WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM voice_calls ORDER BY created_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def complete_voice_call(
        self, call_id: str, outcome: str, cost_inr: float = 1.8
    ) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM voice_calls WHERE call_id = ?", (call_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE voice_calls
                SET status = 'completed', outcome = ?, cost_inr = ?, completed_at = ?
                WHERE call_id = ?
                """,
                (outcome, cost_inr, now, call_id),
            )
            updated = conn.execute(
                "SELECT * FROM voice_calls WHERE call_id = ?", (call_id,)
            ).fetchone()
        return dict(updated)
