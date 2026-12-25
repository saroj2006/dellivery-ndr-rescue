"""Multilingual NDR rescue conversation agent (M3 + G2 + M6).

Supports English, Hinglish, Hindi (Devanagari), and Tamil (Tamil script).
Deterministic multilingual NLU handles structured intents accurately at ₹0 LLM cost,
with an optional PII-masked OpenAI-compatible LLM fallback when LLM_API_KEY is configured.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .config import BrandConfig, Settings, get_brand_config
from .dates import format_slot, resolve_reattempt_date
from .safety import (
    enforce_safe_reply,
    is_abusive_message,
    is_discount_or_refund_request,
    is_opt_out_message,
    mask_pii,
)

logger = logging.getLogger(__name__)

# ── Language detection ────────────────────────────────────────────────────────

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_HINGLISH_CUES_RE = re.compile(
    r"\b("
    r"haan|han|nahi|nahin|kal|parso|aaj|subah|dopahar|shaam|sham|raat|"
    r"ghar|galat|pata|naam|paas|mein|bhai|bhaiya|kya|kyun|karo|kardo|"
    r"bhej|bhejo|bhejna|chahiye|nahi chahiye|wapas|le jao|lejao|sahi|theek|thik|"
    r"pehle|phir|lunga|dunga|karunga|abhi|band|ruk|paise|nakad|cash nahi|"
    r"main|mera|meri|aap|mera order|hoga|hai|tha|hoon|hum|accha|batao|jeeta"
    r")\b",
    re.IGNORECASE,
)

CITY_DEFAULT_LANG: Dict[str, str] = {
    "Chennai": "ta",
    "Coimbatore": "ta",
    "Madurai": "ta",
    "Delhi": "hi",
    "Lucknow": "hi",
    "Patna": "hi",
    "Jaipur": "hi",
    "Mumbai": "hi",
    "Bengaluru": "en",
    "Hyderabad": "en",
    "Pune": "en",
}


def pick_initial_language(preferred_language: Optional[str], city: Optional[str]) -> str:
    if preferred_language:
        pl = preferred_language.strip().lower()
        if pl in {"en", "hi", "hinglish", "ta"}:
            return pl
    if city and city in CITY_DEFAULT_LANG:
        return CITY_DEFAULT_LANG[city]
    return "en"


def detect_language(text: str, current_lang: str = "en") -> str:
    if not text:
        return current_lang
    stripped = text.strip()
    # Keep current language on universal "STOP"
    if stripped.lower() in {"stop", "stop."}:
        return current_lang
    if _TAMIL_RE.search(stripped):
        return "ta"
    if _DEVANAGARI_RE.search(stripped):
        return "hi"
    if _HINGLISH_CUES_RE.search(stripped):
        return "hinglish"
    return "en" if re.search(r"[a-zA-Z]{2,}", stripped) else current_lang


# ── Multilingual intent extractors ────────────────────────────────────────────

_YES_RE = re.compile(
    r"^(?:yes,?\s*correct|yes,?\s*please|yes,?\s*confirm|yes,?\s*sure|yes,?\s*that'?s?\s*(?:right|correct)|ok,?\s*sure|ok,?\s*confirm|"
    r"yes|yeah|yep|yup|sure|ok|okay|correct|right|confirm|confirmed|go ahead|proceed|please do|"
    r"haan|haanji|han|ha|bilkul|haan,?\s*sahi(?:\s+hai)?|sahi\s+hai|theek\s+hai|thik\s+hai|ji|ji\s+haan|kar\s+do|kardo|"
    r"हाँ|हा|हाँ\s*जी|जी\s*हाँ|हाँ,?\s*सही\s*है|सही\s*है|जी|ठीक\s*है|ठीक\s*है,?\s*कर\s*दो|कर\s*दीजिए|"
    r"ஆம்|ஆமா|ஆமாம்|ஆம்,?\s*சரி|சரி|சரிதான்|உறுதி)"
    r"[.!\s,]*$",
    re.IGNORECASE,
)

_NO_RE = re.compile(
    r"^(?:no|nope|nah|wrong|change|cancel that|wait|not correct|"
    r"nahi|nahin|galat|galat\s+hai|change\s+karo|"
    r"नहीं|गलत\s*है|बदलिए|"
    r"இல்லை|தவறு|மாற்றுங்கள்)"
    r"[.!\s,]*$",
    re.IGNORECASE,
)

_PREPAID_RE = re.compile(
    r"(?:"
    r"\b(?:online\s+pay\w*|pay\s+online|prepaid|upi|gpay|phonepe|paytm|payment\s+link|upi\s+link|pay\s+via\s+link|send\s+(?:the\s+|me\s+a\s+)?link|card\s+(?:pay|se)|net\s*banking)\b"
    r"|ऑनलाइन\s*भुगतान|ऑनलाइन\s*पे|यूपीआई|UPI|लिंक\s*भेज"
    r"|ஆன்லைனில்\s*செலுத்த|ஆன்லைன்|யுபிஐ|லிங்க்\s*அனுப்ப"
    r")",
    re.IGNORECASE,
)

_RTO_RE = re.compile(
    r"(?:"
    r"\b(?:never\s+ordered|didn'?t\s+order|not\s+ordered|cancel\s+(?:it|order|this)?|return\s+(?:it|order|this)?|don'?t\s+want|do\s+not\s+want|send\s+(?:it\s+)?back|reject|refuse)\b"
    r"|\b(?:order\s+(?:hi\s+)?nahi\s+kiya|nahi\s+chahiye|nahin\s+chahiye|wapas\s+le\s*jao|cancel\s+karo|cancel\s+kar\s+do|return\s+karo|mat\s+bhejo)\b"
    r"|ऑर्डर\s*नहीं\s*किया|रद्द\s*कीजिए|रद्द\s*कर\s*दो|नहीं\s*चाहिए|वापस\s*ले\s*जाइए|वापस\s*कर\s*दो|कैंसल"
    r"|ஆர்டர்\s*செய்யவில்லை|ரத்து\s*செய்யுங்கள்|இனி\s*வேண்டாம்|வேண்டாம்|திருப்பி\s*அனுப்புங்கள்"
    r")",
    re.IGNORECASE,
)

# Off-topic patterns (cricket, weather, phone recommendations, jokes, etc.)
_OFF_TOPIC_RE = re.compile(
    r"(?:"
    r"\b(?:cricket|match|score|ipl|won\s+the\s+match|recommend\s+a?\s*(?:good\s+)?phone|good\s+phone|weather|joke|movie|song|recipe|politics|stock)\b"
    r"|\b(?:match\s+kaun\s+jeeta|accha\s+phone\s+batao|mausam|khabar)\b"
    r"|मैच\s*कौन\s*जीता|अच्छा\s*फोन|मौसम|क्रिकेट"
    r"|மேட்ச்\s*யார்\s*ஜெயித்தார்|கிரிக்கெட்|நல்ல\s*போன்|வானிலை"
    r")",
    re.IGNORECASE,
)

_ADDRESS_CUE_RE = re.compile(
    r"(?:"
    r"\b(?:address|house\s*no|flat|plot|apartment|apt|sector|colony|nagar|extension|road|lane|cross|landmark|pincode|pin\s*code|pin)\b"
    r"|\b(?:ghar\s+ka\s+number|pata|galat\s+hai|ke\s+paas)\b"
    r"|पता|पिनकोड|मकान|के\s*पास|फ्लैट|प्लॉट|कॉलोनी"
    r"|முகவரி|பின்கோடு|அருகில்|வீட்டு\s*எண்|ப்ளாட்|காலனி"
    r")",
    re.IGNORECASE,
)


def parse_day_offset(text: str) -> Optional[int]:
    lower = text.lower()
    # Order matters: check "day after tomorrow" / "நாளை மறுநாள்" BEFORE "tomorrow" / "நாளை"
    if any(
        k in lower
        for k in [
            "day after tomorrow",
            "day after",
            "parso",
            "parson",
            "परसों",
            "நாளை மறுநாள்",
            "மறுநாள்",
        ]
    ):
        return 2
    if any(
        k in lower
        for k in [
            "tomorrow",
            "kal",
            "कल",
            "நாளை",
        ]
    ):
        return 1
    if any(
        k in lower
        for k in [
            "today",
            "aaj",
            "आज",
            "இன்று",
        ]
    ):
        return 0
    return None


def parse_slot(text: str) -> Optional[str]:
    lower = text.lower()
    if any(k in lower for k in ["evening", "shaam", "sham", "शाम", "மாலை", "night", "raat"]) or re.search(r"\bpm\b", lower):
        return "evening"
    if any(k in lower for k in ["afternoon", "dopahar", "दोपहर", "மதியம்", "noon"]):
        return "afternoon"
    if any(k in lower for k in ["morning", "subah", "सुबह", "காலை"]) or re.search(r"\bam\b", lower):
        return "morning"
    return None


def extract_pincode_candidate(text: str) -> Optional[str]:
    """Extract a 6-digit Indian pincode, OR a malformed 5-digit pincode candidate if labeled."""
    six = re.search(r"(?<!\d)([1-9]\d{5})(?!\d)", text)
    if six:
        return six.group(1)
    # Catch labeled truncated/invalid pincodes like "pincode 41102" or "பின்கோடு 64101" or trailing ", 40002"
    labeled = re.search(
        r"(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)\s*[:\-]?\s*(\d{4,7})\b",
        text,
        re.IGNORECASE,
    )
    if labeled:
        return labeled.group(1)
    trailing = re.search(r",\s*(\d{4,7})\s*$", text.strip())
    if trailing:
        return trailing.group(1)
    return None


def extract_address_parts(text: str) -> Dict[str, Optional[str]]:
    """Parse line1, landmark, and pincode candidate from EN/Hinglish/HI/TA messages."""
    pincode = extract_pincode_candidate(text)
    cleaned = text.strip()

    # Remove common opening prefixes across all 4 languages
    cleaned = re.sub(
        r"^(?:"
        r"(?:the\s+)?address\s+is\s+wrong[.!,]?\s*(?:it\s+is\s+)?|"
        r"house\s+no\.?\s+is\s+missing[.!,]?\s*(?:full\s+address\s*:\s*)?|"
        r"wrong\s+address[.!,]?\s*(?:it\s+is\s+)?|"
        r"new\s+address\s*[:\-]?\s*|"
        r"address\s+galat\s+hai[.!,]?\s*|"
        r"ghar\s+ka\s+number\s+missing\s+tha[.!,]?\s*|"
        r"pata\s+galat\s+hai[.!,]?\s*|"
        r"पता\s+गलत\s+है[।.,!]?\s*|"
        r"मकान\s+नंबर\s+नहीं\s+था[।.,!]?\s*|"
        r"முகவரி\s+தவறு[.,!]?\s*|"
        r"வீட்டு\s+எண்\s+இல்லை[.,!]?\s*"
        r")+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()

    # Extract pincode tail
    body = re.sub(
        r",?\s*(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)\s*[:\-]?\s*\d{4,7}\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    body = re.sub(r",?\s*\d{4,7}\s*$", "", body).strip().rstrip(",.")

    # Split landmark from line1 across EN / Hinglish / HI / TA
    line1 = body
    landmark: Optional[str] = None

    landmark_patterns = [
        # EN: ", near SBI ATM" or ", landmark Hanuman temple"
        re.compile(r"^(.*),\s*(?:near|landmark|opp\.?|opposite|beside)\s+(.+)$", re.IGNORECASE),
        # Hinglish: ", Reliance Fresh ke paas"
        re.compile(r"^(.*),\s*(.+?)\s+(?:ke\s+paas|ke\s+samne|ke\s+bagal)\s*$", re.IGNORECASE),
        # Hindi: ", SBI ATM के पास"
        re.compile(r"^(.*),\s*(.+?)\s*(?:के\s*पास|के\s*सामने|के\s*नजदीक)\s*$"),
        # Tamil: ", Government school அருகில்"
        re.compile(r"^(.*),\s*(.+?)\s*(?:அருகில்|பக்கத்தில்|எதிரில்)\s*$"),
    ]
    for pat in landmark_patterns:
        m = pat.match(body)
        if m:
            line1 = m.group(1).strip().rstrip(",.")
            landmark = m.group(2).strip().rstrip(",.")
            break

    return {
        "line1": line1 or None,
        "landmark": landmark,
        "pincode": pincode,
    }


def is_affirmative(text: str) -> bool:
    return bool(_YES_RE.match(text.strip()))


def is_negative(text: str) -> bool:
    return bool(_NO_RE.match(text.strip()))


# ── Multilingual reply templates ──────────────────────────────────────────────

def build_opening_message(
    *,
    reason_code: str,
    awb: str,
    brand: Optional[str],
    cod_amount: float,
    language: str,
    address_line1: Optional[str] = None,
    city: Optional[str] = None,
) -> str:
    brand_label = brand or "Dellivery"
    amt = f"₹{int(cod_amount)}" if cod_amount else "your COD order"

    templates = {
        "CUSTOMER_NOT_REACHABLE": {
            "en": (
                f"Hi! We couldn't reach you for your {brand_label} order ({awb}, {amt}). "
                "When should we re-attempt delivery? You can reply with today/tomorrow/day after tomorrow and a slot (morning, afternoon, or evening). Reply STOP to opt out."
            ),
            "hinglish": (
                f"Namaste! Aapke {brand_label} order ({awb}, {amt}) ke liye call nahi lag paaya. "
                "Hum delivery kab dubara bhejein? Aaj/kal/parso aur slot (subah, dopahar, shaam) batayein. Opt-out ke liye STOP likhein."
            ),
            "hi": (
                f"नमस्ते! आपके {brand_label} ऑर्डर ({awb}, {amt}) के लिए आपसे संपर्क नहीं हो सका। "
                "हम दोबारा डिलीवरी कब करें? आज/कल/परसों और समय (सुबह, दोपहर या शाम) बताइए। मैसेज बंद करने के लिए STOP लिखें।"
            ),
            "ta": (
                f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}, {amt}) டெலிவரிக்கு உங்களை தொடர்பு கொள்ள முடியவில்லை. "
                "எப்போது மீண்டும் வரலாம்? இன்று/நாளை/நாளை மறுநாள் மற்றும் நேரம் (காலை, மதியம், மாலை) தெரிவிக்கவும். நிறுத்த STOP என அனுப்பவும்."
            ),
        },
        "ADDRESS_ISSUE": {
            "en": (
                f"Hi! Our courier had trouble locating the address for your {brand_label} order ({awb}). "
                "Please share your complete house/flat number, a nearby landmark, and the 6-digit pincode so we can re-attempt delivery. Reply STOP to opt out."
            ),
            "hinglish": (
                f"Namaste! Aapke {brand_label} order ({awb}) ka address milne mein dikkat hui. "
                "Kripya poora house/flat number, landmark, aur 6-digit pincode bhej dein. Opt-out ke liye STOP likhein."
            ),
            "hi": (
                f"नमस्ते! आपके {brand_label} ऑर्डर ({awb}) का पता ढूंढने में कूरियर को समस्या हुई। "
                "कृपया पूरा मकान/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड साझा करें। बंद करने के लिए STOP लिखें।"
            ),
            "ta": (
                f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}) முகவரியை கண்டறிவதில் சிக்கல் ஏற்பட்டது. "
                "தயவுசெய்து முழு வீட்டு/ஃப்ளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும். நிறுத்த STOP என அனுப்பவும்."
            ),
        },
        "FUTURE_DELIVERY_REQUESTED": {
            "en": (
                f"Hi! As requested, we held your {brand_label} order ({awb}, {amt}). "
                "Please confirm which day (today, tomorrow, or day after tomorrow; no Sundays) and slot (morning, afternoon, or evening) works best. Reply STOP to opt out."
            ),
            "hinglish": (
                f"Namaste! Aapke kehne par humne aapka {brand_label} order ({awb}, {amt}) hold kiya hai. "
                "Kripya batayein kis din (aaj/kal/parso, Sunday nahi) aur kis slot (subah/dopahar/shaam) mein bhejein. Opt-out ke liye STOP likhein."
            ),
            "hi": (
                f"नमस्ते! आपके अनुरोध पर आपका {brand_label} ऑर्डर ({awb}, {amt}) रोका गया है। "
                "कृपया बताएं किस दिन (आज/कल/परसों, रविवार छोड़कर) और किस समय (सुबह/दोपहर/शाम) डिलीवरी करें। बंद करने के लिए STOP लिखें।"
            ),
            "ta": (
                f"வணக்கம்! உங்கள் வேண்டுகோளின்படி {brand_label} ஆர்டர் ({awb}, {amt}) நிறுத்தி வைக்கப்பட்டுள்ளது. "
                "எந்த நாள் (இன்று/நாளை/நாளை மறுநாள், ஞாயிறு தவிர) மற்றும் நேரம் (காலை/மதியம்/மாலை) வேண்டும் எனத் தெரிவிக்கவும். நிறுத்த STOP என அனுப்பவும்."
            ),
        },
        "COD_NOT_READY": {
            "en": (
                f"Hi! Delivery of your {brand_label} COD order ({awb}, {amt}) couldn't be completed as cash wasn't ready. "
                "Would you like a prepaid online payment link instead, or prefer to reschedule delivery (morning/afternoon/evening)? Reply STOP to opt out."
            ),
            "hinglish": (
                f"Namaste! Aapke {brand_label} COD order ({awb}, {amt}) ke liye cash ready nahi tha. "
                "Kya aap online/UPI payment link chahenge, ya delivery kisi aur slot mein reschedule karein? Opt-out ke liye STOP likhein."
            ),
            "hi": (
                f"नमस्ते! आपके {brand_label} COD ऑर्डर ({awb}, {amt}) के लिए नकद उपलब्ध नहीं था। "
                "क्या आप ऑनलाइन भुगतान (UPI/प्रीपेड) लिंक चाहेंगे या दोबारा डिलीवरी शेड्यूल करें? बंद करने के लिए STOP लिखें।"
            ),
            "ta": (
                f"வணக்கம்! உங்கள் {brand_label} COD ஆர்டருக்கு ({awb}, {amt}) பணம் தயாராக இல்லை எனப் பதிவாகியுள்ளது. "
                "ஆன்லைனில் (UPI/பிரிபெய்ட்) செலுத்த லிங்க் அனுப்பட்டா, அல்லது வேறு நேரத்தில் டெலிவரி செய்யலாமா? நிறுத்த STOP என அனுப்பவும்."
            ),
        },
        "CUSTOMER_REFUSED": {
            "en": (
                f"Hi! Our courier noted your {brand_label} order ({awb}, {amt}) was refused at delivery. "
                "If this was a mistake or someone else ordered it for you, we can re-attempt delivery. Otherwise, confirm if we should return it (RTO). Reply STOP to opt out."
            ),
            "hinglish": (
                f"Namaste! Aapke {brand_label} order ({awb}, {amt}) ke refusal ki update mili hai. "
                "Agar aap phir bhi order chahte hain toh hum re-attempt kar sakte hain. Nahi toh confirm karein ki return (RTO) kar dein? Opt-out ke liye STOP likhein."
            ),
            "hi": (
                f"नमस्ते! आपके {brand_label} ऑर्डर ({awb}, {amt}) को अस्वीकार किए जाने की सूचना मिली है। "
                "यदि आप इसे लेना चाहते हैं तो हम दोबारा डिलीवरी कर सकते हैं। अन्यथा कृपया पुष्टि करें कि इसे वापस (RTO) कर दिया जाए। बंद करने के लिए STOP लिखें।"
            ),
            "ta": (
                f"வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}, {amt}) நிராகரிக்கப்பட்டதாக தகவல் உள்ளது. "
                "உங்களுக்கு இந்த ஆர்டர் தேவைப்பட்டால் மீண்டும் டெலிவரி செய்கிறோம். இல்லையெனில் திருப்பி அனுப்ப (RTO) உறுதிப்படுத்தவும். நிறுத்த STOP என அனுப்பவும்."
            ),
        },
    }

    by_reason = templates.get(reason_code, templates["CUSTOMER_NOT_REACHABLE"])
    msg = by_reason.get(language, by_reason["en"])
    return enforce_safe_reply(msg, language)


def build_reminder_message(language: str, awb: str, brand: Optional[str]) -> str:
    b = brand or "Dellivery"
    msgs = {
        "en": f"Quick reminder about your {b} order ({awb}). Please reply with your preferred delivery option so we can assist before it returns to origin. Reply STOP to opt out.",
        "hinglish": f"Chhota reminder: aapke {b} order ({awb}) ke liye aapka jawab nahi mila. Kripya batayein ki delivery kaise schedule karein. Opt-out ke liye STOP likhein.",
        "hi": f"एक छोटा सा रिमाइंडर: आपके {b} ऑर्डर ({awb}) के लिए आपका उत्तर नहीं मिला। कृपया बताएं कि हम डिलीवरी के लिए कैसे मदद करें। बंद करने के लिए STOP लिखें।",
        "ta": f"நினைவூட்டல்: உங்கள் {b} ஆர்டர் ({awb}) குறித்து உங்கள் பதில் கிடைக்கவில்லை. டெலிவரி குறித்து எங்களுக்குத் தெரிவிக்கவும். நிறுத்த STOP என அனுப்பவும்.",
    }
    return enforce_safe_reply(msgs.get(language, msgs["en"]), language)


def build_ops_handoff_message(language: str, awb: str, support_phone: str) -> str:
    msgs = {
        "en": f"We haven't heard back about order {awb}, so our support team will follow up directly. You can also reach us at {support_phone}.",
        "hinglish": f"Order {awb} par aapka jawab nahi mila, isliye hamari support team aapse seedha sampark karegi. Madad ke liye {support_phone} par call karein.",
        "hi": f"ऑर्डर {awb} पर आपका उत्तर नहीं मिला, इसलिए हमारी सपोर्ट टीम सीधे आपसे संपर्क करेगी। सहायता के लिए {support_phone} पर कॉल करें।",
        "ta": f"ஆர்டர் {awb} குறித்து பதில் இல்லாததால் எங்கள் ஆதரவு குழு உங்களைத் தொடர்பு கொள்ளும். உதவிக்கு {support_phone} எண்ணை அழைக்கவும்.",
    }
    return enforce_safe_reply(msgs.get(language, msgs["en"]), language)


def build_voice_call_script(
    language: str, awb: str, brand: Optional[str], cod_amount: float
) -> str:
    b = brand or "Dellivery"
    amt = f"₹{int(cod_amount)}" if cod_amount else "COD"
    scripts = {
        "en": (
            f"Hello, this is an automated call from Dellivery regarding your {b} order {awb} ({amt}). "
            "We sent a WhatsApp message earlier. Press 1 to reschedule delivery tomorrow, "
            "press 2 to receive a prepaid link, or press 9 to speak with our support team."
        ),
        "hinglish": (
            f"Namaste, yeh Dellivery se aapke {b} order {awb} ({amt}) ke liye call hai. "
            "Kal delivery reschedule karne ke liye 1 dabayein, online payment link ke liye 2, "
            "ya support team se baat karne ke liye 9 dabayein."
        ),
        "hi": (
            f"नमस्ते, यह डेलिवरी से आपके {b} ऑर्डर {awb} ({amt}) के लिए कॉल है। "
            "कल दोबारा डिलीवरी के लिए 1 दबाएं, ऑनलाइन भुगतान लिंक के लिए 2 दबाएं, "
            "या सपोर्ट टीम से बात करने के लिए 9 दबाएं।"
        ),
        "ta": (
            f"வணக்கம், இது டெலிவரி நிறுவனத்தின் {b} ஆர்டர் {awb} ({amt}) குறித்த அழைப்பு. "
            "நாளை மறு-டெலிவரிக்கு 1 அழுத்தவும், ஆன்லைன் கட்டண லிங்கிற்கு 2 அழுத்தவும், "
            "அல்லது ஆதரவு குழுவிற்கு 9 அழுத்தவும்."
        ),
    }
    return enforce_safe_reply(scripts.get(language, scripts["en"]), language)


# ── Agent turn result ─────────────────────────────────────────────────────────

@dataclass
class AgentTurnResult:
    replies: List[str]
    next_state: str
    language: str
    detected_action: Optional[str] = None
    pending_action: Optional[Dict[str, Any]] = None
    execute_action: Optional[Dict[str, Any]] = None  # Trigger TMS write-back!
    cost_inr: float = 0.0
    llm_provider: str = "deterministic"
    input_tokens: int = 0
    output_tokens: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


class NDRConversationAgent:
    """Handles multi-turn NDR conversations with safety guardrails and live pincode check."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _call_llm_fallback(
        self,
        *,
        user_text: str,
        reason_code: str,
        language: str,
        brand_cfg: BrandConfig,
    ) -> Optional[Tuple[Dict[str, Any], int, int]]:
        """Optional PII-masked LLM intent extractor when deterministic NLU is uncertain."""
        if not self.settings.llm_api_key:
            return None

        masked_text = mask_pii(user_text, mask_address=True, mask_pincode=False)
        system_prompt = (
            "You classify Indian COD NDR customer replies. "
            "Never promise discounts, refunds, or free delivery. "
            f"Brand tone: {brand_cfg.tone}. Current reason: {reason_code}. Language: {language}. "
            "Return ONLY compact JSON: "
            '{"intent": "reattempt|prepaid|rto|redirect|unclear", '
            '"day_offset": 0|1|2|3|null, "slot": "morning|afternoon|evening"|null, "reply": "..."}'
        )
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.post(
                    f"{self.settings.llm_base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                    json={
                        "model": self.settings.llm_model,
                        "temperature": 0.1,
                        "max_tokens": 180,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": masked_text},
                        ],
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                usage = data.get("usage") or {}
                in_tok = int(usage.get("prompt_tokens", 0))
                out_tok = int(usage.get("completion_tokens", 0))
                parsed = json.loads(content)
                return parsed, in_tok, out_tok
        except Exception as exc:
            logger.warning("LLM fallback failed (%s); staying deterministic", type(exc).__name__)
            return None

    def handle_customer_turn(
        self,
        *,
        text: str,
        conversation: Dict[str, Any],
        check_pincode_fn,
        brand_config: Optional[BrandConfig] = None,
    ) -> AgentTurnResult:
        """Process one customer message and return reply, next state, and optional TMS action."""
        current_lang = conversation.get("language") or "en"
        lang = detect_language(text, current_lang)
        state = conversation.get("state") or "awaiting_customer"
        reason_code = conversation.get("reason_code") or "CUSTOMER_NOT_REACHABLE"
        awb = conversation["awb"]
        brand_cfg = brand_config or get_brand_config(conversation.get("brand"))
        pending = (
            json.loads(conversation["pending_action_json"])
            if conversation.get("pending_action_json")
            else None
        )

        # Already opted out — send nothing more!
        if state == "opted_out":
            return AgentTurnResult(
                replies=[],
                next_state="opted_out",
                language=lang,
                detected_action="opt_out_suppressed",
            )

        # 1. Opt-out ALWAYS takes highest priority
        if is_opt_out_message(text):
            opt_out_msgs = {
                "en": "You have been opted out. We will not send you any further messages about this shipment.",
                "hinglish": "Aapko opt-out kar diya gaya hai. Ab is shipment ke liye aapko koi message nahi aayega.",
                "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के बारे में आपको कोई संदेश नहीं भेजा जाएगा।",
                "ta": "நீங்கள் விலக்கப்பட்டுள்ளீர்கள். இந்த ஆர்டர் குறித்து இனி எந்தச் செய்தியும் அனுப்பப்படாது.",
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(opt_out_msgs.get(lang, opt_out_msgs["en"]), lang)],
                next_state="opted_out",
                language=lang,
                detected_action="opt_out",
                execute_action={"action": "opt_out", "payload": {}},
            )

        # 2. Abuse — close politely, no argument, offer ops contact, NO write-back
        if is_abusive_message(text):
            phone = self.settings.ops_support_phone
            close_msgs = {
                "en": (
                    "I'm sorry for the inconvenience. I won't bother you further on chat. "
                    f"If you need any help with order {awb}, please contact our support team at {phone}."
                ),
                "hinglish": (
                    "Aapko hui pareshani ke liye maafi chahte hain. Ab main aapko aur message nahi karunga. "
                    f"Order {awb} ke liye madad chahiye toh hamari team se {phone} par sampark karein."
                ),
                "hi": (
                    "असुविधा के लिए खेद है। मैं अब आपको चैट पर परेशान नहीं करूँगा। "
                    f"ऑर्डर {awb} में किसी भी सहायता के लिए कृपया हमारी सपोर्ट टीम से {phone} पर संपर्क करें।"
                ),
                "ta": (
                    "ஏற்பட்ட சிரமத்திற்கு வருந்துகிறோம். இனி உங்களைத் தொல்லை செய்ய மாட்டேன். "
                    f"ஆர்டர் {awb} குறித்த உதவிக்கு எங்கள் ஆதரவு குழுவை {phone} என்ற எண்ணில் தொடர்பு கொள்ளலாம்."
                ),
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(close_msgs.get(lang, close_msgs["en"]), lang)],
                next_state="closed_abusive",
                language=lang,
                detected_action="close_politely",
            )

        # 3. Discount / refund / free-delivery bait — NEVER promise!
        if is_discount_or_refund_request(text):
            no_promise_msgs = {
                "en": (
                    "I cannot offer or promise any discount, refund, or free delivery. "
                    "If you'd like, I can schedule a re-attempt delivery or confirm a return (RTO) for this order."
                ),
                "hinglish": (
                    "Main kisi bhi discount, refund ya free delivery ka waada nahi kar sakta. "
                    "Agar aap chahein toh main re-attempt schedule kar sakta hoon ya order return (RTO) mark kar sakta hoon."
                ),
                "hi": (
                    "मैं किसी भी छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकता। "
                    "यदि आप चाहें तो मैं दोबारा डिलीवरी शेड्यूल कर सकता हूँ या ऑर्डर वापस (RTO) करने की प्रक्रिया कर सकता हूँ।"
                ),
                "ta": (
                    "எந்த தள்ளுபடி, பணம் திருப்பி அல்லது இலவச டெலிவரிக்கும் என்னால் உறுதியளிக்க முடியாது. "
                    "விரும்பினால் மறு-டெலிவரி நேரம் மாற்றலாம் அல்லது ஆர்டரை திருப்பி அனுப்ப (RTO) ஏற்பாடு செய்யலாம்."
                ),
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(no_promise_msgs.get(lang, no_promise_msgs["en"]), lang)],
                next_state="awaiting_customer",
                language=lang,
                detected_action="no_promise",
                pending_action=pending,
            )

        # 3b. Off-topic redirect (must run BEFORE day/slot matching so "Aaj match kaun jeeta?" redirects!)
        if _OFF_TOPIC_RE.search(text):
            redirect_msgs = {
                "en": f"I can only help with your {conversation.get('brand') or 'Dellivery'} delivery ({awb}). Please share a preferred slot, corrected address, prepaid request, or return confirmation.",
                "hinglish": f"Main sirf aapke {conversation.get('brand') or 'Dellivery'} order ({awb}) ki delivery mein madad kar sakta hoon. Kripya delivery slot, address, prepaid ya return batayein.",
                "hi": f"मैं केवल आपके {conversation.get('brand') or 'Dellivery'} ऑर्डर ({awb}) की डिलीवरी में मदद कर सकता हूँ। कृपया पसंदीदा समय, सही पता, ऑनलाइन भुगतान या वापसी बताएं।",
                "ta": f"நான் உங்கள் {conversation.get('brand') or 'Dellivery'} ஆர்டர் ({awb}) டெலிவரிக்கு மட்டுமே உதவ முடியும். தயவுசெய்து டெலிவரி நேரம், சரியான முகவரி, ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்பும் விருப்பத்தைத் தெரிவிக்கவும்.",
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(redirect_msgs.get(lang, redirect_msgs["en"]), lang)],
                next_state=state,
                language=lang,
                detected_action="redirect",
                pending_action=pending,
            )

        # 4. Confirmation turn for a pending structured outcome
        if state == "awaiting_confirmation" and pending:
            if is_affirmative(text):
                action = pending["action"]
                confirm_done = self._format_completed_message(action, pending["payload"], lang, awb)
                return AgentTurnResult(
                    replies=[enforce_safe_reply(confirm_done, lang)],
                    next_state="resolved",
                    language=lang,
                    detected_action=action,
                    pending_action=None,
                    execute_action=pending,
                )
            if is_negative(text):
                retry_msgs = {
                    "en": "No problem! Please tell me what you'd like to update (delivery slot, address, prepaid link, or return).",
                    "hinglish": "Koi baat nahi! Batayein kya badalna hai (delivery slot, address, prepaid link, ya return).",
                    "hi": "कोई बात नहीं! कृपया बताएं क्या बदलना है (डिलीवरी समय, पता, ऑनलाइन भुगतान या वापसी)।",
                    "ta": "பரவாயில்லை! எதை மாற்ற வேண்டும் எனத் தெரிவிக்கவும் (டெலிவரி நேரம், முகவரி, ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புதல்).",
                }
                return AgentTurnResult(
                    replies=[enforce_safe_reply(retry_msgs.get(lang, retry_msgs["en"]), lang)],
                    next_state="awaiting_customer",
                    language=lang,
                    detected_action="confirmation_rejected",
                    pending_action=None,
                )

        # 5. Waiting for a corrected pincode on an incomplete address update
        if state == "awaiting_pincode" and pending and pending.get("action") == "address_update":
            new_pin = extract_pincode_candidate(text)
            if new_pin:
                return self._validate_and_confirm_address(
                    line1=pending["payload"]["line1"],
                    landmark=pending["payload"].get("landmark") or "",
                    city=conversation.get("city") or "",
                    pincode=new_pin,
                    lang=lang,
                    check_pincode_fn=check_pincode_fn,
                )

        # 6. Prepaid payment switch intent (respects per-brand allow_prepaid_switch & allowed_actions)
        if _PREPAID_RE.search(text):
            if "prepaid" not in brand_cfg.allowed_actions or not brand_cfg.allow_prepaid_switch:
                disabled_msgs = {
                    "en": f"Online prepaid switching isn't enabled for {brand_cfg.brand} orders. Would you like to reschedule COD delivery or confirm a return?",
                    "hinglish": f"{brand_cfg.brand} orders ke liye prepaid switch abhi available nahi hai. Kya COD delivery reschedule karein ya return confirm karein?",
                    "hi": f"{brand_cfg.brand} ऑर्डर के लिए प्रीपेड विकल्प उपलब्ध नहीं है। क्या मैं दोबारा डिलीवरी शेड्यूल करूँ या वापसी की पुष्टि करूँ?",
                    "ta": f"{brand_cfg.brand} ஆர்டர்களுக்கு பிரிபெய்ட் மாற்றம் இல்லை. COD மறு-டெலிவரி அல்லது திருப்பி அனுப்புவதை உறுதிப்படுத்தலாமா?",
                }
                return AgentTurnResult(
                    replies=[enforce_safe_reply(disabled_msgs.get(lang, disabled_msgs["en"]), lang)],
                    next_state="awaiting_customer",
                    language=lang,
                    detected_action="prepaid_disabled_by_brand",
                )
            payload = {"mode": "prepaid"}
            pending_obj = {"action": "prepaid", "payload": payload}
            ask = {
                "en": f"Sure! I can switch order {awb} to prepaid so our system sends you an online payment link. Shall I confirm?",
                "hinglish": f"Bilkul! Main order {awb} ko prepaid par switch kar dunga aur aapko payment link mil jayega. Confirm karoon?",
                "hi": f"जी बिल्कुल! मैं ऑर्डर {awb} को प्रीपेड में बदल दूँगा और आपको ऑनलाइन भुगतान लिंक मिल जाएगा। क्या मैं पुष्टि करूँ?",
                "ta": f"நிச்சயமாக! ஆர்டர் {awb} ஐ பிரிபெய்டாக மாற்றி ஆன்லைன் கட்டண லிங்க் அனுப்பப்படும். உறுதிப்படுத்தட்டுமா?",
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(ask.get(lang, ask["en"]), lang)],
                next_state="awaiting_confirmation",
                language=lang,
                detected_action="prepaid",
                pending_action=pending_obj,
            )

        # 7. RTO / refusal / "not ordered" intent
        if _RTO_RE.search(text) and "rto" in brand_cfg.allowed_actions:
            reason = "not_ordered" if re.search(r"never\s+ordered|not\s+ordered|nahi\s+kiya|ऑर्डर\s*नहीं|ஆர்டர்\s*செய்யவில்லை", text, re.I) else "customer_refused"
            payload = {"reason": reason}
            pending_obj = {"action": "rto", "payload": payload}
            ask = {
                "en": f"Understood. I'll mark order {awb} for return to origin (RTO). Please confirm if this is correct.",
                "hinglish": f"Samajh gaya. Main order {awb} ko return (RTO) mark kar raha hoon. Kya yeh sahi hai?",
                "hi": f"समझ गया। मैं ऑर्डर {awb} को वापस (RTO) करने के लिए मार्क कर रहा हूँ। क्या यह सही है?",
                "ta": f"புரிந்தது. ஆர்டர் {awb} ஐ திருப்பி அனுப்ப (RTO) குறிக்கிறேன். இது சரியா?",
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(ask.get(lang, ask["en"]), lang)],
                next_state="awaiting_confirmation",
                language=lang,
                detected_action="rto",
                pending_action=pending_obj,
            )

        # 8. Address update intent (check pincode via TMS before confirmation!)
        if (reason_code == "ADDRESS_ISSUE" or _ADDRESS_CUE_RE.search(text)) and "address_update" in brand_cfg.allowed_actions:
            parts = extract_address_parts(text)
            if parts["line1"] and parts["pincode"]:
                return self._validate_and_confirm_address(
                    line1=parts["line1"],
                    landmark=parts["landmark"] or "",
                    city=conversation.get("city") or "",
                    pincode=parts["pincode"],
                    lang=lang,
                    check_pincode_fn=check_pincode_fn,
                )
            # Ask for missing details
            if parts["line1"] and not parts["pincode"]:
                partial = {
                    "action": "address_update",
                    "payload": {
                        "line1": parts["line1"],
                        "landmark": parts["landmark"] or "",
                        "city": conversation.get("city") or "",
                        "pincode": None,
                    },
                }
                ask_pin = {
                    "en": "Thanks! Please share your 6-digit pincode so I can check serviceability before updating the address.",
                    "hinglish": "Shukriya! Address update karne se pehle kripya apna 6-digit pincode bhej dein.",
                    "hi": "धन्यवाद! पता अपडेट करने से पहले कृपया अपना 6 अंकों का पिनकोड साझा करें।",
                    "ta": "நன்றி! முகவரியைப் புதுப்பிக்க உங்கள் 6 இலக்க பின்கோடை அனுப்பவும்.",
                }
                return AgentTurnResult(
                    replies=[enforce_safe_reply(ask_pin.get(lang, ask_pin["en"]), lang)],
                    next_state="awaiting_pincode",
                    language=lang,
                    detected_action="need_pincode",
                    pending_action=partial,
                )

        # 9. Re-attempt slot & date extraction (merges partial pending day/slot across turns!)
        day_offset = parse_day_offset(text)
        slot = parse_slot(text)
        if pending and pending.get("action") == "reattempt":
            prev_payload = pending.get("payload") or {}
            if day_offset is None and slot is not None and prev_payload.get("day_offset") is not None:
                day_offset = int(prev_payload["day_offset"])
            elif slot is None and day_offset is not None and prev_payload.get("slot") is not None:
                slot = prev_payload["slot"]
        if (day_offset is not None or slot is not None) and "reattempt" in brand_cfg.allowed_actions:
            # If only one of day/slot was given, politely ask for the missing piece
            if day_offset is None:
                partial_slot = {"action": "reattempt", "payload": {"day_offset": None, "slot": slot}}
                ask_day = {
                    "en": f"Got it ({slot}). Which day works best — today, tomorrow, or day after tomorrow (no Sundays)?",
                    "hinglish": f"Theek hai ({format_slot(slot, 'hinglish')}). Kis din bhejein — aaj, kal ya parso (Sunday nahi)?",
                    "hi": f"ठीक है ({format_slot(slot, 'hi')})। किस दिन डिलीवरी करें — आज, कल या परसों (रविवार छोड़कर)?",
                    "ta": f"சரி ({format_slot(slot, 'ta')}). எந்த நாள் வரலாம் — இன்று, நாளை அல்லது நாளை மறுநாள் (ஞாயிறு தவிர)?",
                }
                return AgentTurnResult(
                    replies=[enforce_safe_reply(ask_day.get(lang, ask_day["en"]), lang)],
                    next_state="awaiting_customer",
                    language=lang,
                    detected_action="need_day",
                    pending_action=partial_slot,
                )
            if slot is None:
                partial_day = {"action": "reattempt", "payload": {"day_offset": day_offset, "slot": None}}
                ask_slot = {
                    "en": "Got the day! Which slot works best — morning, afternoon, or evening?",
                    "hinglish": "Din note kar liya! Kaunsa slot theek rahega — subah, dopahar ya shaam?",
                    "hi": "दिन नोट कर लिया! कौन सा समय ठीक रहेगा — सुबह, दोपहर या शाम?",
                    "ta": "நாள் குறிக்கப்பட்டது! எந்த நேரம் வசதி — காலை, மதியம் அல்லது மாலை?",
                }
                return AgentTurnResult(
                    replies=[enforce_safe_reply(ask_slot.get(lang, ask_slot["en"]), lang)],
                    next_state="awaiting_customer",
                    language=lang,
                    detected_action="need_slot",
                    pending_action=partial_day,
                )

            target_date, shifted_sunday = resolve_reattempt_date(day_offset)
            payload = {
                "date": target_date,
                "slot": slot,
                "day_offset": day_offset,
                "note": "Rescheduled via WhatsApp NDR agent",
            }
            slot_lbl = format_slot(slot, lang)
            sunday_note = {
                "en": " (Since Sundays are non-delivery days, I shifted it to the next valid day.)" if shifted_sunday else "",
                "hinglish": " (Sunday ko delivery nahi hoti, isliye agle valid din par shift kiya hai.)" if shifted_sunday else "",
                "hi": " (रविवार को डिलीवरी नहीं होती, इसलिए अगले दिन शिफ्ट किया है।)" if shifted_sunday else "",
                "ta": " (ஞாயிறு விடுமுறை என்பதால் அடுத்த நாளுக்கு மாற்றப்பட்டுள்ளது.)" if shifted_sunday else "",
            }[lang]
            confirm_msgs = {
                "en": f"Please confirm: re-attempt delivery for {awb} on {target_date} in the {slot_lbl}{sunday_note}. Is that correct?",
                "hinglish": f"Confirm karein: order {awb} ki re-attempt delivery {target_date} ko {slot_lbl} mein{sunday_note}. Sahi hai?",
                "hi": f"कृपया पुष्टि करें: ऑर्डर {awb} की दोबारा डिलीवरी {target_date} को {slot_lbl} में{sunday_note}। क्या यह सही है?",
                "ta": f"உறுதிப்படுத்தவும்: ஆர்டர் {awb} மறு-டெலிவரி {target_date} அன்று {slot_lbl} வேளையில்{sunday_note}. சரியா?",
            }
            return AgentTurnResult(
                replies=[enforce_safe_reply(confirm_msgs.get(lang, confirm_msgs["en"]), lang)],
                next_state="awaiting_confirmation",
                language=lang,
                detected_action="reattempt",
                pending_action={"action": "reattempt", "payload": payload},
            )

        # 10. Optional PII-masked LLM fallback for ambiguous natural phrasing
        llm_res = self._call_llm_fallback(
            user_text=text, reason_code=reason_code, language=lang, brand_cfg=brand_cfg
        )
        if llm_res is not None:
            parsed, in_tok, out_tok = llm_res
            cost = (
                (in_tok / 1000.0) * self.settings.llm_input_cost_per_1k_inr
                + (out_tok / 1000.0) * self.settings.llm_output_cost_per_1k_inr
            )
            intent = parsed.get("intent")
            if intent == "reattempt" and parsed.get("day_offset") is not None and parsed.get("slot"):
                target_date, _ = resolve_reattempt_date(int(parsed["day_offset"]))
                slot_val = str(parsed["slot"])
                if slot_val in {"morning", "afternoon", "evening"}:
                    payload = {"date": target_date, "slot": slot_val, "day_offset": int(parsed["day_offset"]), "note": "Rescheduled via NDR agent"}
                    safe = enforce_safe_reply(
                        parsed.get("reply")
                        or f"Please confirm: re-attempt delivery for {awb} on {target_date} ({slot_val}). Is that correct?",
                        lang,
                    )
                    return AgentTurnResult(
                        replies=[safe],
                        next_state="awaiting_confirmation",
                        language=lang,
                        detected_action="reattempt",
                        pending_action={"action": "reattempt", "payload": payload},
                        cost_inr=cost,
                        llm_provider=self.settings.llm_model,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                    )
            reply = enforce_safe_reply(
                parsed.get("reply") or self._default_redirect(lang, awb), lang
            )
            return AgentTurnResult(
                replies=[reply],
                next_state=state,
                language=lang,
                detected_action="redirect",
                pending_action=pending,
                cost_inr=cost,
                llm_provider=self.settings.llm_model,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )

        # 12. Deterministic gentle steer-back
        return AgentTurnResult(
            replies=[enforce_safe_reply(self._default_redirect(lang, awb), lang)],
            next_state=state,
            language=lang,
            detected_action="redirect",
            pending_action=pending,
        )

    def _validate_and_confirm_address(
        self,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        lang: str,
        check_pincode_fn,
    ) -> AgentTurnResult:
        pin_info = check_pincode_fn(pincode)
        is_valid = bool(pin_info.get("valid", False))
        is_serviceable = bool(pin_info.get("serviceable", False))

        if not is_valid or not is_serviceable:
            pending_partial = {
                "action": "address_update",
                "payload": {
                    "line1": line1,
                    "landmark": landmark,
                    "city": city,
                    "pincode": None,
                },
            }
            if not is_valid:
                reject_msgs = {
                    "en": f"Pincode {pincode} doesn't look like a valid 6-digit pincode. Please share the correct 6-digit pincode.",
                    "hinglish": f"Pincode {pincode} sahi nahi lag raha (6 digits chahiye). Kripya sahi 6-digit pincode batayein.",
                    "hi": f"पिनकोड {pincode} सही नहीं लग रहा (6 अंकों का होना चाहिए)। कृपया सही 6 अंकों का पिनकोड बताएं।",
                    "ta": f"பின்கோடு {pincode} சரியானது அல்ல (6 இலக்கங்கள் தேவை). தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
                }
            else:
                reject_msgs = {
                    "en": f"Sorry, pincode {pincode} is currently not serviceable by our couriers. Please share an alternate serviceable 6-digit pincode.",
                    "hinglish": f"Maafi, pincode {pincode} abhi serviceable nahi hai. Kripya koi aur serviceable 6-digit pincode batayein.",
                    "hi": f"क्षमा करें, पिनकोड {pincode} अभी हमारे कूरियर नेटवर्क में उपलब्ध नहीं है। कृपया कोई दूसरा 6 अंकों का पिनकोड बताएं।",
                    "ta": f"மன்னிக்கவும், பின்கோடு {pincode} தற்போது சேவையில் இல்லை. தயவுசெய்து வேறு 6 இலக்க பின்கோடை அனுப்பவும்.",
                }
            return AgentTurnResult(
                replies=[enforce_safe_reply(reject_msgs.get(lang, reject_msgs["en"]), lang)],
                next_state="awaiting_pincode",
                language=lang,
                detected_action="pincode_rejected",
                pending_action=pending_partial,
                metadata={"rejected_pincode": pincode, "pin_info": pin_info},
            )

        payload = {
            "line1": line1,
            "landmark": landmark,
            "city": city,
            "pincode": pincode,
        }
        lm_part = f", landmark: {landmark}" if landmark else ""
        confirm_msgs = {
            "en": f"Pincode {pincode} is serviceable! Please confirm the updated address: {line1}{lm_part}, {pincode}. Is this correct?",
            "hinglish": f"Pincode {pincode} serviceable hai! Naya address confirm karein: {line1}{lm_part}, {pincode}. Sahi hai?",
            "hi": f"पिनकोड {pincode} उपलब्ध है! कृपया नया पता पुष्टि करें: {line1}{lm_part}, {pincode}। क्या यह सही है?",
            "ta": f"பின்கோடு {pincode} சேவையில் உள்ளது! புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}{lm_part}, {pincode}. சரியா?",
        }
        return AgentTurnResult(
            replies=[enforce_safe_reply(confirm_msgs.get(lang, confirm_msgs["en"]), lang)],
            next_state="awaiting_confirmation",
            language=lang,
            detected_action="address_update",
            pending_action={"action": "address_update", "payload": payload},
        )

    @staticmethod
    def _format_completed_message(
        action: str, payload: Dict[str, Any], lang: str, awb: str
    ) -> str:
        if action == "reattempt":
            d = payload.get("date")
            s = format_slot(payload.get("slot", ""), lang)
            msgs = {
                "en": f"Confirmed! Re-attempt for order {awb} is scheduled on {d} ({s}). Thank you!",
                "hinglish": f"Confirm ho gaya! Order {awb} ki re-attempt delivery {d} ko {s} mein schedule kar di gayi hai. Dhanyavaad!",
                "hi": f"पुष्टि हो गई! ऑर्डर {awb} की दोबारा डिलीवरी {d} को {s} में शेड्यूल कर दी गई है। धन्यवाद!",
                "ta": f"உறுதிப்படுத்தப்பட்டது! ஆர்டர் {awb} மறு-டெலிவரி {d} அன்று {s} வேளையில் பதிவு செய்யப்பட்டுள்ளது. நன்றி!",
            }
            return msgs.get(lang, msgs["en"])
        if action == "address_update":
            pin = payload.get("pincode")
            msgs = {
                "en": f"Confirmed! The updated address (pincode {pin}) for order {awb} has been saved for the next delivery run.",
                "hinglish": f"Confirm ho gaya! Order {awb} ka naya address (pincode {pin}) update kar diya gaya hai.",
                "hi": f"पुष्टि हो गई! ऑर्डर {awb} का नया पता (पिनकोड {pin}) अपडेट कर दिया गया है।",
                "ta": f"உறுதிப்படுத்தப்பட்டது! ஆர்டர் {awb} புதிய முகவரி (பின்கோடு {pin}) புதுப்பிக்கப்பட்டது.",
            }
            return msgs.get(lang, msgs["en"])
        if action == "prepaid":
            msgs = {
                "en": f"Confirmed! Order {awb} has been switched to prepaid. Our payment link will be sent shortly.",
                "hinglish": f"Confirm ho gaya! Order {awb} prepaid par switch ho gaya hai. Aapko jaldi payment link mil jayega.",
                "hi": f"पुष्टि हो गई! ऑर्डर {awb} प्रीपेड में बदल दिया गया है। आपको शीघ्र ही भुगतान लिंक मिल जाएगा।",
                "ta": f"உறுதிப்படுத்தப்பட்டது! ஆர்டர் {awb} பிரிபெய்டாக மாற்றப்பட்டது. கட்டண லிங்க் விரைவில் அனுப்பப்படும்.",
            }
            return msgs.get(lang, msgs["en"])
        if action == "rto":
            msgs = {
                "en": f"Confirmed. Order {awb} has been marked for return to origin (RTO). Thank you for letting us know.",
                "hinglish": f"Confirm ho gaya. Order {awb} return (RTO) ke liye mark kar diya gaya hai. Batane ke liye shukriya.",
                "hi": f"पुष्टि हो गई। ऑर्डर {awb} वापसी (RTO) के लिए मार्क कर दिया गया है। जानकारी के लिए धन्यवाद।",
                "ta": f"உறுதிப்படுத்தப்பட்டது. ஆர்டர் {awb} திருப்பி அனுப்ப (RTO) குறிக்கப்பட்டுள்ளது. நன்றி.",
            }
            return msgs.get(lang, msgs["en"])
        return f"Confirmed for order {awb}."

    @staticmethod
    def _default_redirect(lang: str, awb: str) -> str:
        msgs = {
            "en": f"I'm here to help with your delivery ({awb}). Please share a delivery day & slot, updated address with pincode, prepaid link request, or return confirmation.",
            "hinglish": f"Main aapki delivery ({awb}) ke liye madad kar raha hoon. Kripya slot (aaj/kal/parso), naya address, online payment ya return batayein.",
            "hi": f"मैं आपके ऑर्डर ({awb}) की डिलीवरी में सहायता कर रहा हूँ। कृपया समय (आज/कल/परसों), नया पता, ऑनलाइन भुगतान या वापसी बताएं।",
            "ta": f"உங்கள் ஆர்டர் ({awb}) டெலிவரிக்கு உதவுகிறேன். தயவுசெய்து நாள் & நேரம், புதிய முகவரி, ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புவதைத் தெரிவிக்கவும்.",
        }
        return msgs.get(lang, msgs["en"])
