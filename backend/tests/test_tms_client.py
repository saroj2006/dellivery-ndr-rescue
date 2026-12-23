"""Tests for M2 resilient TMS client: retries, 429, rate limit, pagination, idempotency."""

import json

import httpx
import pytest

from app.db import Database
from app.tms_client import TMSClient, TMSError


def test_retries_on_500_and_429_then_succeeds():
    calls = []
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if len(calls) == 1:
            return httpx.Response(500, json={"error": "boom"})
        if len(calls) == 2:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "slow down"})
        return httpx.Response(200, json={"awb": "DLV1", "status": "NDR"})

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        sleep_fn=sleeps.append,
        max_retries=4,
    )
    data = client.get_shipment("DLV1")
    assert data["awb"] == "DLV1"
    assert len(calls) == 3
    assert sleeps[1] == 1.0


def test_pagination_iterates_until_next_page_null():
    pages_hit = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        pages_hit.append(page)
        if page == 1:
            return httpx.Response(
                200,
                json={"data": [{"ndr_id": "N1", "awb": "A1"}, {"ndr_id": "N2", "awb": "A2"}], "next_page": 2},
            )
        return httpx.Response(
            200,
            json={"data": [{"ndr_id": "N3", "awb": "A3"}], "next_page": None},
        )

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    items = list(client.iter_all_ndrs(per_page=2))
    assert [i["ndr_id"] for i in items] == ["N1", "N2", "N3"]
    assert pages_hit == [1, 2]


def test_rate_limiter_sleeps_when_window_full():
    now = [100.0]
    sleeps = []

    def fake_clock():
        return now[0]

    def fake_sleep(dt):
        sleeps.append(dt)
        now[0] += dt

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        rate_limit_per_min=2,
        transport=httpx.MockTransport(handler),
        sleep_fn=fake_sleep,
        clock_fn=fake_clock,
    )
    client.get_shipment("A1")
    client.get_shipment("A2")
    client.get_shipment("A3")
    assert len(sleeps) == 1
    assert sleeps[0] >= 59.0


def test_idempotency_key_and_local_dedupe_prevents_double_reschedule():
    db = Database(":memory:")
    seen_keys = []
    post_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "POST":
            post_count += 1
            seen_keys.append(request.headers.get("Idempotency-Key"))
            return httpx.Response(200, json={"status": "REATTEMPT_SCHEDULED"})
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    first = client.schedule_reattempt("DLV99", "2026-12-24", "morning", "customer asked")
    second = client.schedule_reattempt("DLV99", "2026-12-24", "morning", "customer asked")
    assert post_count == 1
    assert seen_keys[0].startswith("ndr:DLV99:reattempt:")
    assert second.get("_idempotent_replay") is True
    assert first["_idempotency_key"] == second["_idempotency_key"]


def test_recovers_when_write_succeeds_but_response_is_lost():
    """Simulates the eval harness dropping responses after the TMS already committed the write."""
    db = Database(":memory:")
    server_state = {"next_attempt": None}
    idem_headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/reattempt"):
            idem_headers.append(request.headers.get("Idempotency-Key"))
            body = json.loads(request.content.decode())
            # Server commits the write...
            server_state["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            # ...and then loses the HTTP response
            raise httpx.ReadTimeout("response dropped after commit")
        if request.method == "GET" and request.url.path == "/v1/shipments/DLV77":
            return httpx.Response(
                200,
                json={"awb": "DLV77", "status": "REATTEMPT_SCHEDULED", "next_attempt": server_state["next_attempt"], "timeline": []},
            )
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        db=db,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
        max_retries=2,
    )
    result = client.schedule_reattempt("DLV77", "2026-12-24", "evening", "retry test")
    assert result.get("recovered") is True
    # Every retry reused the exact same Idempotency-Key
    assert len(set(idem_headers)) == 1
    # Calling again is served from local idempotency store with zero extra POSTs
    before = len(idem_headers)
    replay = client.schedule_reattempt("DLV77", "2026-12-24", "evening", "retry test")
    assert replay.get("_idempotent_replay") is True
    assert len(idem_headers) == before


def test_pincode_check_uses_cache():
    hits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal hits
        hits += 1
        pin = request.url.path.split("/")[-1]
        return httpx.Response(200, json={"pincode": pin, "valid": len(pin) == 6, "serviceable": pin == "560038"})

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    assert client.check_pincode("560038")["serviceable"] is True
    assert client.check_pincode("560038")["serviceable"] is True
    assert hits == 1
    assert client.check_pincode("41102")["valid"] is False
    assert hits == 2


def test_non_retryable_400_raises_immediately():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad pincode"})

    client = TMSClient(
        base_url="https://tms.test",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
        max_retries=4,
    )
    with pytest.raises(TMSError) as exc:
        client.update_address("DLV1", "House 1", "Temple", "Mumbai", "41102")
    assert exc.value.status_code == 400
    assert calls == 1
