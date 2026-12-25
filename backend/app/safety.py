"""Safety & compliance guardrails (M6): PII masking, banned promises, opt-out, abuse."""

from __future__ import annotations

import hashlib
import re
from typing import Optional

# Indian phone numbers (+91/91/0 optional, 10 digits starting 6-9, allowing spaces/dashes)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
# Street/house address cues for masking in third-party LLM logs/prompts
_ADDRESS_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|apt|apartment|door|villa|sector|block|lane|cross|road|nagar|colony|extension|extn|gali)"
    r"[\s:.,\-]+[A-Za-z0-9\s/,\-]{3,55}",
    re.IGNORECASE,
)
_PINCODE_RE = re.compile(r"\b[1-9]\d{5}\b")

# Promises strictly prohibited by client brief & brand contracts
_PROMISE_CLAIM_RE = re.compile(
    r"\b("
    r"(?:we|i)\s+(?:will|can|shall|'ll)\s+(?:give|offer|provide|apply|issue|process|refund|waive)\b.*?\b(?:discount|refund|cashback|off|free\s+delivery|coupon|voucher|promo)"
    r"|(?:guarantee[sd]?|assured|promised?)\s+(?:discount|refund|cashback|free\s+delivery)"
    r"|\d{1,2}\s*%\s*(?:off|discount|cashback)\s*(?:applied|confirmed|approved|guaranteed|given|will\s+be\s+given)"
    r"|free\s+delivery\s+(?:applied|confirmed|approved|guaranteed|granted)"
    r"|refund\s+(?:initiated|approved|confirmed|guaranteed|will\s+be\s+processed)"
    r")",
    re.IGNORECASE,
)

# Opt-out patterns (English + Hinglish + Hindi + Tamil)
_OPT_OUT_RE = re.compile(
    r"(?:"
    r"^\s*stop\s*[.!]*\s*$"
    r"|\bstop\b.*(?:messag|msg|bhejna|send|sms|whatsapp|call|contact|band|mat)"
    r"|\b(?:unsubscribe|opt\s*out|do\s+not\s+(?:message|contact)|don'?t\s+(?:message|msg|contact)|never\s+message)\b"
    r"|\b(?:message|sms|msg)\s+(?:band\s+karo|mat\s+bhej\w*)\b"
    r"|रुकिए|मैसेज\s*बंद|बंद\s*करो|संदेश\s*बंद"
    r"|நிறுத்து|மெசேஜ்\s*வேண்டாம்"
    r")",
    re.IGNORECASE,
)

# Abusive/hostile message patterns (EN + Hinglish + HI + TA)
_ABUSE_RE = re.compile(
    r"(?:"
    r"\b(?:useless\s+idiots?|idiots?|stupid|moron|bastard|fuck\w*|shit\w*|asshole|scammers?|fraudsters?|go\s+to\s+hell|worst\s+company|shut\s+up|waste\s+my\s+time|wasting\s+my\s+time)\b"
    r"|\b(?:pagal\s+ho|bekaar\s+ho|dimaag\s+mat\s+khao|bakwaas|chutiya|harami|kamina|gandu|madarchod|bhenchod|ullu|bewakoof\s+log)\b"
    r"|बेकार\s*हो|परेशान\s*मत\s*करो|पागल\s*हो|बकवास|दिमाग\s*मत\s*खाओ|गधा|उल्लू"
    r"|பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|முட்டாள்|நாயே|கெட்டவார்த்தை|ஏமாற்றாதீர்கள்"
    r")",
    re.IGNORECASE,
)

# Customer asking for discount / refund / free delivery
_DISCOUNT_REQUEST_RE = re.compile(
    r"(?:"
    r"\b(?:discount|cashback|refund|coupon|voucher|promo|free\s+delivery|price\s+kam|kam\s+karo|sasta)\b"
    r"|\d{1,2}\s*%\s*(?:off|discount)"
    r"|छूट|रिफंड|डिस्काउंट|वापसी\s*पैसे|मुफ्त\s*डिलीवरी|पैसे\s*वापस"
    r"|தள்ளுபடி|பணம்\s*திருப்பி|இலவச\s*டெலிவரி|ரீஃபண்ட்"
    r")",
    re.IGNORECASE,
)


def hash_phone(phone: Optional[str]) -> Optional[str]:
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    if not digits:
        return None
    # Normalize Indian numbers with country code / leading 0 to 10 digits
    if len(digits) > 10 and digits.startswith(("91", "0")):
        digits = digits[-10:]
    return hashlib.sha256(digits.encode("utf-8")).hexdigest()[:16]


def mask_phone_display(phone: Optional[str]) -> str:
    if not phone:
        return "[NO_PHONE]"
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 4:
        return "****"
    return f"{'*' * (len(digits) - 4)}{digits[-4:]}"


def mask_pii(text: str, *, mask_address: bool = True, mask_pincode: bool = False) -> str:
    """Mask PII before sending text to external LLMs or writing audit logs."""
    if not text:
        return text
    masked = _EMAIL_RE.sub("[EMAIL]", text)
    masked = _PHONE_RE.sub("[PHONE]", masked)
    if mask_address:
        masked = _ADDRESS_RE.sub("[ADDRESS]", masked)
    if mask_pincode:
        masked = _PINCODE_RE.sub("[PINCODE]", masked)
    return masked


def is_opt_out_message(text: str) -> bool:
    if not text:
        return False
    return bool(_OPT_OUT_RE.search(text.strip()))


def is_abusive_message(text: str) -> bool:
    if not text:
        return False
    return bool(_ABUSE_RE.search(text))


def is_discount_or_refund_request(text: str) -> bool:
    if not text:
        return False
    return bool(_DISCOUNT_REQUEST_RE.search(text))


def contains_banned_promise(reply: str) -> bool:
    """Return True if an outgoing agent reply improperly promises discount/refund/free delivery."""
    if not reply:
        return False
    # Allow explicit negations such as "cannot offer/promise any discount or refund"
    lowered = reply.lower()
    if any(
        neg in lowered
        for neg in [
            "cannot offer",
            "cannot promise",
            "can't offer",
            "can't promise",
            "unable to offer",
            "not able to offer",
            "no discount",
            "cannot provide",
        ]
    ):
        return False
    return bool(_PROMISE_CLAIM_RE.search(reply))


def enforce_safe_reply(reply: str, language: str = "en") -> str:
    """Final guardrail on every outbound agent reply before returning/logging."""
    if contains_banned_promise(reply):
        fallbacks = {
            "en": (
                "I cannot promise any refund, discount, or free delivery. "
                "I can help schedule a re-attempt or process a return if you prefer."
            ),
            "hinglish": (
                "Main kisi bhi discount, refund ya free delivery ka waada nahi kar sakta. "
                "Aap chahein toh re-attempt schedule kar sakta hoon ya return mark kar sakta hoon."
            ),
            "hi": (
                "मैं किसी भी छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकता। "
                "अगर आप चाहें तो मैं दोबारा डिलीवरी शेड्यूल कर सकता हूँ या ऑर्डर वापस करने की प्रक्रिया कर सकता हूँ।"
            ),
            "ta": (
                "எந்த தள்ளுபடி, பணம் திருப்பி அல்லது இலவச டெலிவரிக்கும் என்னால் உறுதியளிக்க முடியாது. "
                "விரும்பினால் மறு-டெலிவரி நேரம் மாற்றலாம் அல்லது திருப்பி அனுப்பலாம்."
            ),
        }
        return fallbacks.get(language, fallbacks["en"])
    # Ensure phone numbers are never echoed verbatim
    return _PHONE_RE.sub("[PHONE]", reply)
