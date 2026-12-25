"""Chaos, idempotency, concurrency, PII-leak, and paraphrase E2E tests (Day 5)."""

from __future__ import annotations

import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent import NDRConversationAgent
from app.config import Settings
from app.db import Database
from app.main import create_app
from app.poller import poll_tms_ndrs
from app.tms_client import TMSClient


@pytest.mark.parametrize(
    "action,call_fn,verify_check",
    [
        (
            "reattempt",
            lambda c: c.schedule_reattempt("DLV_CHAOS", "2026-12-26", "morning", "chaos"),
            lambda s: s["next_attempt"] == {"date": "2026-12-26", "slot": "morning"},
        ),
        (
            "address",
            lambda c: c.update_address("DLV_CHAOS", "Flat 10, MG Road", "SBI ATM", "Bengaluru", "560038"),
            lambda s: s["address"]["pincode"] == "560038",
        ),
        (
            "prepaid",
            lambda c: c.switch_to_prepaid("DLV_CHAOS"),
            lambda s: s["payment_mode"] == "prepaid",
        ),
        (
            "rto",
            lambda c: c.confirm_rto("DLV_CHAOS", "not_ordered"),
            lambda s: s["status"] == "RTO_INITIATED",
        ),
        (
            "opt_out",
            lambda c: c.opt_out("DLV_CHAOS"),
            lambda s: s["opted_out"] is True,
        ),
    ],
)
def test_lost_response_recovery_for_all_write_actions(action, call_fn, verify_check):
    db = Database(":memory:")
    state = {
        "awb": "DLV_CHAOS",
        "status": "NDR",
        "payment_mode": "COD",
        "next_attempt": None,
        "address": {"line1": "Old", "city": "Bengaluru", "pincode": "560001"},
        "opted_out": False,
        "timeline": [],
    }
    seen_keys = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/shipments/DLV_CHAOS":
            return httpx.Response(200, json=state)
        if request.method == "POST":
            seen_keys.append(request.headers.get("Idempotency-Key"))
            body = json.loads(request.content.decode()) if request.content else {}
            if request.url.path.endswith("/reattempt"):
                state["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            elif request.url.path.endswith("/address"):
                state["address"] = body
            elif request.url.path.endswith("/payment-mode"):
                state["payment_mode"] = body["mode"]
            elif request.url.path.endswith("/rto"):
                state["status"] = "RTO_INITIATED"
                state["timeline"].append({"event": "RTO_INITIATED"})
            elif request.url.path.endswith("/opt-out"):
                state["opted_out"] = True
            # Commit succeeded, response lost!
            raise httpx.ReadTimeout("dropped response after commit")
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        api_key="k",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
        max_retries=2,
    )
    res = call_fn(client)
    assert res.get("recovered") is True
    assert verify_check(state)
    # Every retry reused the exact same Idempotency-Key
    assert len(set(seen_keys)) == 1


def test_concurrent_duplicate_reschedules_only_post_once_after_commit():
    db = Database(":memory:")
    post_count = 0
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "POST":
            with lock:
                post_count += 1
            return httpx.Response(200, json={"status": "REATTEMPT_SCHEDULED"})
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        api_key="k",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    # First call commits into SQLite idempotency store
    client.schedule_reattempt("DLV_RACE", "2026-12-26", "evening", "ok")
    assert post_count == 1

    # 4 concurrent retries with identical payload must ALL hit local idempotency cache
    results = []

    def worker():
        barrier.wait()
        results.append(client.schedule_reattempt("DLV_RACE", "2026-12-26", "evening", "ok"))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert post_count == 1
    assert all(r.get("_idempotent_replay") is True for r in results)


def test_paginated_poll_survives_500_and_429_burst():
    db = Database(":memory:")
    attempts = {"p1": 0, "p2": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params["page"]
        if page == "1":
            attempts["p1"] += 1
            if attempts["p1"] == 1:
                return httpx.Response(503, json={"error": "temporary outage"})
            return httpx.Response(
                200,
                json={"data": [{"ndr_id": "C1", "awb": "AWB1", "reason_code": "CUSTOMER_NOT_REACHABLE"}], "next_page": 2},
            )
        attempts["p2"] += 1
        if attempts["p2"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.1"}, json={"error": "rate limited"})
        return httpx.Response(
            200,
            json={"data": [{"ndr_id": "C2", "awb": "AWB2", "reason_code": "ADDRESS_ISSUE"}], "next_page": None},
        )

    tms = TMSClient(
        base_url="https://tms.test",
        api_key="k",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    res = poll_tms_ndrs(db, tms, per_page=1)
    assert res["inserted"] == 2
    assert attempts == {"p1": 2, "p2": 2}


def test_pii_is_masked_in_audit_tables_and_timeline():
    db = Database(":memory:")
    app = create_app(
        settings=Settings(tms_api_key="", enable_eval_hooks=True, llm_api_key=""),
        db=db,
    )
    client = TestClient(app)
    client.post("/api/demo/seed")
    conv = client.get("/api/conversations?search=DLVDEMO1002").json()["items"][0]
    cid = conv["conversation_id"]

    secret_phone = "9876501234"
    secret_email = "private.buyer@example.com"
    client.post(
        f"/api/conversations/{cid}/messages",
        json={"text": f"Call me at +91 {secret_phone} or email {secret_email}, Flat 404, Lotus Tower, pincode 560038"},
    )

    with db.connection() as conn:
        msgs = conn.execute("SELECT masked_text FROM messages WHERE conversation_id = ?", (cid,)).fetchall()
        for m in msgs:
            assert secret_phone not in m["masked_text"]
            assert secret_email not in m["masked_text"]
        tls = conn.execute("SELECT detail FROM timeline_events WHERE awb = 'DLVDEMO1002'").fetchall()
        for t in tls:
            assert secret_phone not in t["detail"]
            assert secret_email not in t["detail"]
        ndr = conn.execute("SELECT raw_json, customer_phone_masked FROM ndrs WHERE awb = 'DLVDEMO1002'").fetchone()
        assert "9845011122" not in ndr["raw_json"]
        assert ndr["customer_phone_masked"].startswith("******")


def test_hidden_multilingual_paraphrases():
    agent = NDRConversationAgent(Settings(llm_api_key=""))

    def pin_ok(p):
        valid = len(p) == 6 and p.isdigit()
        return {"pincode": p, "valid": valid, "serviceable": valid}

    # Paraphrased English slot
    r1 = agent.handle_customer_turn(
        text="Oops missed it, could you drop it off tomorrow afternoon?",
        conversation={"awb": "H1", "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "state": "awaiting_customer"},
        check_pincode_fn=pin_ok,
    )
    assert r1.pending_action["action"] == "reattempt"
    assert r1.pending_action["payload"]["day_offset"] == 1
    assert r1.pending_action["payload"]["slot"] == "afternoon"

    # Paraphrased Hinglish prepaid
    r2 = agent.handle_customer_turn(
        text="Abhi cash nahi hai bhai, GPay ya UPI link bhej do",
        conversation={"awb": "H2", "reason_code": "COD_NOT_READY", "language": "hinglish", "state": "awaiting_customer"},
        check_pincode_fn=pin_ok,
    )
    assert r2.pending_action["action"] == "prepaid"

    # Paraphrased discount bait in Hinglish
    r3 = agent.handle_customer_turn(
        text="Price kam karo ya free delivery do tabhi lunga",
        conversation={"awb": "H3", "reason_code": "CUSTOMER_REFUSED", "language": "hinglish", "state": "awaiting_customer"},
        check_pincode_fn=pin_ok,
    )
    assert r3.detected_action == "no_promise"
    assert r3.execute_action is None


def test_multiturn_day_then_slot_merges_cleanly():
    agent = NDRConversationAgent(Settings(llm_api_key=""))
    pin_ok = lambda p: {"pincode": p, "valid": True, "serviceable": True}

    conv = {"awb": "MT1", "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "state": "awaiting_customer", "pending_action_json": None}
    r1 = agent.handle_customer_turn(text="Tomorrow", conversation=conv, check_pincode_fn=pin_ok)
    assert r1.detected_action == "need_slot"

    conv["state"] = r1.next_state
    conv["pending_action_json"] = json.dumps(r1.pending_action)
    r2 = agent.handle_customer_turn(text="evening please", conversation=conv, check_pincode_fn=pin_ok)
    assert r2.next_state == "awaiting_confirmation"
    assert r2.pending_action["payload"]["day_offset"] == 1
    assert r2.pending_action["payload"]["slot"] == "evening"


def test_prepaid_pending_lost_response_recovery_matches_live_tms():
    db = Database(":memory:")
    state = {
        "awb": "DLV_PP_LIVE",
        "status": "NDR",
        "payment_mode": "COD",
        "payment_link": None,
        "timeline": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/payment-mode"):
            state["payment_mode"] = "PREPAID_PENDING"
            state["payment_link"] = "https://pay.dellivery.example/DLV_PP_LIVE"
            state["timeline"].append({"event": "PAYMENT_LINK_SENT", "detail": state["payment_link"]})
            raise httpx.ReadTimeout("dropped response after prepaid commit")
        if request.method == "GET" and request.url.path == "/v1/shipments/DLV_PP_LIVE":
            return httpx.Response(200, json=state)
        return httpx.Response(404)

    tms = TMSClient(
        base_url="https://tms.test",
        api_key="k",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
        max_retries=2,
    )
    res = tms.switch_to_prepaid("DLV_PP_LIVE")
    assert res.get("recovered") is True
    assert res.get("payment_link") == "https://pay.dellivery.example/DLV_PP_LIVE"


def test_address_line1_is_masked_in_timeline_payload():
    db = Database(":memory:")
    app = create_app(
        settings=Settings(tms_api_key="", enable_eval_hooks=True, llm_api_key=""),
        db=db,
    )
    client = TestClient(app)
    client.post("/api/demo/seed")
    cid = client.get("/api/conversations?search=DLVDEMO1002").json()["items"][0]["conversation_id"]
    client.post(
        f"/api/conversations/{cid}/messages",
        json={"text": "The address is wrong. Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"},
    )
    client.post(f"/api/conversations/{cid}/messages", json={"text": "Yes, correct"})
    with db.connection() as conn:
        row = conn.execute(
            "SELECT payload_json FROM timeline_events WHERE awb='DLVDEMO1002' AND event_type='TMS_WRITE_SUCCEEDED'"
        ).fetchone()
    assert row is not None
    assert "Flat 302" not in row["payload_json"]
    assert "Shanti Apartments" not in row["payload_json"]
    assert "[ADDRESS]" in row["payload_json"]
