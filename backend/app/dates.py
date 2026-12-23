"""IST date & delivery slot utilities enforcing Dellivery re-attempt rules.

Rules from client brief & TMS API:
- Re-attempt window: today to 3 days ahead (IST, UTC+05:30).
- No Sundays.
- Valid slots: morning, afternoon, evening.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))

SLOT_LABELS: Dict[str, Dict[str, str]] = {
    "en": {
        "morning": "morning (9 AM–1 PM)",
        "afternoon": "afternoon (1 PM–5 PM)",
        "evening": "evening (5 PM–9 PM)",
    },
    "hinglish": {
        "morning": "subah (9 AM–1 PM)",
        "afternoon": "dopahar (1 PM–5 PM)",
        "evening": "shaam (5 PM–9 PM)",
    },
    "hi": {
        "morning": "सुबह (9–1 बजे)",
        "afternoon": "दोपहर (1–5 बजे)",
        "evening": "शाम (5–9 बजे)",
    },
    "ta": {
        "morning": "காலை (9–1 மணி)",
        "afternoon": "மதியம் (1–5 மணி)",
        "evening": "மாலை (5–9 மணி)",
    },
}


def today_ist(now: Optional[datetime] = None) -> date:
    if now is None:
        return datetime.now(IST).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc).astimezone(IST).date()
    return now.astimezone(IST).date()


def resolve_reattempt_date(
    day_offset: int, *, reference_date: Optional[date] = None
) -> Tuple[str, bool]:
    """Return (YYYY-MM-DD, shifted_for_sunday) inside [today, today+3] excluding Sundays."""
    base = reference_date or today_ist()
    clamped_offset = max(0, min(3, int(day_offset)))
    target = base + timedelta(days=clamped_offset)
    shifted = False
    if target.weekday() == 6:  # Sunday
        shifted = True
        if clamped_offset < 3:
            target = target + timedelta(days=1)
        else:
            # Stay within today..today+3 window
            target = target - timedelta(days=1)
    return target.isoformat(), shifted


def format_slot(slot: str, language: str = "en") -> str:
    table = SLOT_LABELS.get(language, SLOT_LABELS["en"])
    return table.get(slot, slot)
