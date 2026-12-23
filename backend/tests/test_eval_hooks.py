"""Integration tests for FastAPI eval hooks, orchestrator, reminder limit, and ops takeover."""

import json

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.tms_client import TMSClient


def _make_mock_app(enable_eval_hooks: bool = True, drop_write_once: bool = False):
    state = {
        "writes": [],
        "next_attempt": None,
        "opted_out": False,
        "dropped": False,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR_TEST_1",
                            "awb": "DLVTEST001",
                            "brand": "boAt",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "courier_remark": "Phone switched off",
                            "attempt_no": 1,
                            "cod_amount": 799,
                            "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
                            "address": {"line1": "12 MG Road", "city": "Bengaluru", "pincode": "560038"},
                            "items": [{"sku": "S1", "name": "Earbuds", "qty": 1}],
                        }
                    ],
                    "page": 1,
                    "per_page": 5,
                    "total": 1,
                    "next_page": None,
                },
            )
        if request.method == "GET" and path == "/v1/shipments/DLVTEST001":
            return httpx.Response(
                200,
                json={
                    "awb": "DLVTEST001",
                    "status": "REATTEMPT_SCHEDULED" if state["next_attempt"] else "NDR",
                    "next_attempt": state["next_attempt"],
                    "opted_out": state["opted_out"],
                    "timeline": [],
                },
            )
        if request.method == "POST" and path.endswith("/reattempt"):
            body = json.loads(request.content.decode())
            state["writes"].append(("reattempt", request.headers.get("Idempotency-Key"), body))
            state["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            if drop_write_once and not state["dropped"]:
                state["dropped"] = True
                raise httpx.ReadTimeout("simulated lost response after commit")
            return httpx.Response(200, json={"status": "REATTEMPT_SCHEDULED"})
        if request.method == "POST" and path.endswith("/opt-out"):
            state["opted_out"] = True
            state["writes"].append(("opt_out", request.headers.get("Idempotency-Key"), {}))
            return httpx.Response(200, json={"opted_out": True})
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            ok = len(pin) == 6 and pin.isdigit()
            return httpx.Response(200, json={"pincode": pin, "valid": ok, "serviceable": ok})
        return httpx.Response(404)

    db = Database(":memory:")
    settings = Settings(enable_eval_hooks=enable_eval_hooks, llm_api_key="")

    def tms_factory(api_key=None):
        return TMSClient(
            base_url="https://tms.test",
            api_key=api_key or "k",
            db=db,
            transport=httpx.MockTransport(handler),
            sleep_fn=lambda _: None,
            max_retries=2,
        )

    app = create_app(settings=settings, db=db, tms_client_factory=tms_factory)
    return TestClient(app), state, app.state.orchestrator


def test_eval_hooks_disabled_returns_404():
    client, _, _ = _make_mock_app(enable_eval_hooks=False)
    resp = client.post("/api/eval/conversations", json={"awb": "DLVTEST001", "tms_api_key": "k"})
    assert resp.status_code == 404


def test_eval_hooks_end_to_end_with_lost_write_response():
    client, state, _ = _make_mock_app(enable_eval_hooks=True, drop_write_once=True)

    r_start = client.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST001", "tms_api_key": "eval-key-123"},
    )
    assert r_start.status_code == 200
    data = r_start.json()
    assert "conversation_id" in data
    assert len(data["messages"]) == 1
    cid = data["conversation_id"]

    r1 = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Please come tomorrow evening"},
    )
    assert r1.status_code == 200
    assert "confirm" in r1.json()["messages"][0]["text"].lower()
    assert len(state["writes"]) == 0

    r2 = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Yes, correct"},
    )
    assert r2.status_code == 200
    assert "confirmed" in r2.json()["messages"][0]["text"].lower()
    assert state["next_attempt"]["slot"] == "evening"
    # Every retry used the exact same Idempotency-Key
    keys = {w[1] for w in state["writes"]}
    assert len(keys) == 1

    # Check timeline & metrics endpoints
    tl = client.get("/api/shipments/DLVTEST001/timeline").json()["timeline"]
    event_types = [e["event_type"] for e in tl]
    assert "CONVERSATION_STARTED" in event_types
    assert "TMS_WRITE_SUCCEEDED" in event_types

    metrics = client.get("/api/metrics").json()
    assert metrics["contacted"] == 1
    assert metrics["rescued"] == 1
    assert metrics["rescued_pct"] == 100.0
    assert metrics["cost_per_rescued_inr"] < 10.0


def test_single_reminder_then_escalate_to_ops():
    client, _, _ = _make_mock_app(enable_eval_hooks=True)
    cid = client.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST001", "tms_api_key": "k"},
    ).json()["conversation_id"]

    r1 = client.post(f"/api/conversations/{cid}/remind").json()
    assert r1["status"] == "reminded"
    assert len(r1["messages"]) == 1

    r2 = client.post(f"/api/conversations/{cid}/remind").json()
    assert r2["status"] == "escalated"

    # Further reminders do nothing
    r3 = client.post(f"/api/conversations/{cid}/remind").json()
    assert r3["status"] == "escalated"
    assert r3["messages"] == []


def test_human_takeover_silences_bot_and_logs_ops_reply():
    client, _, _ = _make_mock_app(enable_eval_hooks=True)
    cid = client.post(
        "/api/eval/conversations",
        json={"awb": "DLVTEST001", "tms_api_key": "k"},
    ).json()["conversation_id"]

    client.post(f"/api/conversations/{cid}/takeover", json={"enabled": True, "agent_name": "Fatima"})
    r_cust = client.post(f"/api/conversations/{cid}/messages", json={"text": "Tomorrow morning please"}).json()
    assert r_cust["messages"] == []

    r_ops = client.post(
        f"/api/conversations/{cid}/ops-reply",
        json={"text": "Hi, Fatima from Dellivery here. Calling you shortly!", "agent_name": "Fatima"},
    )
    assert r_ops.status_code == 200
    conv = client.get(f"/api/conversations/{cid}").json()
    assert any(m["sender"] == "human_ops" for m in conv["messages"])
