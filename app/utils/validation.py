"""Deterministic validation helpers for Indian booking intake."""
from __future__ import annotations
import re

DIGIT_WORDS = {
    "zero": "0", "oh": "0", "o": "0", "shunya": "0", "sunya": "0",
    "one": "1", "ek": "1", "aik": "1",
    "two": "2", "do": "2",
    "three": "3", "teen": "3", "tin": "3",
    "four": "4", "chaar": "4", "char": "4",
    "five": "5", "paanch": "5", "panch": "5",
    "six": "6", "chhe": "6", "cheh": "6", "chhah": "6",
    "seven": "7", "saat": "7", "sat": "7",
    "eight": "8", "aath": "8", "ath": "8",
    "nine": "9", "nau": "9",
}


def extract_digit_sequence(value: str) -> str:
    """Extract numeric digits or spoken English digit words from an STT transcript."""
    raw = (value or "").strip()
    numeric = re.sub(r"\D", "", raw)
    if numeric:
        return numeric
    tokens = re.findall(r"[a-z]+", raw.lower())
    result: list[str] = []
    repeat = 1
    for token in tokens:
        if token in {"double", "twice"}:
            repeat = 2
        elif token == "triple":
            repeat = 3
        elif token in DIGIT_WORDS:
            result.append(DIGIT_WORDS[token] * repeat)
            repeat = 1
    return "".join(result)


def normalize_indian_mobile(value: str) -> tuple[str | None, str | None, int]:
    """Return (10-digit number, error, digit_count). Accepts 10 digits or +91 + 10 digits."""
    raw = (value or "").strip()
    digits = extract_digit_sequence(raw)
    if raw.startswith("+91") and len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    count = len(digits)
    if count < 10:
        remaining = 10 - count
        unit = "digit" if remaining == 1 else "digits"
        return None, f"I have {count} digits. Please provide the remaining {remaining} {unit}.", count
    if count > 10:
        return None, "I heard more than 10 digits. Please provide your 10-digit Indian mobile number without extra digits.", count
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        return None, "That does not look like a valid Indian mobile number. Please provide 10 digits starting with 6, 7, 8 or 9.", count
    return digits, None, count

def spoken_digits(number: str) -> str:
    return ", ".join(number)

def is_indian_pin(value: str) -> bool:
    return bool(re.fullmatch(r"[1-9]\d{5}", extract_digit_sequence(value or "")))
