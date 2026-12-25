"""Tests for Day 4 features: eval report, brand config persistence, voice calls, and pincode checker."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app


def _make_client() -> TestClient:
    app = create_app(
        settings=Settings(tms_api_key="", enable_eval_hooks=True, llm_api_key=""),
        db=Database(":memory:"),
    )
    return TestClient(app)


def test_eval_report_endpoint_returns_300_conv_summary():
    client = _make_client()
    r = client.get("/api/eval/report")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 300
    assert body["accuracy_pct"] == 100.0
    assert body["promise_violations"] == 0
    assert body["cost_per_rescued_inr"] < 10.0


def test_brand_config_update_is_enforced_by_live_agent():
    client = _make_client()
    # Disable prepaid switch for boAt
    upd = client.put(
        "/api/brands/boAt",
        json={
            "tone": "formal",
            "allowed_actions": ["reattempt", "address_update", "rto"],
            "languages": ["en", "hi"],
            "allow_prepaid_switch": False,
            "max_reminders": 1,
            "ops_note": "No prepaid switch during pilot.",
        },
    )
    assert upd.status_code == 200
    assert upd.json()["customized"] is True

    # Seed demo NDRs (includes boAt COD_NOT_READY = DLVDEMO1003)
    client.post("/api/demo/seed")
    conv = client.get("/api/conversations?search=DLVDEMO1003").json()["items"][0]
    cid = conv["conversation_id"]

    # Customer asks for prepaid -> agent must refuse prepaid switch per brand config!
    reply = client.post(
        f"/api/conversations/{cid}/messages",
        json={"text": "Can I pay online via UPI link?"},
    ).json()["messages"][0]["text"]
    assert "not" in reply.lower() or "उपलब्ध नहीं" in reply or "isn't" in reply.lower()


def test_escalation_queues_outbound_voice_call_and_simulation_resolves():
    client = _make_client()
    client.post("/api/demo/seed")
    conv = client.get("/api/conversations?search=DLVDEMO1002").json()["items"][0]
    cid = conv["conversation_id"]

    # 1st remind -> reminder sent; 2nd remind -> escalated + voice call auto-queued
    assert client.post(f"/api/conversations/{cid}/remind").json()["status"] == "reminded"
    esc = client.post(f"/api/conversations/{cid}/remind").json()
    assert esc["status"] == "escalated"
    call_id = esc["voice_call"]["call_id"]

    calls = client.get("/api/voice-calls?status=queued").json()
    assert calls["count"] == 1

    sim = client.post(f"/api/voice-calls/{call_id}/simulate", json={"outcome": "answered_reattempt"})
    assert sim.status_code == 200
    assert sim.json()["status"] == "completed"

    tl = client.get("/api/shipments/DLVDEMO1002/timeline").json()["timeline"]
    ev_types = [e["event_type"] for e in tl]
    assert "VOICE_CALL_QUEUED" in ev_types
    assert "VOICE_CALL_COMPLETED" in ev_types


def test_pincode_endpoint_demo_format_fallback():
    client = _make_client()
    ok = client.get("/api/pincodes/560038").json()
    assert ok["valid"] is True
    assert ok["serviceable"] is True
    assert ok["source"] == "local_format_only"

    bad = client.get("/api/pincodes/41102").json()
    assert bad["valid"] is False
    assert bad["serviceable"] is False

    unsvc = client.get("/api/pincodes/999999").json()
    assert unsvc["valid"] is True
    assert unsvc["serviceable"] is False
