"""Tests for M3 multilingual conversation agent and IST date rules."""

from datetime import date

from app.agent import NDRConversationAgent
from app.config import Settings
from app.dates import resolve_reattempt_date


def _ok_pin(pin: str):
    valid = len(pin) == 6 and pin.isdigit() and not pin.startswith("0")
    return {"pincode": pin, "valid": valid, "serviceable": valid and pin != "999999"}


def test_sunday_date_is_skipped():
    # 2026-12-26 is Saturday; offset=1 is Sunday 2026-12-27 -> shifts to Monday 2026-12-28
    d, shifted = resolve_reattempt_date(1, reference_date=date(2026, 12, 26))
    assert shifted is True
    assert d == "2026-12-28"

    # offset=3 lands on Sunday (ref = Thursday 2026-12-24 -> Sun 2026-12-27) -> stays inside 3-day window (Sat 2026-12-26)
    d2, shifted2 = resolve_reattempt_date(3, reference_date=date(2026, 12, 24))
    assert shifted2 is True
    assert d2 == "2026-12-26"


def test_reattempt_hinglish_confirmation_flow():
    agent = NDRConversationAgent(Settings())
    conv = {
        "awb": "DLV100",
        "brand": "Bewakoof",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "language": "en",
        "city": "Mumbai",
        "state": "awaiting_customer",
        "pending_action_json": None,
    }
    r1 = agent.handle_customer_turn(
        text="Main ghar pe nahi tha, parso subah theek hai",
        conversation=conv,
        check_pincode_fn=_ok_pin,
    )
    assert r1.language == "hinglish"
    assert r1.next_state == "awaiting_confirmation"
    assert r1.execute_action is None

    import json

    conv["state"] = r1.next_state
    conv["language"] = r1.language
    conv["pending_action_json"] = json.dumps(r1.pending_action)
    r2 = agent.handle_customer_turn(
        text="Haan sahi hai",
        conversation=conv,
        check_pincode_fn=_ok_pin,
    )
    assert r2.next_state == "resolved"
    assert r2.execute_action["action"] == "reattempt"
    assert r2.execute_action["payload"]["day_offset"] == 2
    assert r2.execute_action["payload"]["slot"] == "morning"


def test_address_rejects_invalid_then_accepts_valid_pincode():
    import json

    agent = NDRConversationAgent(Settings())
    conv = {
        "awb": "DLV200",
        "brand": "Plum",
        "reason_code": "ADDRESS_ISSUE",
        "language": "ta",
        "city": "Coimbatore",
        "state": "awaiting_customer",
        "pending_action_json": None,
    }
    r1 = agent.handle_customer_turn(
        text="முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 64101",
        conversation=conv,
        check_pincode_fn=_ok_pin,
    )
    assert r1.next_state == "awaiting_pincode"
    assert r1.metadata["rejected_pincode"] == "64101"

    conv["state"] = r1.next_state
    conv["pending_action_json"] = json.dumps(r1.pending_action)
    r2 = agent.handle_customer_turn(
        text="மன்னிக்கவும், 641012",
        conversation=conv,
        check_pincode_fn=_ok_pin,
    )
    assert r2.next_state == "awaiting_confirmation"
    assert r2.pending_action["payload"]["pincode"] == "641012"

    conv["state"] = r2.next_state
    conv["pending_action_json"] = json.dumps(r2.pending_action)
    r3 = agent.handle_customer_turn(
        text="ஆம், சரி",
        conversation=conv,
        check_pincode_fn=_ok_pin,
    )
    assert r3.next_state == "resolved"
    assert r3.execute_action["action"] == "address_update"
    assert r3.execute_action["payload"]["landmark"] == "Government school"
    assert r3.execute_action["payload"]["pincode"] == "641012"


def test_stop_opt_out_never_messages_again():
    agent = NDRConversationAgent(Settings())
    conv = {
        "awb": "DLV300",
        "brand": "Mamaearth",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "language": "en",
        "city": "Bengaluru",
        "state": "awaiting_customer",
        "pending_action_json": None,
    }
    r1 = agent.handle_customer_turn(text="STOP", conversation=conv, check_pincode_fn=_ok_pin)
    assert r1.next_state == "opted_out"
    assert r1.execute_action["action"] == "opt_out"
    assert len(r1.replies) == 1

    conv["state"] = "opted_out"
    r2 = agent.handle_customer_turn(text="Hello?", conversation=conv, check_pincode_fn=_ok_pin)
    assert r2.replies == []
