"""Resilient Dellivery TMS client (M2): rate limiting, retries, pagination, and idempotent writes."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Tuple

import httpx

from .db import Database, utc_now_iso

logger = logging.getLogger(__name__)


class TMSError(Exception):
    """Base exception for TMS API failures."""

    def __init__(self, message: str, status_code: Optional[int] = None, body: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class TMSClient:
    """Thread-safe TMS client with sliding-window rate limiting, backoff retries, and idempotency."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        db: Optional[Database] = None,
        rate_limit_per_min: int = 28,
        max_retries: int = 3,
        timeout_seconds: float = 8.0,
        base_backoff_seconds: float = 0.25,
        max_backoff_seconds: float = 3.0,
        pincode_cache_ttl: float = 3600.0,
        transport: Optional[httpx.BaseTransport] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.db = db
        self.rate_limit_per_min = max(1, rate_limit_per_min)
        self.max_retries = max(0, max_retries)
        self.timeout_seconds = timeout_seconds
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.pincode_cache_ttl = pincode_cache_ttl
        self._sleep = sleep_fn
        self._clock = clock_fn

        self._rate_lock = threading.Lock()
        self._request_timestamps: Deque[float] = deque()

        self._pincode_lock = threading.Lock()
        self._pincode_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_seconds,
            transport=transport,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "TMSClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _acquire_rate_slot(self) -> None:
        """Sliding 60-second window limiter to stay under TMS 30 req/min limit."""
        while True:
            with self._rate_lock:
                now = self._clock()
                window_start = now - 60.0
                while self._request_timestamps and self._request_timestamps[0] <= window_start:
                    self._request_timestamps.popleft()
                if len(self._request_timestamps) < self.rate_limit_per_min:
                    self._request_timestamps.append(now)
                    return
                wait_for = max(0.05, 60.0 - (now - self._request_timestamps[0]) + 0.05)
            logger.info("TMS rate limit reached locally; sleeping %.2fs", wait_for)
            self._sleep(wait_for)

    def _backoff_delay(self, attempt: int, retry_after: Optional[str] = None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 60.0)
            except ValueError:
                pass
        exp = min(self.max_backoff_seconds, self.base_backoff_seconds * (2 ** attempt))
        jitter = random.uniform(0.0, exp * 0.25)
        return exp + jitter

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        headers: Dict[str, str] = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self._acquire_rate_slot()
            try:
                resp = self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers or None,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt >= self.max_retries:
                    break
                delay = self._backoff_delay(attempt)
                logger.warning(
                    "TMS transport error on %s %s (attempt %d/%d): %s; retrying in %.2fs",
                    method,
                    path,
                    attempt + 1,
                    self.max_retries + 1,
                    type(exc).__name__,
                    delay,
                )
                self._sleep(delay)
                continue

            if resp.status_code == 429:
                if attempt >= self.max_retries:
                    raise TMSError("TMS rate limit exceeded after retries", 429, resp.text)
                delay = self._backoff_delay(attempt, resp.headers.get("Retry-After"))
                logger.warning("TMS 429 on %s %s; backing off %.2fs", method, path, delay)
                self._sleep(delay)
                continue

            if 500 <= resp.status_code < 600:
                last_exc = TMSError(
                    f"TMS server error {resp.status_code}", resp.status_code, resp.text
                )
                if attempt >= self.max_retries:
                    raise last_exc
                delay = self._backoff_delay(attempt)
                logger.warning(
                    "TMS %d on %s %s (attempt %d/%d); retrying in %.2fs",
                    resp.status_code,
                    method,
                    path,
                    attempt + 1,
                    self.max_retries + 1,
                    delay,
                )
                self._sleep(delay)
                continue

            if 200 <= resp.status_code < 300:
                if not resp.content:
                    return {}
                try:
                    return resp.json()
                except ValueError:
                    return {"raw": resp.text}

            # Non-retryable 4xx error
            try:
                body = resp.json()
            except ValueError:
                body = resp.text
            raise TMSError(f"TMS HTTP {resp.status_code} on {method} {path}", resp.status_code, body)

        raise TMSError(
            f"TMS request failed after {self.max_retries + 1} attempts: {last_exc}"
        )

    # ── Read endpoints ────────────────────────────────────────────────────────

    def list_ndrs(
        self,
        *,
        status: Optional[str] = "open",
        page: int = 1,
        per_page: int = 50,
        awb: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"page": page, "per_page": min(50, max(1, per_page))}
        if status:
            params["status"] = status
        if awb:
            params["awb"] = awb
        return self._request("GET", "/v1/ndr", params=params)

    def iter_all_ndrs(
        self,
        *,
        status: str = "open",
        per_page: int = 50,
        max_pages: Optional[int] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Yield NDR events across all pages until next_page is null."""
        page = 1
        pages_fetched = 0
        while True:
            payload = self.list_ndrs(status=status, page=page, per_page=per_page)
            items = payload.get("data") or []
            for item in items:
                yield item
            pages_fetched += 1
            next_page = payload.get("next_page")
            if not next_page or (max_pages is not None and pages_fetched >= max_pages):
                break
            page = int(next_page)

    def get_ndr_by_awb(self, awb: str) -> Optional[Dict[str, Any]]:
        payload = self.list_ndrs(status=None, page=1, per_page=5, awb=awb)
        items = payload.get("data") or []
        return items[0] if items else None

    def get_shipment(self, awb: str) -> Dict[str, Any]:
        return self._request("GET", f"/v1/shipments/{awb}")

    def check_pincode(self, pincode: str) -> Dict[str, Any]:
        pin = str(pincode).strip()
        with self._pincode_lock:
            cached = self._pincode_cache.get(pin)
            if cached and (self._clock() - cached[0]) < self.pincode_cache_ttl:
                return cached[1]
        data = self._request("GET", f"/v1/pincodes/{pin}")
        with self._pincode_lock:
            self._pincode_cache[pin] = (self._clock(), data)
        return data

    # ── Idempotent write helpers ──────────────────────────────────────────────

    @staticmethod
    def build_idempotency_key(awb: str, action: str, payload: Dict[str, Any]) -> Tuple[str, str]:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        key = f"ndr:{awb}:{action}:{payload_hash[:16]}"
        return key, payload_hash

    def _verify_write_landed(
        self, awb: str, action: str, payload: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Read-after-ambiguity check in case a write succeeded before the response was dropped."""
        try:
            shipment = self.get_shipment(awb)
        except Exception:
            return None

        timeline = shipment.get("timeline") or []
        events_upper = {str(ev.get("event", "")).upper() for ev in timeline}
        if action == "reattempt":
            nxt = shipment.get("next_attempt") or {}
            if nxt.get("date") == payload.get("date") and nxt.get("slot") == payload.get("slot"):
                return {"recovered": True, "shipment": shipment}
        elif action == "address":
            addr = shipment.get("address") or {}
            if (
                str(addr.get("pincode", "")) == str(payload.get("pincode", ""))
                and str(addr.get("line1", "")).strip().lower()
                == str(payload.get("line1", "")).strip().lower()
            ):
                return {"recovered": True, "shipment": shipment}
        elif action == "prepaid":
            # Live TMS sets payment_mode="PREPAID_PENDING" and appends PAYMENT_LINK_SENT
            if (
                "prepaid" in str(shipment.get("payment_mode", "")).lower()
                or "PAYMENT_LINK_SENT" in events_upper
            ):
                return {
                    "recovered": True,
                    "payment_link": shipment.get("payment_link"),
                    "shipment": shipment,
                }
        elif action == "rto":
            if (
                "rto" in str(shipment.get("status", "")).lower()
                or "RTO_CONFIRMED" in events_upper
                or any("RTO" in ev for ev in events_upper)
            ):
                return {"recovered": True, "shipment": shipment}
        elif action == "opt_out":
            if shipment.get("opted_out") is True or "CUSTOMER_OPTED_OUT" in events_upper:
                return {"recovered": True, "shipment": shipment}
        return None

    def _idempotent_write(
        self,
        awb: str,
        action: str,
        path: str,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        idem_key, payload_hash = self.build_idempotency_key(awb, action, payload)

        # Check local idempotency store first (prevents duplicate calls even across restarts)
        if self.db is not None:
            with self.db.connection() as conn:
                existing = conn.execute(
                    "SELECT status, response_json, idempotency_key FROM idempotency_keys WHERE idempotency_key = ?",
                    (idem_key,),
                ).fetchone()
                if existing and existing["status"] == "succeeded":
                    cached = json.loads(existing["response_json"] or "{}")
                    return {**cached, "_idempotent_replay": True, "_idempotency_key": idem_key}
                if not existing:
                    now = utc_now_iso()
                    conn.execute(
                        """
                        INSERT INTO idempotency_keys
                            (idempotency_key, awb, action, payload_hash, status, response_json, created_at, updated_at)
                        VALUES (?, ?, ?, ?, 'pending', NULL, ?, ?)
                        """,
                        (idem_key, awb, action, payload_hash, now, now),
                    )

        try:
            response = self._request(
                "POST", path, json_body=payload, idempotency_key=idem_key
            )
        except TMSError as exc:
            # Only verify shipment state on ambiguous outcomes (timeouts / 5xx / exhausted retries),
            # never on definitive client errors like 400/422.
            is_ambiguous = exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429
            if is_ambiguous:
                recovered = self._verify_write_landed(awb, action, payload)
                if recovered is not None:
                    if self.db is not None:
                        with self.db.connection() as conn:
                            conn.execute(
                                "UPDATE idempotency_keys SET status='succeeded', response_json=?, updated_at=? WHERE idempotency_key=?",
                                (json.dumps(recovered, ensure_ascii=False), utc_now_iso(), idem_key),
                            )
                    return {**recovered, "_idempotency_key": idem_key}
            if self.db is not None:
                with self.db.connection() as conn:
                    conn.execute(
                        "UPDATE idempotency_keys SET status='failed', updated_at=? WHERE idempotency_key=?",
                        (utc_now_iso(), idem_key),
                    )
            raise

        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute(
                    "UPDATE idempotency_keys SET status='succeeded', response_json=?, updated_at=? WHERE idempotency_key=?",
                    (json.dumps(response, ensure_ascii=False), utc_now_iso(), idem_key),
                )
        return {**response, "_idempotency_key": idem_key}

    # ── Write endpoints ───────────────────────────────────────────────────────

    def schedule_reattempt(
        self, awb: str, date_str: str, slot: str, note: str = ""
    ) -> Dict[str, Any]:
        payload = {"date": date_str, "slot": slot, "note": note}
        return self._idempotent_write(
            awb, "reattempt", f"/v1/shipments/{awb}/reattempt", payload
        )

    def update_address(
        self, awb: str, line1: str, landmark: str, city: str, pincode: str
    ) -> Dict[str, Any]:
        payload = {
            "line1": line1.strip(),
            "landmark": landmark.strip(),
            "city": city.strip(),
            "pincode": str(pincode).strip(),
        }
        return self._idempotent_write(
            awb, "address", f"/v1/shipments/{awb}/address", payload
        )

    def switch_to_prepaid(self, awb: str) -> Dict[str, Any]:
        return self._idempotent_write(
            awb, "prepaid", f"/v1/shipments/{awb}/payment-mode", {"mode": "prepaid"}
        )

    def confirm_rto(self, awb: str, reason: str = "customer_refused") -> Dict[str, Any]:
        return self._idempotent_write(
            awb, "rto", f"/v1/shipments/{awb}/rto", {"reason": reason}
        )

    def opt_out(self, awb: str) -> Dict[str, Any]:
        return self._idempotent_write(
            awb, "opt_out", f"/v1/shipments/{awb}/opt-out", {}
        )

    def register_webhook(self, url: str) -> Dict[str, Any]:
        return self._request("POST", "/v1/webhooks", json_body={"url": url})

    def create_sandbox_ndr(
        self,
        reason_code: str,
        language: Optional[str] = None,
        customer_name: str = "Test Customer",
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "reason_code": reason_code,
            "customer_name": customer_name,
        }
        if language:
            body["language"] = language
        return self._request("POST", "/v1/sandbox/ndr", json_body=body)


def create_sandbox_tenant(base_url: str, name: str = "dellivery-ndr-rescue") -> Dict[str, Any]:
    """Create a new TMS sandbox tenant and return {tenant_id, api_key, ndr_events}."""
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=15.0) as client:
        resp = client.post("/v1/sandbox/tenants", json={"name": name})
        resp.raise_for_status()
        return resp.json()
