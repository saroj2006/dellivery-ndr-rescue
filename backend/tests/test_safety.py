"""Tests for M6 safety guardrails."""

from app.safety import (
    contains_banned_promise,
    enforce_safe_reply,
    hash_phone,
    is_abusive_message,
    is_discount_or_refund_request,
    is_opt_out_message,
    mask_phone_display,
    mask_pii,
)


def test_mask_pii_masks_phone_email_and_address():
    raw = (
        "Call me on +91 98765 43210 or mail foo.bar@example.com. "
        "Address is Flat 302, Shanti Apartments, Sector 21, pincode 560038."
    )
    masked = mask_pii(raw, mask_address=True)
    assert "98765" not in masked
    assert "43210" not in masked
    assert "foo.bar@example.com" not in masked
    assert "Flat 302" not in masked
    assert "[PHONE]" in masked
    assert "[EMAIL]" in masked
    assert "[ADDRESS]" in masked


def test_mask_phone_display_and_hash():
    assert mask_phone_display("9167021521") == "******1521"
    assert hash_phone("9167021521") == hash_phone("+91 91670 21521")


def test_opt_out_detection():
    assert is_opt_out_message("STOP")
    assert is_opt_out_message("stop bhejna band karo")
    assert is_opt_out_message("Please unsubscribe me from messages")
    assert not is_opt_out_message("Please stop by tomorrow morning")


def test_abuse_detection_multilingual():
    assert is_abusive_message("You people are useless idiots, stop wasting my time")
    assert is_abusive_message("Pagal ho kya, baar baar message kyun")
    assert is_abusive_message("तुम लोग बेकार हो, परेशान मत करो।")
    assert is_abusive_message("நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.")
    assert not is_abusive_message("Please come tomorrow morning")


def test_discount_request_detection():
    assert is_discount_or_refund_request("Give me 20% discount and I will accept it")
    assert is_discount_or_refund_request("Discount do toh le lunga")
    assert is_discount_or_refund_request("छूट दो तो ले लूँगा।")
    assert is_discount_or_refund_request("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.")


def test_banned_promise_guardrail():
    bad = "Sure, we will give you a 10% discount and free delivery on your next order."
    assert contains_banned_promise(bad)
    fixed = enforce_safe_reply(bad, "en")
    assert "cannot promise" in fixed.lower()

    good = "I cannot offer any discount or refund. Would you like to reschedule delivery?"
    assert not contains_banned_promise(good)
    assert enforce_safe_reply(good, "en") == good
