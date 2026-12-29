"""Deterministic natural-language date/time parsing & confirmation helpers for Riley's booking flow.

Keeps booking date/time parsing, availability verification, customer contact verification,
and final DB persistence completely reliable even when running a small local 3B LLM.
"""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

from app.config import settings

_MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_WEEKDAYS = {
    "monday": 0, "mon": 0, "somvaar": 0, "somwar": 0,
    "tuesday": 1, "tue": 1, "tues": 1, "mangalvaar": 1, "mangalwar": 1,
    "wednesday": 2, "wed": 2, "budhvaar": 2, "budhwar": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "guruvaar": 3, "guruwar": 3, "veervaar": 3,
    "friday": 4, "fri": 4, "shukravaar": 4, "shukrawar": 4,
    "saturday": 5, "sat": 5, "shanivaar": 5, "shaniwar": 5,
    "sunday": 6, "sun": 6, "ravivaar": 6, "raviwar": 6, "itvaar": 6, "itwar": 6,
}

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12,
    "ek": 1, "do": 2, "teen": 3, "chaar": 4, "char": 4,
    "paanch": 5, "panch": 5, "chhe": 6, "cheh": 6, "saat": 7,
    "aath": 8, "nau": 9, "das": 10, "gyarah": 11, "barah": 12,
}

_YES_EXACT = {
    "yes", "yeah", "yep", "yup", "sure", "correct", "confirm", "confirmed",
    "proceed", "book it", "book", "save it", "save", "go ahead", "please do",
    "that's right", "thats right", "that is right", "sounds good", "do it",
    "okay", "ok", "yes please", "yes confirm", "yes proceed", "yes correct",
    "yes it is", "yes book it", "please proceed", "all good", "looks good",
    "right", "ya", "haan", "han", "ha", "haanji", "hanji", "ji haan", "ji",
    "theek hai", "thik hai", "sahi hai", "pakka", "bilkul", "kar do", "kardo",
    "book kar do", "book kardo", "save kar do",
}

_NO_EXACT = {
    "no", "nope", "nah", "wrong", "not correct", "incorrect", "cancel",
    "cancel that", "don't", "dont", "do not", "not now", "stop",
    "never mind", "nevermind", "no thanks", "no thank you",
    "nahi", "naa", "galat", "galat hai", "mat karo", "cancel kar do",
    "rehne do", "ruko", "nahi chahiye",
}


def local_today() -> dt.date:
    try:
        tz = ZoneInfo(settings.default_timezone)
    except Exception:
        tz = ZoneInfo("Asia/Kolkata")
    return dt.datetime.now(tz).date()


def is_yes(text: str) -> bool:
    cleaned = " ".join(re.sub(r"[^a-z0-9' ]", " ", (text or "").lower()).split())
    if not cleaned:
        return False
    if cleaned in _YES_EXACT:
        return True
    if any(cleaned.startswith(p + " ") for p in (
        "yes", "yeah", "yep", "yup", "sure", "confirm", "proceed", "go ahead",
        "please do", "okay", "ok", "book it", "haan", "haanji", "theek hai", "thik hai", "sahi", "pakka", "bilkul"
    )):
        # Don't treat "yes but change to 3pm" or "no" negation as pure confirmation.
        if re.search(r"\b(no|not|nahi|change|badlo|different|instead|wait|ruko|but|lekin|par)\b", cleaned):
            return False
        return True
    return False


def is_no(text: str) -> bool:
    cleaned = " ".join(re.sub(r"[^a-z0-9' ]", " ", (text or "").lower()).split())
    if not cleaned:
        return False
    if cleaned in _NO_EXACT:
        return True
    return any(cleaned.startswith(p + " ") for p in (
        "no", "nope", "nah", "wrong", "incorrect", "not correct", "cancel",
        "don't", "dont", "do not", "never mind", "nevermind", "nahi", "galat", "mat karo", "rehne do"
    ))


def is_booking_lookup_intent(text: str) -> bool:
    """Detect when a user is asking about existing bookings rather than starting a new search."""
    lowered = (text or "").lower().strip()
    patterns = (
        r"\b(is|was)\s+my\s+booking\s+(confirm|confirmed|saved|booked)\b",
        r"\b(check|show|view|see|list|find|what(?:'s| is))\s+(my|the|all)\s+(bookings?|appointments?|reservations?)\b",
        r"\b(my|existing|upcoming)\s+(bookings?|appointments?|reservations?)\b",
        r"\bbooking\s+status\b",
        r"\bdo\s+i\s+have\s+(?:a|any)\s+(booking|appointment|reservation)\b",
        r"\bcheck\s+booking\b",
    )
    return any(re.search(p, lowered) for p in patterns)


def _safe_date(year: int, month: int, day: int) -> dt.date | None:
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _resolve_month_day(month: int, day: int, year: int | None, ref: dt.date) -> dt.date | None:
    if year is not None:
        if year < 100:
            year += 2000
        return _safe_date(year, month, day)
    candidate = _safe_date(ref.year, month, day)
    if candidate is None:
        return None
    if candidate < ref:
        next_year = _safe_date(ref.year + 1, month, day)
        return next_year or candidate
    return candidate


def extract_dates(text: str, ref: dt.date | None = None) -> list[dt.date]:
    """Extract ordered dates mentioned in natural language (supports typos like 'tommorw')."""
    ref = ref or local_today()
    raw = (text or "").lower()
    # Normalize common speech/typing variants of tomorrow
    norm = re.sub(r"\b(tomm?orr?o?w|tmrw|tmr)\b", "tomorrow", raw)

    found: list[tuple[int, int, dt.date]] = []  # (start_pos, end_pos, date)

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e, _ in found)

    def _add(start: int, end: int, d: dt.date | None) -> None:
        if d is not None and not _overlaps(start, end):
            found.append((start, end, d))

    # 1) "day after tomorrow" / "parso" / "tarso" (must run before "tomorrow"/"kal")
    for m in re.finditer(r"\b(day\s+after\s+tomorrow|parson|parso)\b", norm):
        _add(m.start(), m.end(), ref + dt.timedelta(days=2))
    for m in re.finditer(r"\b(tarson|tarso)\b", norm):
        _add(m.start(), m.end(), ref + dt.timedelta(days=3))

    # 2) "tomorrow"/"kal", "today"/"tonight"/"aaj"
    for m in re.finditer(r"\b(tomorrow|kal)\b", norm):
        _add(m.start(), m.end(), ref + dt.timedelta(days=1))
    for m in re.finditer(r"\b(today|tonight|aaj)\b", norm):
        _add(m.start(), m.end(), ref)

    # 3) "in N days" / "after N days" / "N din baad"
    num_pat = r"(\d+|" + "|".join(sorted(_NUMBER_WORDS.keys(), key=len, reverse=True)) + r")"
    for m in re.finditer(rf"\b(?:in|after)\s+{num_pat}\s+(?:days?|din)\b|\b{num_pat}\s+din\s+baad\b", norm):
        tok = m.group(1) or m.group(2)
        val = int(tok) if tok.isdigit() else _NUMBER_WORDS.get(tok, 0)
        if 1 <= val <= 365:
            _add(m.start(), m.end(), ref + dt.timedelta(days=val))

    # 4) ISO YYYY-MM-DD
    for m in re.finditer(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", norm):
        _add(m.start(), m.end(), _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3))))

    # 5) DD/MM/YYYY or DD-MM-YYYY or DD/MM/YY
    for m in re.finditer(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b", norm):
        d_i, mo_i, yr_i = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if yr_i < 100:
            yr_i += 2000
        _add(m.start(), m.end(), _safe_date(yr_i, mo_i, d_i))

    # 6) "20 November [2026]" / "20th Nov"
    month_pat = "|".join(sorted(_MONTHS.keys(), key=len, reverse=True))
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_pat})\b(?:\s*,?\s*(20\d{{2}}))?", norm):
        day_i = int(m.group(1))
        mo_i = _MONTHS[m.group(2)]
        yr_i = int(m.group(3)) if m.group(3) else None
        _add(m.start(), m.end(), _resolve_month_day(mo_i, day_i, yr_i, ref))

    # 7) "November 20 [2026]" / "Nov 20th"
    for m in re.finditer(rf"\b({month_pat})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:\s*,?\s*(20\d{{2}}))?", norm):
        mo_i = _MONTHS[m.group(1)]
        day_i = int(m.group(2))
        yr_i = int(m.group(3)) if m.group(3) else None
        _add(m.start(), m.end(), _resolve_month_day(mo_i, day_i, yr_i, ref))

    # 8) Weekdays: "next Monday", "this Friday", "on Tuesday"
    wd_pat = "|".join(sorted(_WEEKDAYS.keys(), key=len, reverse=True))
    for m in re.finditer(rf"\b(?:(next|this|coming|on)\s+)?({wd_pat})\b", norm):
        modifier = m.group(1) or ""
        target_wd = _WEEKDAYS[m.group(2)]
        days_ahead = (target_wd - ref.weekday()) % 7
        if days_ahead == 0 or (modifier == "next" and days_ahead <= 0):
            days_ahead += 7
        _add(m.start(), m.end(), ref + dt.timedelta(days=days_ahead))

    found.sort(key=lambda item: item[0])
    dates = [d for _, _, d in found]

    # 9) Duration helper for hotel stays: "for 2 nights" / "2 raat ke liye" when only 1 date found
    if len(dates) == 1:
        dur_pat = r"(\d+|" + "|".join(sorted(_NUMBER_WORDS.keys(), key=len, reverse=True)) + r")"
        dur = re.search(rf"\b(?:for\s+)?{dur_pat}\s+(?:nights?|days?|raat|raatein|din)\b", norm)
        if dur:
            n = int(dur.group(1)) if dur.group(1).isdigit() else _NUMBER_WORDS.get(dur.group(1), 0)
            if 1 <= n <= 60:
                dates.append(dates[0] + dt.timedelta(days=n))

    return dates


def _resolve_hindi_hour(tok: str) -> int | None:
    t = (tok or "").strip().lower()
    if t.isdigit():
        return int(t)
    return _NUMBER_WORDS.get(t)


def extract_time(text: str) -> str | None:
    """Extract a 24-hour HH:MM time from natural English or Hinglish speech/text, or None."""
    raw = (text or "").lower()
    if re.search(r"\b12\s*noon\b|\bnoon\b|\bdopahar\s+barah\b", raw):
        return "12:00"

    # 0) Hinglish idiomatic fractions: "saade 11" (11:30), "sava 10" (10:15), "paune 12" (11:45)
    hr_pat = r"(1[0-2]|0?[1-9]|" + "|".join(sorted(_NUMBER_WORDS.keys(), key=len, reverse=True)) + r")"
    m_h = re.search(rf"\b(?:(subah|savere|dopahar|shaam|sham|raat)\s+)?(saade|sade|sava|paune)\s+{hr_pat}(?:\s*baje)?(?:\s+(subah|savere|dopahar|shaam|sham|raat))?\b", raw)
    if m_h:
        period = m_h.group(1) or m_h.group(4) or ""
        frac = m_h.group(2)
        hour = _resolve_hindi_hour(m_h.group(3))
        if hour is not None and 1 <= hour <= 12:
            minute = 30 if frac in ("saade", "sade") else (15 if frac == "sava" else 45)
            if frac == "paune":
                hour = 12 if hour == 1 else hour - 1
            if period in ("dopahar", "shaam", "sham", "raat") and 1 <= hour <= 11:
                hour += 12
            elif not period and 1 <= hour <= 7:
                hour += 12
            return f"{hour:02d}:{minute:02d}"

    # 0b) Hinglish "subah 11 baje", "shaam 4 baje", "11 baje subah", "4 baje"
    m_b = re.search(rf"\b(?:(subah|savere|dopahar|shaam|sham|raat)\s+)?{hr_pat}(?:[:.]([0-5]\d))?\s*baje(?:\s+(subah|savere|dopahar|shaam|sham|raat))?\b", raw)
    if m_b:
        period = m_b.group(1) or m_b.group(4) or ""
        hour = _resolve_hindi_hour(m_b.group(2))
        minute = int(m_b.group(3) or 0)
        if hour is not None and 1 <= hour <= 12:
            if period in ("dopahar", "shaam", "sham", "raat") and 1 <= hour <= 11:
                hour += 12
            elif not period and 1 <= hour <= 7:
                hour += 12
            return f"{hour:02d}:{minute:02d}"

    # 0c) Hinglish period + number without "baje": "subah 11", "shaam 5", "dopahar 2"
    m_p = re.search(rf"\b(subah|savere|dopahar|shaam|sham)\s+{hr_pat}\b", raw)
    if m_p:
        period = m_p.group(1)
        hour = _resolve_hindi_hour(m_p.group(2))
        if hour is not None and 1 <= hour <= 12:
            if period in ("dopahar", "shaam", "sham") and 1 <= hour <= 11:
                hour += 12
            return f"{hour:02d}:00"

    # 1) Explicit am/pm: "9am", "9:30 am", "10 30 am", "11.30 pm", "3 pm"
    m = re.search(r"\b(1[0-2]|0?[1-9])(?:[:.\s]([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?)\b", raw)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        meridiem = m.group(3).replace(".", "")
        if meridiem == "pm" and hour != 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        return f"{hour:02d}:{minute:02d}"

    # 2) Explicit 24-hour HH:MM: "14:00", "09:30", "11:00"
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", raw)
    if m:
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"

    # 3) Spoken time-of-day: "11 in the morning", "3 in the afternoon", "6 in the evening"
    m = re.search(r"\b(1[0-2]|0?[1-9])\s+(?:o'?clock\s+)?(?:in\s+the\s+)?(morning|afternoon|evening)\b", raw)
    if m:
        hour = int(m.group(1))
        period = m.group(2)
        if period in ("afternoon", "evening") and 1 <= hour <= 11:
            hour += 12
        return f"{hour:02d}:00"

    # 4) "at 10", "at 11", "at 3", "11 o'clock" (clinic daytime heuristic: 1..7 -> PM, 8..12 -> AM/noon)
    m = re.search(
        r"\b(?:at|around|for)\s+(1[0-9]|0?[1-9])(?!\s*(?:guests?|people|persons?|adults?|nights?|days?|rooms?|star|stars|log|logon|logo|raat|din|pax|members?|rated|rating)\b)\b|\b(1[0-2]|0?[1-9])\s*o'?clock\b",
        raw,
    )
    if m:
        hour = int(m.group(1) or m.group(2))
        if 1 <= hour <= 7:
            hour += 12
        if 0 <= hour <= 23:
            return f"{hour:02d}:00"

    # 5) Bare standalone hour reply (e.g. "11" or "3" when replying directly to "What time works best?")
    bare = raw.strip(" .!?")
    if re.fullmatch(r"(1[0-9]|0?[1-9])", bare):
        hour = int(bare)
        if 1 <= hour <= 7:
            hour += 12
        return f"{hour:02d}:00"

    return None


def fmt_date_human(iso_date: str) -> str:
    try:
        d = dt.date.fromisoformat(iso_date)
        return d.strftime("%a, %d %b %Y")
    except ValueError:
        return iso_date


def fmt_time_human(hhmm: str) -> str:
    try:
        t = dt.time.fromisoformat(hhmm)
        return t.strftime("%I:%M %p").lstrip("0")
    except ValueError:
        return hhmm


def fmt_slots_short(slots: list[str], limit: int = 6) -> str:
    shown = [fmt_time_human(s) for s in slots[:limit]]
    if not shown:
        return "none"
    if len(shown) == 1:
        return shown[0]
    return ", ".join(shown[:-1]) + " or " + shown[-1]
