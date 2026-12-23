"""NDR ingestion via paginated TMS polling and webhook receiver."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .db import Database, utc_now_iso
from .safety import hash_phone, mask_phone_display
from .tms_client import TMSClient


def ingest_ndr_event(
    db: Database, event: Dict[str, Any], *, source: str = "poll"
) -> bool:
    """Upsert a single NDR event into SQLite. Returns True if newly inserted."""
    ndr_id = event.get("ndr_id") or f"NDR-{event.get('awb', 'UNKNOWN')}"
    awb = event.get("awb")
    if not awb:
        return False

    customer = event.get("customer") or {}
    address = event.get("address") or {}
    phone_raw = customer.get("phone")
    phone_masked = mask_phone_display(phone_raw)
    phone_hash = hash_phone(phone_raw)
    now = utc_now_iso()

    # Never store raw phone numbers in the database row
    sanitized = dict(event)
    if "customer" in sanitized and isinstance(sanitized["customer"], dict):
        sanitized_customer = dict(sanitized["customer"])
        sanitized_customer["phone"] = phone_masked
        sanitized["customer"] = sanitized_customer

    with db.connection() as conn:
        existing = conn.execute(
            "SELECT ndr_id FROM ndrs WHERE ndr_id = ?", (ndr_id,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE ndrs
                SET status = COALESCE(?, status),
                    attempt_no = COALESCE(?, attempt_no),
                    updated_at = ?
                WHERE ndr_id = ?
                """,
                (event.get("status"), event.get("attempt_no"), now, ndr_id),
            )
            return False

        conn.execute(
            """
            INSERT INTO ndrs (
                ndr_id, awb, brand, reason_code, courier_remark, attempt_no,
                attempted_at, payment_mode, cod_amount, customer_name,
                customer_phone_masked, customer_phone_hash, preferred_language,
                address_line1, city, pincode, items_json, status, raw_json,
                source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ndr_id,
                awb,
                event.get("brand"),
                event.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                event.get("courier_remark"),
                int(event.get("attempt_no", 1)),
                event.get("attempted_at"),
                event.get("payment_mode", "COD"),
                float(event.get("cod_amount", 0)),
                customer.get("name"),
                phone_masked,
                phone_hash,
                customer.get("preferred_language"),
                address.get("line1"),
                address.get("city"),
                address.get("pincode"),
                json.dumps(event.get("items") or [], ensure_ascii=False),
                event.get("status", "open"),
                json.dumps(sanitized, ensure_ascii=False),
                source,
                now,
                now,
            ),
        )

    db.add_timeline_event(
        awb=awb,
        event_type="NDR_INGESTED",
        detail=f"{event.get('reason_code')} (source={source}, attempt={event.get('attempt_no', 1)})",
        payload={
            "ndr_id": ndr_id,
            "reason_code": event.get("reason_code"),
            "courier_remark": event.get("courier_remark"),
            "source": source,
        },
    )
    return True


def poll_tms_ndrs(
    db: Database,
    tms: TMSClient,
    *,
    status: str = "open",
    per_page: int = 50,
    max_pages: Optional[int] = None,
) -> Dict[str, Any]:
    """Poll paginated NDR feed from TMS and persist new events."""
    seen = 0
    inserted = 0
    inserted_awbs: List[str] = []

    for event in tms.iter_all_ndrs(
        status=status, per_page=per_page, max_pages=max_pages
    ):
        seen += 1
        if ingest_ndr_event(db, event, source="poll"):
            inserted += 1
            if event.get("awb"):
                inserted_awbs.append(event["awb"])

    with db.connection() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO sync_state (key, value, updated_at)
            VALUES ('last_ndr_poll', ?, ?)
            """,
            (json.dumps({"seen": seen, "inserted": inserted}), utc_now_iso()),
        )

    return {"seen": seen, "inserted": inserted, "inserted_awbs": inserted_awbs}
