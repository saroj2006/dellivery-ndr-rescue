"""Tests for Day 3 Ops Console UI serving, enriched filters, and demo flows."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app


def _make_demo_client() -> TestClient:
    app = create_app(
        settings=Settings(tms_api_key="", enable_eval_hooks=True, llm_api_key=""),
        db=Database(":memory:"),
    )
    return TestClient(app)


def test_root_serves_ops_console_ui():
    client = _make_demo_client()
    r = client.get("/")
    assert r.status_code == 200
    assert "Dellivery NDR Rescue" in r.text
    assert "WhatsApp Chat" in r.text
    assert "Brand Configs" in r.text
    assert "Eval &amp; Tools" in r.text

    css = client.get("/static/styles.css")
    js = client.get("/static/app.js")
    assert css.status_code == 200
    assert js.status_code == 200


def test_demo_seed_filters_and_end_to_end_local_rescue():
    client = _make_demo_client()
    seed = client.post("/api/demo/seed").json()
    assert seed["ok"] is True
    assert len(seed["started_conversations"]) == 5

    # Idempotent seed does not duplicate conversations
    seed2 = client.post("/api/demo/seed").json()
    assert seed2["started_conversations"] == []

    # Enriched filters by language & search
    ta_list = client.get("/api/conversations?language=ta").json()
    assert ta_list["count"] == 1
    assert ta_list["items"][0]["awb"] == "DLVDEMO1004"

    search_list = client.get("/api/conversations?search=DLVDEMO1001").json()
    assert search_list["count"] == 1
    cid = search_list["items"][0]["conversation_id"]
    assert search_list["items"][0]["message_count"] == 1

    # Walk through a full local demo Hinglish reschedule
    r1 = client.post(f"/api/conversations/{cid}/messages", json={"text": "Kal shaam ko bhej do"})
    assert r1.status_code == 200
    r2 = client.post(f"/api/conversations/{cid}/messages", json={"text": "Haan sahi hai"})
    assert r2.status_code == 200

    tl = client.get("/api/shipments/DLVDEMO1001/timeline").json()["timeline"]
    assert any(ev["event_type"] == "TMS_WRITE_SUCCEEDED" for ev in tl)

    m = client.get("/api/metrics").json()
    assert m["contacted"] == 5
    assert m["rescued"] == 1
    assert m["rescued_pct"] == 20.0
    assert m["cost_per_rescued_inr"] < 10.0


def test_demo_create_ndr_starts_chat():
    client = _make_demo_client()
    res = client.post(
        "/api/demo/create-ndr",
        json={
            "reason_code": "ADDRESS_ISSUE",
            "language": "en",
            "brand": "Plum",
            "customer_name": "Neha Rao",
            "city": "Bengaluru",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["source"] == "local_demo"
    assert len(body["messages"]) == 1
