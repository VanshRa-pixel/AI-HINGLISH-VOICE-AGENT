"""Context- & Friction-Adaptive Paraverbal Controller (CF-APC).

Directly operationalizes:
  1) Henkens et al. (2026) — Voice Richness (verbal + paraverbal control: speech rate,
     pitch, pauses, diction) coupled with AI Intelligence.
  2) Weith & Matt (2023) — Audio-channel cognitive load mitigation via concise spoken
     top-k summaries paired with complete visual result cards.

Tracks a real-time Conversation Friction Index (CFI in [0.0, 1.0]) per session and
computes an adaptive prosody + verbosity profile for every spoken turn.
"""
from __future__ import annotations

import re
from typing import Any

FRICTION_WEIGHTS: dict[str, float] = {
    "barge_in": 0.22,
    "empty_stt": 0.20,
    "invalid_input": 0.18,
    "phone_rejected": 0.25,
    "slot_conflict": 0.16,
    "search_empty": 0.12,
    "hallucination_blocked": 0.20,
}


class FrictionTracker:
    """Session-level Conversation Friction Index (CFI) with exponential recovery."""

    def __init__(self) -> None:
        self.cfi: float = 0.0
        self.events: list[dict[str, Any]] = []
        self.barge_in_count: int = 0

    def record(self, event: str) -> float:
        if event == "smooth_progress":
            self.cfi = round(self.cfi * 0.65, 3)
            if self.cfi < 0.02:
                self.cfi = 0.0
            return self.cfi
        delta = FRICTION_WEIGHTS.get(event, 0.12)
        if event == "barge_in":
            self.barge_in_count += 1
        self.cfi = round(min(1.0, self.cfi + delta), 3)
        self.events.append({"event": event, "cfi": self.cfi})
        return self.cfi


def compute_voice_profile(
    *,
    intake_stage: str,
    booking_stage: str | None,
    task_type: str | None,
    cfi: float,
    has_provider_cards: bool = False,
) -> dict[str, Any]:
    """Select adaptive speech rate, pitch, inter-phrase pause, and spoken list cap."""
    cfi = round(max(0.0, min(1.0, float(cfi))), 3)

    # 1) Critical digit-by-digit verification takes highest priority (precision > speed)
    if booking_stage == "confirm_phone" or intake_stage == "confirm_phone":
        return {
            "mode": "verification_slow",
            "speech_rate": 0.84,
            "pitch": 1.00,
            "pause_ms": 250,
            "spoken_max_items": 3,
            "cfi": cfi,
            "rationale": "Slow, paused articulation for accurate 10-digit mobile verification.",
        }

    # 2) High conversational friction triggers calm repair prosody & shorter output
    if cfi >= 0.35:
        return {
            "mode": "friction_repair",
            "speech_rate": 0.88,
            "pitch": 0.96,
            "pause_ms": 180,
            "spoken_max_items": 2,
            "cfi": cfi,
            "rationale": "Elevated friction detected; slowed calm pace and condensed audio load.",
        }

    # 3) Explicit final booking confirmation
    if booking_stage == "confirm_booking":
        return {
            "mode": "confirmation_clear",
            "speech_rate": 0.91,
            "pitch": 1.00,
            "pause_ms": 160,
            "spoken_max_items": 3,
            "cfi": cfi,
            "rationale": "Deliberate confirmation pace so caller can verify date, time, and provider.",
        }

    # 4) Provider search listing: concise spoken summary to prevent audio cognitive overload
    if has_provider_cards:
        return {
            "mode": "concise_listing",
            "speech_rate": 0.98,
            "pitch": 1.02,
            "pause_ms": 140,
            "spoken_max_items": 3,
            "cfi": cfi,
            "rationale": "Audio cognitive-load cap (top 3 spoken aloud, full list on screen).",
        }

    # 5) Healthcare domain: warmer, slightly steadier empathetic tone
    if task_type in {"doctor", "dentist"}:
        return {
            "mode": "empathy_healthcare",
            "speech_rate": 0.95,
            "pitch": 0.99,
            "pause_ms": 110,
            "spoken_max_items": 3,
            "cfi": cfi,
            "rationale": "Steadier empathetic delivery for healthcare inquiries.",
        }

    # 6) Standard responsive concierge turn
    return {
        "mode": "conversational",
        "speech_rate": 1.02,
        "pitch": 1.04,
        "pause_ms": 80,
        "spoken_max_items": 3,
        "cfi": cfi,
        "rationale": "Natural responsive concierge cadence.",
    }


def build_spoken_text(
    reply: str,
    *,
    cards: list[dict[str, Any]],
    voice_profile: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Produce audio-optimized spoken script + cognitive-load reduction stats."""
    raw_words = len(re.findall(r"\S+", reply or ""))
    provider_card = next((c for c in (cards or []) if c.get("type") == "providers" and c.get("items")), None)
    max_items = int(voice_profile.get("spoken_max_items", 3))

    if not provider_card or len(provider_card.get("items") or []) <= max_items:
        spoken = reply
    else:
        items = provider_card["items"]
        total = int(provider_card.get("total") or len(items))
        spoken_lines = []
        for idx, item in enumerate(items[:max_items], 1):
            bits = [str(item.get("name") or "Option")]
            if item.get("rating") is not None:
                bits.append(f"rated {float(item['rating']):.1f}")
            if item.get("distance_km") is not None:
                bits.append(f"{item['distance_km']} kilometres away")
            if item.get("price") is not None:
                bits.append(f"estimate rupees {int(item['price']):,}")
            spoken_lines.append(f"{idx}, " + ", ".join(bits) + ".")
        spoken = (
            f"I found {total} options and displayed them on your screen. "
            f"The top {len(spoken_lines)} are: " + " ".join(spoken_lines)
            + " Which one would you like? You can say its number or name."
        )

    spoken_words = len(re.findall(r"\S+", spoken or ""))
    reduction_pct = round(max(0.0, (1.0 - spoken_words / raw_words) * 100.0), 1) if raw_words > 0 else 0.0
    # Estimated spoken duration at ~150 wpm scaled by speech_rate
    wpm = 150.0 * float(voice_profile.get("speech_rate", 1.0))
    est_audio_sec = round((spoken_words / max(60.0, wpm)) * 60.0, 2)
    return spoken, {
        "raw_words": raw_words,
        "spoken_words": spoken_words,
        "cognitive_load_reduction_pct": reduction_pct,
        "est_audio_seconds": est_audio_sec,
    }
