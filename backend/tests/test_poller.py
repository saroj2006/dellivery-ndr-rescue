"""Tests for paginated NDR polling and ingestion deduplication."""

import httpx

from app.db import Database
from app.poller import ingest_ndr_event, poll_tms_ndrs
from app.tms_client import TMSClient


def test_poll_dedupes_and_masks_customer_phone():
    db = Database(":memory:")
    sample = {
        "ndr_id": "NDR101",
        "awb": "DLV101",
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off",
        "attempt_no": 1,
        "cod_amount": 649,
        "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "hi"},
        "address": {"line1": "12 MG Road", "city": "Delhi", "pincode": "110016"},
        "items": [{"sku": "SKU1", "name": "Earbuds", "qty": 1}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [sample], "next_page": None})

    tms = TMSClient(
        base_url="https://tms.test",
        api_key="k",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    res1 = poll_tms_ndrs(db, tms)
    res2 = poll_tms_ndrs(db, tms)
    assert res1["inserted"] == 1
    assert res2["inserted"] == 0

    with db.connection() as conn:
        row = conn.execute("SELECT * FROM ndrs WHERE ndr_id='NDR101'").fetchone()
        assert row["customer_phone_masked"] == "******3210"
        assert "9876543210" not in row["raw_json"]

    timeline = db.get_timeline("DLV101")
    assert len(timeline) == 1
    assert timeline[0]["event_type"] == "NDR_INGESTED"


def test_webhook_ingest_handles_duplicate_delivery():
    db = Database(":memory:")
    ev = {
        "ndr_id": "NDR202",
        "awb": "DLV202",
        "reason_code": "ADDRESS_ISSUE",
        "customer": {"name": "Ravi", "phone": "9123456789"},
        "address": {"line1": "Plot 9", "city": "Pune", "pincode": "411021"},
    }
    assert ingest_ndr_event(db, ev, source="webhook") is True
    assert ingest_ndr_event(db, ev, source="webhook") is False
