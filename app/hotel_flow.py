"""Deterministic helpers for the hotel flow (spoken result text + choosing a hotel).

Kept out of the LLM loop on purpose: a small local model re-ran the hotel search on
every turn, so the caller kept hearing "I found N hotels" and could never pick one.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_ORDINALS = {
    "first": 1, "1st": 1, "one": 1, "second": 2, "2nd": 2, "two": 2, "third": 3, "3rd": 3,
    "three": 3, "fourth": 4, "4th": 4, "four": 4, "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6, "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8, "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10, "eleventh": 11, "11th": 11, "eleven": 11,
    "twelfth": 12, "12th": 12, "twelve": 12,
}
_FILLER = {"i", "choose", "chose", "pick", "select", "want", "take", "book", "the", "this", "one",
           "please", "hotel", "dentist", "doctor", "clinic", "hospital", "lawyer", "provider", "place",
           "go", "with", "for", "me", "let", "lets", "let's", "will", "ill", "i'll",
           "number", "no", "option", "that", "a", "to", "stay", "at", "in"}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", str(text).lower()).strip()


def _tokens(text: str) -> list[str]:
    return [t for t in _norm(text).split() if t]


def format_hotel_reply(result: dict, shown: int = 7) -> str:
    """Spoken text for a search_csv_hotels result. Never invents anything."""
    if result.get("error"):
        return "I couldn't search the hotel list: " + str(result["error"])
    options = result.get("options") or []
    if not options:
        return ("I couldn't find hotels in that exact PIN code matching your minimum rating. "
                "You can tell me a lower rating or another PIN code.")
    lines = []
    for index, item in enumerate(options[:shown], 1):
        rating = item.get("rating")
        rating_text = f"rated {rating:.1f} out of 5" if isinstance(rating, (int, float)) else "rating not supplied"
        price = item.get("price")
        price_text = f"sample estimate ₹{int(price):,} per night" if isinstance(price, (int, float)) else "sample price unavailable"
        room = item.get("suggested_room") or "room fit not specified"
        lines.append(f"{index}. {item.get('name')}, {rating_text}, {price_text}, {room}.")
    total = result.get("count", len(options))
    return (f"I found {total} hotel record{'s' if total != 1 else ''} in PIN {result.get('postal_code')} matching your rating. "
            + " ".join(lines)
            + " These are exact-PIN matches; the list has no coordinates, so I cannot verify a 10 kilometre radius. "
            + "Prices are sample estimates and room availability is not verified. "
            + "Which hotel would you like? You can say its number or name.")


def match_hotel_choice(text: str, options: list[dict]) -> dict | None:
    """Return the option the caller chose (by number, 'first one', or name), else None."""
    if not options:
        return None
    norm = _norm(text)
    if not norm:
        return None
    # 1) exact name contained in the message ("I choose Hotel Twamev Dwarka")
    for opt in options:
        name = _norm(opt.get("name", ""))
        if name and name in norm:
            return opt
    # 2) number / ordinal ("2", "number 3", "the second one")
    toks = _tokens(text)
    meaningful = [t for t in toks if t not in _FILLER]
    for t in toks:
        n = int(t) if t.isdigit() and len(t) <= 2 else _ORDINALS.get(t)
        if n and 1 <= n <= len(options) and (not meaningful or all(m.isdigit() or m in _ORDINALS for m in meaningful)):
            return options[n - 1]
    # 3) fuzzy / token-overlap name match (speech-to-text mistakes)
    if not meaningful:
        return None
    best, best_score = None, 0.0
    for opt in options:
        name_toks = [t for t in _tokens(opt.get("name", "")) if t not in _FILLER]
        if not name_toks:
            continue
        overlap = len(set(meaningful) & set(name_toks)) / len(set(name_toks))
        ratio = SequenceMatcher(None, " ".join(meaningful), " ".join(name_toks)).ratio()
        score = max(overlap, ratio)
        if score > best_score:
            best, best_score = opt, score
    return best if best_score >= 0.6 else None


def format_dentist_reply(result: dict, shown: int = 7) -> str:
    """Spoken text for a search_csv_dentists result. Names and ratings come from the list only."""
    if result.get("error"):
        return "I couldn't search the dentist list: " + str(result["error"])
    options = result.get("options") or []
    if not options:
        return ("I couldn't find dentists in that exact PIN code matching your minimum rating. "
                "You can tell me a lower rating or another PIN code.")
    lines = []
    for index, item in enumerate(options[:shown], 1):
        rating = item.get("rating")
        rating_text = f"rated {rating:.1f} out of 5" if isinstance(rating, (int, float)) else "rating not supplied"
        lines.append(f"{index}. {item.get('name')}, {rating_text}.")
    total = result.get("count", len(options))
    return (f"I found {total} dentist{'s' if total != 1 else ''} in PIN {result.get('postal_code')} matching your rating. "
            + " ".join(lines)
            + " My list has no addresses or phone numbers, and appointment times are only saved in Riley's simulated calendar. "
            + "Which dentist would you like? You can say its number or name.")


def format_osm_providers_reply(result: dict, shown: int = 6) -> str:
    """Spoken text for a search_real_local_providers (OpenStreetMap) result.

    Never invents names, ratings, phone numbers, or specialty claims, and never
    reads raw URLs or markdown aloud.
    """
    if not isinstance(result, dict):
        return "I couldn't complete the search right now. Please try again."
    if result.get("error"):
        return str(result["error"])
    if result.get("needs_location_confirmation"):
        cands = result.get("candidates") or []
        cand_text = "; ".join(f"{i}. {c}" for i, c in enumerate(cands[:4], 1))
        return (f"I found multiple places matching that locality and PIN: {cand_text}. "
                "Please tell me the more specific locality name.")
    items = result.get("results") or []
    ptype = str(result.get("provider_type") or result.get("category") or "provider").replace("_", " ")
    area = result.get("search_area") or "your area"
    if not items:
        return (f"I couldn't find any OpenStreetMap listings for {ptype} near {area}. "
                "OpenStreetMap coverage varies by area. Would you like to try a nearby locality, a different PIN code, or general doctors and clinics?")
    lines = []
    for index, item in enumerate(items[:shown], 1):
        bits = [str(item.get("name") or "Unnamed listing")]
        if item.get("distance_km") is not None:
            bits.append(f"{item['distance_km']} km away")
        if item.get("address"):
            bits.append(str(item["address"]))
        lines.append(f"{index}. " + ", ".join(bits) + ".")
    widened = ""
    if result.get("search_widened"):
        widened = f" Nothing matched within 10 km, so I widened the search to {int(result.get('radius_km') or 25)} km."
    total = len(items[:shown])
    return (
        f"I found {total} real OpenStreetMap {ptype} listing{'s' if total != 1 else ''} near {area}.{widened} "
        + " ".join(lines)
        + " These are community-mapped listings without ratings, and hours or appointment availability are not verified. "
        + "Which one would you like? You can say its number or name."
    )
