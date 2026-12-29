from __future__ import annotations
import asyncio
import datetime as dt
import json
import logging
import re
import sqlite3
import time
import uuid
from zoneinfo import ZoneInfo
import wave
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, UploadFile, File
from fastapi.responses import Response
from pydantic import BaseModel, Field
from app.config import settings
from app.core.state_machine import CallState, StateMachine
from app.utils.validation import extract_digit_sequence, normalize_indian_mobile, spoken_digits
from app.cards import build_cards
from app.csv_providers import has_pin
from app.db.async_logger import audit_queue
from app.hotel_flow import format_dentist_reply, format_hotel_reply, format_osm_providers_reply, match_hotel_choice
from app.booking_flow import (
    extract_dates, extract_time, fmt_date_human, fmt_slots_short, fmt_time_human,
    is_booking_lookup_intent, is_no, is_yes, local_today,
)
from app.hinglish_nlu import (
    ALL_NUMBER_WORDS, detect_language_mode, extract_multislot_intent,
    extract_rating_preference, is_medicine_out_of_scope,
)
from app.prosody_controller import FrictionTracker, build_spoken_text, compute_voice_profile
from app.telemetry import telemetry_store
from app.ics import build_ics

router = APIRouter(prefix="/api", tags=["web-dashboard"])
logger = logging.getLogger("web")
_sessions: dict[str, "WebChatSession"] = {}

def _db_path() -> Path:
    path = Path(settings.sqlite_path)
    return path if path.is_absolute() else Path.cwd() / path

def _connect():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    return db

def _tables() -> set[str]:
    with _connect() as db:
        return {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

def _rows(sql: str, params: tuple = ()) -> list[dict]:
    with _connect() as db:
        return [dict(row) for row in db.execute(sql, params).fetchall()]


def _supabase():
    from app.db.supabase_client import repo
    return getattr(repo, "client", None)


def _sb_count(client, table: str, filters: dict | None = None) -> int:
    query = client.table(table).select("id", count="exact")
    for key, value in (filters or {}).items():
        query = query.eq(key, value)
    result = query.execute()
    return int(result.count or 0)

class StartSessionRequest(BaseModel):
    session_key: str = Field(default_factory=lambda: f"web-session-{uuid.uuid4().hex[:12]}")

class ChatRequest(BaseModel):
    session_id: str
    message: str = Field(min_length=1, max_length=4000)

class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=3000)

class BookingUpdateRequest(BaseModel):
    date: str = Field(min_length=10, max_length=10)
    time: str = Field(default="", max_length=5)
    end_date: str = Field(default="", max_length=10)

class BookingStatusRequest(BaseModel):
    status: str = Field(min_length=1, max_length=32)

class ClientTelemetryRequest(BaseModel):
    session_id: str | None = None
    event_type: str = Field(min_length=1, max_length=40)
    ttfa_ms: float | None = None
    barge_in_cut_ms: float | None = None
    speech_rate: float | None = None
    prosody_mode: str | None = None

class WebChatSession:
    """A guided receptionist intake followed by the existing LLM/tool workflow."""
    TASK_PATTERNS = {
        "room": r"\b(hotel|room|stay|resort|accommodation|booking a room)\b",
        "flight": r"\b(flight|fly|airline|ticket|air ticket)\b",
        "dentist": r"\b(dentist|dental|tooth|teeth|root canal)\b",
        "lawyer": r"\b(lawyer|legal|advocate|attorney|law firm|legal consultation|court case)\b",
        "doctor": r"\b(doctor|physician|gp|medical|clinic|hospital|appointment|specialist|physiotherapist|cardiolog\w*|dermatolog\w*|orthop[ae]+d\w*|p[ae]+diatric\w*|neurolog\w*|ophthalmolog\w*|psychiatr\w*|gyn[ae]+colog\w*|urolog\w*|ent|eye doctor|skin doctor|heart doctor|checkup|check-up)\b",
        "service": r"\b(mechanic|salon|barber|gym|tutor|plumber|electrician|repair|restaurant|cafe|accountant|photographer|tailor|laundry|car rental|coworking|real estate)\b",
    }
    MEDICINE_PATTERN = r"\b(medicine|medicines|medication|medications|pharmacy|pharmacies|pharmacist|chemist|drugstore|drugstores|tablet|tablets|prescription)\b"

    def __init__(self, customer_key: str):
        from app.db.supabase_client import repo
        self.repo = repo
        customer = repo.get_or_create_customer(customer_key)
        self.customer_id = customer["id"]
        call = repo.start_call(self.customer_id, f"web-{uuid.uuid4()}", direction="local_voice")
        self.call_id = call["id"]
        self.customer_name = customer.get("full_name")
        self.customer_phone = customer.get("phone_number")
        self.pending_phone = None
        self.postal_code = None
        self.locality = None
        self.guest_count = None
        self.rating_preference = 0.0
        self._rating_prefilled = False
        self.ended = False
        self.end_persisted = False
        self.cards: list[dict] = []
        self.hotel_options: list[dict] = []
        self.selected_hotel: dict | None = None
        self.dentist_options: list[dict] = []
        self.selected_dentist: dict | None = None
        self.provider_options: list[dict] = []
        self.selected_provider: dict | None = None
        self.provider_category: str = ""
        self.provider_query: str = ""
        self._pending_concern: str | None = None
        self._location_candidates: list[str] = []
        self.prefilled_dates: list[str] = []
        self.prefilled_time: str = ""
        self.prefilled_concern: str | None = None
        self.friction = FrictionTracker()
        self.language_mode: str = "english"
        self.booking_stage: str | None = None      # schedule | name | surname | phone | confirm_phone | confirm_booking
        self.booking_draft: dict[str, Any] = {}
        self.last_booking: dict | None = None      # most recent saved (simulated) booking tool result
        self._finalize_pending = False
        self._bg_tasks: set = set()
        self._turn_meta: dict[str, Any] = {}
        self.state_machine = StateMachine(initial_state=CallState.IDLE)
        self.state_machine.transition(CallState.GREETING)
        self.state_machine.transition(CallState.LISTENING)
        self.task_type = None
        self.task_context = ""
        existing_name_parts = (self.customer_name or "").split()
        self.first_name = customer.get("first_name") or (existing_name_parts[0] if existing_name_parts else "")
        self.surname = customer.get("last_name") or (" ".join(existing_name_parts[1:]) if len(existing_name_parts) > 1 else "")
        self.intake_stage = "intent"
        self.intake_messages: list[dict] = []
        self.conversation = []
        self.greeting = "Hello, I'm Riley, your AI assistant. How can I help you today?"
        self.last_spoken_text = self.greeting
        self.last_voice_profile = compute_voice_profile(
            intake_stage="intent", booking_stage=None, task_type=None, cfi=0.0, has_provider_cards=False
        )
        self.last_turn_telemetry: dict[str, Any] = {}
        self.intake_messages.append({"role": "assistant", "content": self.greeting})
        self._log_turn("assistant", self.greeting)

    def _log_turn(self, role: str, content: str, **kwargs) -> None:
        """Non-blocking audit logging for remote Supabase; synchronous for local SQLite/test mocks."""
        cid, cust_id = self.call_id, self.customer_id
        if hasattr(self.repo, "client"):
            audit_queue.submit(
                lambda: self.repo.log_chat_turn(cid, cust_id, role, content, **kwargs),
                label=f"chat_turn:{role}",
            )
        else:
            self.repo.log_chat_turn(cid, cust_id, role, content, **kwargs)

    def _flush_audit_if_remote(self) -> None:
        if hasattr(self.repo, "client"):
            audit_queue.flush(timeout=3.0)

    def _detect_task(self, message: str) -> str | None:
        text = message.lower()
        for task, pattern in self.TASK_PATTERNS.items():
            if re.search(pattern, text):
                return task
        return None

    def _local_today_str(self) -> str:
        try: today = dt.datetime.now(ZoneInfo(settings.default_timezone)).date()
        except Exception: today = dt.datetime.now(ZoneInfo("Asia/Kolkata")).date()
        return today.strftime("%Y-%m-%d (%A)")

    async def _run_hotel_search(self) -> str:
        """Run the CSV hotel search in code (no LLM tool-calling) and stay in hotel_select."""
        import asyncio
        from app.llm.tools import search_csv_hotels
        args = {"postal_code": self.postal_code, "guest_count": self.guest_count,
                "rating_preference": self.rating_preference}
        try:
            result = await asyncio.to_thread(search_csv_hotels, **args)
        except Exception:
            result = {"error": "The hotel list could not be searched. Please try again."}
        try:
            self._log_turn("tool", f"search_csv_hotels({args})",
                           tool_name="search_csv_hotels", tool_args=args, tool_result=result)
        except Exception:
            pass
        if isinstance(result, dict):
            self._turn_meta["retrieval_latency_ms"] = result.get("retrieval_latency_ms")
            self._turn_meta["retrieval_strategy"] = result.get("retrieval_strategy")
        self.hotel_options = list(result.get("options") or []) if isinstance(result, dict) else []
        if not self.hotel_options:
            self.friction.record("search_empty")
        try:
            self.cards.extend(build_cards("search_csv_hotels", args, result))
        except Exception:
            pass
        self.intake_stage = "hotel_select"   # always wait for the caller's choice / new criteria
        return format_hotel_reply(result)

    def _spawn(self, coro) -> None:
        """Run a background coroutine (call summary) without delaying the spoken reply."""
        import asyncio
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _refresh_call_summary(self) -> None:
        from app.call_summary import summarize_call
        try:
            await asyncio.to_thread(self._flush_audit_if_remote)
            await summarize_call(self.call_id, force=True, repo=self.repo)
        except Exception:
            logger.warning("Could not refresh the call summary", exc_info=True)

    async def _finalize_booking(self) -> None:
        """After a booking: save summary + transcript link on the calendar entry, and tell the UI card."""
        import asyncio
        from app.call_summary import build_booking_summary, save_booking_record
        booking, self._finalize_pending = self.last_booking, False
        if not booking or not booking.get("booking_id"):
            return
        summary = build_booking_summary(customer_name=self.customer_name, booking=booking, request=self.task_context)
        saved = True
        try:
            await asyncio.to_thread(save_booking_record, self.call_id, booking["booking_id"], summary, self.repo)
        except Exception:
            saved = False
            logger.warning("Booking summary could not be saved", exc_info=True)
        for card in self.cards:
            if card.get("type") == "booking" and card.get("booking_id") == booking["booking_id"]:
                card.update(calendar_saved=True, summary=summary, summary_saved=saved,
                            record_url=f"/api/bookings/{booking['booking_id']}/record")
        self._spawn(self._refresh_call_summary())   # fuller AI summary of the whole call, saved when ready

    def _resolve_osm_category_and_query(self, concern: str) -> tuple[str, str]:
        """Resolve an OSM provider category & optional filter query from task + concern text."""
        text = (concern or "").strip()
        lower = text.lower()
        generic_answers = {
            "any", "none", "no", "nothing", "anything", "general", "general physician",
            "general practitioner", "gp", "doctor", "dentist", "lawyer", "normal",
            "regular", "checkup", "check-up", "check up", "consultation", "routine",
            "no preference", "doesn't matter", "doesnt matter", "whatever",
        }
        if self.task_type == "doctor":
            specialists = (
                ("cardiologist", r"\b(cardiolog\w*|heart)\b"),
                ("dermatologist", r"\b(dermatolog\w*|skin)\b"),
                ("orthopaedic", r"\b(orthop[ae]+d\w*|bone|joint)\b"),
                ("paediatrician", r"\b(p[ae]+diatric\w*|child)\b"),
                ("neurologist", r"\b(neurolog\w*)\b"),
                ("ophthalmologist", r"\b(ophthalmolog\w*|eye)\b"),
                ("psychiatrist", r"\b(psychiatr\w*)\b"),
                ("gynaecologist", r"\b(gyn[ae]+colog\w*)\b"),
                ("urologist", r"\b(urolog\w*)\b"),
                ("ent_specialist", r"\b(ent|ear nose throat)\b"),
                ("physiotherapist", r"\b(physiotherap\w*|physio)\b"),
                ("hospital", r"\bhospital\b"),
                ("clinic", r"\bclinic\b"),
            )
            combined = f"{self.task_context} {text}".lower()
            for cat, pat in specialists:
                if re.search(pat, combined):
                    return cat, ""
            return "doctor", ("" if lower in generic_answers else text)
        if self.task_type == "dentist":
            return "dentist", ("" if lower in generic_answers else text)
        if self.task_type == "lawyer":
            return "lawyer", ("" if lower in generic_answers else text)
        if self.task_type == "service":
            from app.provider_search import CATEGORY_FILTERS
            combined = f"{self.task_context} {text}".lower()
            for cat in CATEGORY_FILTERS:
                if cat.replace("_", " ") in combined:
                    return cat, ("" if lower in generic_answers else text)
            return (text or "service"), ""
        return self.task_type or "doctor", ("" if lower in generic_answers else text)

    async def _run_osm_provider_search(self, concern: str = "", override_category: str = "") -> str:
        """Run OpenStreetMap real provider discovery in deterministic code (no LLM hallucination)."""
        from app.llm.tools import search_real_local_providers
        if re.search(self.MEDICINE_PATTERN, (concern or "").lower()):
            return "Medicine and pharmacy discovery is out of scope for Riley. I can help find licensed doctors, dentists, clinics, or hospitals instead."
        category, query = self._resolve_osm_category_and_query(concern)
        if override_category:
            category, query = override_category, ""
        self.provider_category = category
        self.provider_query = query
        args = {
            "category": category,
            "postal_code": self.postal_code,
            "locality": self.locality,
            "query": query,
        }
        try:
            result = await asyncio.to_thread(search_real_local_providers, **args)
        except Exception:
            result = {"error": "Could not reach OpenStreetMap search services right now. Please try again in a moment."}
        try:
            self._log_turn(
                "tool", f"search_real_local_providers({args})",
                tool_name="search_real_local_providers", tool_args=args, tool_result=result,
            )
        except Exception:
            pass
        if isinstance(result, dict):
            self._turn_meta["retrieval_latency_ms"] = result.get("retrieval_latency_ms")
            self._turn_meta["retrieval_strategy"] = result.get("retrieval_strategy")
        if isinstance(result, dict) and result.get("needs_location_confirmation"):
            self._pending_concern = concern
            self._location_candidates = list(result.get("candidates") or [])
            self.intake_stage = "locality"
            return format_osm_providers_reply(result)
        self._pending_concern = None
        self._location_candidates = []
        raw_results = list(result.get("results") or []) if isinstance(result, dict) else []
        if not raw_results:
            self.friction.record("search_empty")
        # Keep spoken list, UI provider cards, and selectable options 1-to-1 (top 6 closest).
        self.provider_options = raw_results[:6]
        if isinstance(result, dict):
            result = {**result, "results": self.provider_options}
        try:
            self.cards.extend(build_cards("search_real_local_providers", args, result))
        except Exception:
            pass
        self.intake_stage = "provider_select"
        return format_osm_providers_reply(result, shown=6)

    async def _after_provider_selected(self, chosen: dict, *, booking_type: str, provider_type: str, details: str = "") -> str:
        """Start booking pipeline and fast-track through pre-extracted dates/times if already spoken."""
        self._start_booking_for_provider(chosen, booking_type=booking_type, provider_type=provider_type, details=details)
        btype = self.selected_provider.get("booking_type")
        used_prefill = False
        if btype == "hotel" and len(self.prefilled_dates) >= 2:
            self.booking_draft["date"] = self.prefilled_dates[0]
            self.booking_draft["end_date"] = self.prefilled_dates[1]
            self.prefilled_dates = []
            used_prefill = True
        elif btype != "hotel" and (self.prefilled_dates or self.prefilled_time):
            if self.prefilled_dates:
                self.booking_draft["date"] = self.prefilled_dates[0]
            if self.prefilled_time:
                self.booking_draft["time"] = self.prefilled_time
            self.prefilled_dates = []
            self.prefilled_time = ""
            used_prefill = True

        if used_prefill:
            self._turn_meta["fast_track_turns_saved"] = int(self._turn_meta.get("fast_track_turns_saved") or 0) + 1
            next_step = await self._check_draft_schedule()
            return f"Great choice, {chosen.get('name')}. {next_step}"
        if btype == "hotel":
            return f"Great choice, {chosen.get('name')}. What are your check-in and check-out dates?"
        return f"Great choice, {chosen.get('name')}. What date and time would you like the appointment?"

    async def _handle_provider_selection(self, cleaned: str) -> str:
        """Let the caller pick a real OpenStreetMap provider by number/name, or refine the search."""
        from app.llm.llm_engine import new_conversation
        chosen = match_hotel_choice(cleaned, self.provider_options)
        if chosen is None:
            digits = extract_digit_sequence(cleaned)
            if len(digits) == 6 and re.fullmatch(r"[1-9]\d{5}", digits):
                self.postal_code = digits
                self.intake_stage = "locality"
                return f"Got PIN {digits}. Which locality or neighbourhood should I search in?"
            if re.search(r"\b(general|any doctor|clinic|clinics|all doctors)\b", cleaned.lower()):
                return await self._run_osm_provider_search(override_category="doctor")
            if re.search(r"\b(different|another|change)\s+(locality|area|neighbourhood|neighborhood|pin)\b", cleaned.lower()):
                self.intake_stage = "locality"
                return "Sure. Which locality or neighbourhood should I search instead?"
            if not self.provider_options:
                return "I don't have any matching listings yet. Tell me a different locality, a new six-digit PIN code, or say 'general doctors' to broaden the search."
            self.friction.record("invalid_input")
            return "Which listing would you like? Please say its number or name from the list, or give me a different locality or PIN code."
        self.intake_messages.extend([
            {"role": "assistant", "content": "Which listing would you like?"},
            {"role": "user", "content": f"I choose {chosen.get('name')}"},
        ])
        self.conversation = new_conversation(self.customer_name, self._local_today_str(), self.task_context)
        self.conversation.extend(self.intake_messages)
        btype = chosen.get("booking_type") or chosen.get("domain") or "service"
        ptype = chosen.get("provider_type") or chosen.get("type") or btype
        self.intake_stage = "ready"
        reply = await self._after_provider_selected(chosen, booking_type=btype, provider_type=ptype, details=self.task_context)
        self.conversation.append({"role": "assistant", "content": reply})
        return reply

    async def _run_dentist_search(self) -> str:
        """Search the dentist list (database) in code, then wait for the caller's choice."""
        import asyncio
        from app.csv_providers import has_pin
        from app.llm.tools import search_csv_dentists
        args = {"postal_code": self.postal_code, "rating_preference": self.rating_preference}
        try:
            result = await asyncio.to_thread(search_csv_dentists, **args)
        except Exception:
            result = {"error": "The dentist list could not be searched. Please try again."}
        try:
            self._log_turn("tool", f"search_csv_dentists({args})",
                           tool_name="search_csv_dentists", tool_args=args, tool_result=result)
        except Exception:
            pass
        if isinstance(result, dict):
            self._turn_meta["retrieval_latency_ms"] = result.get("retrieval_latency_ms")
            self._turn_meta["retrieval_strategy"] = result.get("retrieval_strategy")
        self.dentist_options = list(result.get("options") or []) if isinstance(result, dict) else []
        if not self.dentist_options and not result.get("error") and not await asyncio.to_thread(has_pin, self.postal_code):
            # PIN not in the supplied list at all -> use the OpenStreetMap search instead
            self.intake_stage = "locality"
            return ("I don't have dentist records for that PIN in my list, so I'll look it up on OpenStreetMap instead. "
                    "Which locality or neighbourhood are you located in?")
        if not self.dentist_options:
            self.friction.record("search_empty")
        try:
            self.cards.extend(build_cards("search_csv_dentists", args, result))
        except Exception:
            pass
        self.intake_stage = "dentist_select"
        return format_dentist_reply(result)

    async def _handle_dentist_selection(self, cleaned: str) -> str:
        from app.llm.llm_engine import new_conversation
        chosen = match_hotel_choice(cleaned, self.dentist_options)
        if chosen is None:
            digits = extract_digit_sequence(cleaned)
            if len(digits) == 6 and re.fullmatch(r"[1-9]\d{5}", digits):
                self.postal_code = digits
                return await self._run_dentist_search()
            m = re.search(r"(?:rating|rated|star|stars|above|over|minimum|at least)\D{0,12}([0-5](?:\.\d)?)", cleaned.lower())
            if m:
                self.rating_preference = float(m.group(1))
                return await self._run_dentist_search()
            if re.search(r"\b(lower|another|different|other|change|again|more)\b", cleaned.lower()):
                return "Sure. Tell me the new minimum rating from 0 to 5, or a different six-digit PIN code."
            if not self.dentist_options:
                return "I have no dentists to choose from yet. Tell me a lower rating or another PIN code."
            return "Which dentist would you like? Please say its number or name from the list, or give me a new PIN code or rating."
        self.selected_dentist = chosen
        self.intake_messages.extend([
            {"role": "assistant", "content": "Which dentist would you like?"},
            {"role": "user", "content": f"I choose {chosen.get('name')}"},
        ])
        self.conversation = new_conversation(self.customer_name, self._local_today_str(), self.task_context)
        self.conversation.extend(self.intake_messages)
        self.conversation.append({"role": "system", "content": (
            "The caller has CHOSEN this dentist from the supplied dentist list. Do NOT search for dentists again. "
            f"Selected dentist: name={chosen.get('name')}; resource_id={chosen.get('id')}; booking_type=healthcare; "
            f"provider_type=dentist; rating={chosen.get('rating')}; PIN={chosen.get('postal_code')}. "
            "Next: ask for the preferred appointment date and time (one question), then check_calendar_availability with "
            "booking_type healthcare and this exact resource_id, then collect name and phone if still missing, summarize, "
            "get a yes/no confirmation, and only then create_calendar_booking. Always say the entry is SIMULATED; the list "
            "has no address or phone number, so never state any.")})
        self.intake_stage = "ready"
        reply = await self._after_provider_selected(chosen, booking_type="healthcare", provider_type="dentist", details=self.task_context)
        self.conversation.append({"role": "assistant", "content": reply})
        return reply

    async def _handle_hotel_selection(self, cleaned: str) -> str:
        from app.llm.llm_engine import new_conversation
        # 1) caller picked a hotel
        chosen = match_hotel_choice(cleaned, self.hotel_options)
        # 2) caller wants different search criteria (only if they did not pick a hotel)
        if chosen is None:
            digits = extract_digit_sequence(cleaned)
            if len(digits) == 6 and re.fullmatch(r"[1-9]\d{5}", digits):
                self.postal_code = digits
                return await self._run_hotel_search()
            m = re.search(r"(?:rating|rated|star|stars|above|over|minimum|at least)\D{0,12}([0-5](?:\.\d)?)", cleaned.lower())
            if m:
                self.rating_preference = float(m.group(1))
                return await self._run_hotel_search()
            if re.search(r"\b(lower|another|different|other|change|again|more)\b", cleaned.lower()):
                return "Sure. Tell me the new minimum rating from 0 to 5, or a different six-digit PIN code."
            if not self.hotel_options:
                return "I have no hotels to choose from yet. Tell me a lower rating or another PIN code."
            return "Which hotel would you like? Please say its number or name from the list, or give me a new PIN code or rating."
        # chosen: start the deterministic booking pipeline so dates, availability,
        # contact confirmation, and database persistence never rely on LLM tool-call guesses.
        self.selected_hotel = chosen
        self.intake_messages.extend([
            {"role": "assistant", "content": "Which hotel would you like?"},
            {"role": "user", "content": f"I choose {chosen.get('name')}"},
        ])
        self.conversation = new_conversation(self.customer_name, self._local_today_str(), self.task_context)
        self.conversation.extend(self.intake_messages)
        self.conversation.append({"role": "system", "content": (
            "The caller has CHOSEN this hotel from the CSV search. Do NOT search for hotels again. "
            f"Selected hotel: name={chosen.get('name')}; resource_id={chosen.get('id')}; booking_type=hotel; "
            f"guest_count={self.guest_count}; rating={chosen.get('rating')}; suggested_room={chosen.get('suggested_room')}. "
            "Next: ask for check-in and check-out dates (one question), then check_calendar_availability with this exact "
            "resource_id, then collect name and phone if still missing, summarize, get a yes/no confirmation, and only then "
            "create_calendar_booking. Always say the entry is SIMULATED; prices are sample estimates.")})
        self.intake_stage = "ready"
        guest_note = f"{self.guest_count} guests" if self.guest_count else ""
        if chosen.get("suggested_room"):
            guest_note = f"{guest_note}, {chosen['suggested_room']}".strip(", ")
        reply = await self._after_provider_selected(chosen, booking_type="hotel", provider_type="hotel", details=guest_note)
        self.conversation.append({"role": "assistant", "content": reply})
        return reply

    def _start_booking_for_provider(self, chosen: dict, *, booking_type: str, provider_type: str, details: str = "") -> None:
        from app.booking_calendar import canonical_booking_type, register_real_resource
        canon = canonical_booking_type(booking_type or chosen.get("booking_type") or chosen.get("type") or "service")
        register_real_resource({
            "id": chosen.get("id"),
            "type": canon,
            "name": chosen.get("name"),
            "location": chosen.get("address") or chosen.get("location") or "",
            "price": chosen.get("price"),
            "currency": chosen.get("currency"),
            "duration_minutes": 1440 if canon == "hotel" else int(chosen.get("duration_minutes") or 30),
            "capacity": int(chosen.get("capacity") or 1),
            "provider_type": provider_type or chosen.get("provider_type") or canon,
            "provider_category": chosen.get("provider_category") or provider_type or canon,
            "provider": chosen,
        })
        self.selected_provider = {
            **chosen,
            "booking_type": canon,
            "provider_type": provider_type or chosen.get("provider_type") or canon,
        }
        self.booking_draft = {"date": "", "time": "", "end_date": "", "details": details or ""}
        self.booking_stage = "schedule"

    def _has_valid_contact(self) -> bool:
        return bool(
            (self.customer_name or "").strip()
            and re.fullmatch(r"[6-9]\d{9}", str(self.customer_phone or ""))
        )

    def _booking_confirmation_prompt(self) -> str:
        prov = self.selected_provider or {}
        btype = prov.get("booking_type", "service")
        ptype = str(prov.get("provider_type") or btype).replace("_", " ")
        name = prov.get("name") or "selected provider"
        d = self.booking_draft
        if btype == "hotel":
            guest_part = f" for {self.guest_count} guests" if self.guest_count else ""
            when_str = f"check-in {fmt_date_human(d['date'])} to check-out {fmt_date_human(d['end_date'])}{guest_part}"
            label = "hotel booking"
        else:
            when_str = f"on {fmt_date_human(d['date'])} at {fmt_time_human(d['time'])}"
            label = f"{ptype} appointment"
        return (
            f"Just to confirm: a simulated {label} at {name} ({when_str}) under {self.customer_name} "
            f"({self.customer_phone}). This will be saved only to Riley's calendar and the provider will not be contacted. "
            "Should I save this booking?"
        )

    def _advance_to_contact_or_confirm(self) -> str:
        if not (self.customer_name or "").strip():
            self.booking_stage = "name"
            return "That slot is open in Riley's simulated calendar. Before I save it, may I have your full name?"
        if not re.fullmatch(r"[6-9]\d{9}", str(self.customer_phone or "")):
            self.booking_stage = "phone"
            first = self.first_name or (self.customer_name or "").split()[0]
            return f"Thanks, {first}. What is your 10-digit Indian mobile number?"
        self.booking_stage = "confirm_booking"
        return self._booking_confirmation_prompt()

    async def _check_draft_schedule(self) -> str:
        from app.booking_calendar import calendar_service
        prov = self.selected_provider or {}
        btype = prov.get("booking_type", "service")
        rid = str(prov.get("id") or "")
        d = self.booking_draft
        if btype == "hotel":
            if not d.get("date"):
                return "What are your check-in and check-out dates? For example, tomorrow to day after tomorrow, or 25 November to 27 November."
            if not d.get("end_date"):
                return f"Got check-in for {fmt_date_human(d['date'])}. What is your check-out date?"
            avail = await asyncio.to_thread(calendar_service.availability, "hotel", rid, d["date"], d["end_date"])
            try:
                self._log_turn(
                    "tool",
                    f"check_calendar_availability({{'booking_type': 'hotel', 'resource_id': '{rid}', 'date': '{d['date']}', 'end_date': '{d['end_date']}'}})",
                    tool_name="check_calendar_availability",
                    tool_args={"booking_type": "hotel", "resource_id": rid, "date": d["date"], "end_date": d["end_date"]},
                    tool_result=avail,
                )
            except Exception:
                pass
            if avail.get("error"):
                self.friction.record("invalid_input")
                d["date"], d["end_date"] = "", ""
                return avail["error"] + " Please tell me your check-in and check-out dates."
            if not avail.get("available"):
                self.friction.record("slot_conflict")
                d["date"], d["end_date"] = "", ""
                return "Those dates are already full in Riley's simulated calendar for this hotel. Please choose different check-in and check-out dates."
            return self._advance_to_contact_or_confirm()

        # Appointment domains: healthcare, legal, service
        if not d.get("date"):
            return "What date would you like the appointment? You can say tomorrow or a date like 25 November."
        avail = await asyncio.to_thread(calendar_service.availability, btype, rid, d["date"])
        try:
            self._log_turn(
                "tool",
                f"check_calendar_availability({{'booking_type': '{btype}', 'resource_id': '{rid}', 'date': '{d['date']}'}})",
                tool_name="check_calendar_availability",
                tool_args={"booking_type": btype, "resource_id": rid, "date": d["date"]},
                tool_result=avail,
            )
        except Exception:
            pass
        if avail.get("error"):
            self.friction.record("invalid_input")
            d["date"], d["time"] = "", ""
            return avail["error"] + " Please choose a valid date."
        slots = avail.get("slots") or []
        if not avail.get("available") or not slots:
            self.friction.record("slot_conflict")
            d["date"], d["time"] = "", ""
            return f"No simulated slots are open on that date. Please choose another date."
        if not d.get("time"):
            return f"On {fmt_date_human(d['date'])}, Riley's simulated calendar has slots at {fmt_slots_short(slots)}. What time works best for you?"
        # Validate requested time is within bookable simulated hours & not already taken
        try:
            parsed_t = dt.time.fromisoformat(d["time"])
            day_obj = dt.date.fromisoformat(d["date"])
            zone = calendar_service._timezone()
            req_start = dt.datetime.combine(day_obj, parsed_t, tzinfo=zone)
            now_local = dt.datetime.now(zone)
        except ValueError:
            self.friction.record("invalid_input")
            d["time"] = ""
            return f"I didn't recognise that time. Available simulated slots on {fmt_date_human(d['date'])} are {fmt_slots_short(slots)}."
        if req_start <= now_local:
            self.friction.record("invalid_input")
            d["time"] = ""
            return f"That time has already passed. Available simulated slots on {fmt_date_human(d['date'])} are {fmt_slots_short(slots)}."
        if not (9 <= parsed_t.hour <= 19 and parsed_t.minute in (0, 30)):
            self.friction.record("invalid_input")
            d["time"] = ""
            return f"Riley's simulated appointment slots run from 9:00 AM to 7:00 PM on the hour or half-hour. Available slots on {fmt_date_human(d['date'])} are {fmt_slots_short(slots)}."
        req_end = req_start + dt.timedelta(minutes=int(prov.get("duration_minutes") or 30))
        conflict = await asyncio.to_thread(
            calendar_service._overlap_count, btype, rid, req_start.isoformat(), req_end.isoformat()
        )
        if conflict:
            self.friction.record("slot_conflict")
            d["time"] = ""
            return f"That time is already taken in Riley's simulated calendar. Available slots on {fmt_date_human(d['date'])} are {fmt_slots_short(slots)}."
        return self._advance_to_contact_or_confirm()

    async def _execute_confirmed_booking(self) -> str:
        from app.llm.tools import create_calendar_booking
        prov = self.selected_provider or {}
        btype = prov.get("booking_type", "service")
        rid = str(prov.get("id") or "")
        d = self.booking_draft
        args = {
            "booking_type": btype,
            "resource_id": rid,
            "date": d.get("date", ""),
            "time": d.get("time", "") if btype != "hotel" else "",
            "end_date": d.get("end_date", "") if btype == "hotel" else "",
            "details": d.get("details", ""),
        }
        try:
            result = await asyncio.to_thread(
                create_calendar_booking,
                **args,
                customer_id=self.customer_id,
                call_id=self.call_id,
            )
        except Exception as exc:
            logger.exception("create_calendar_booking failed unexpectedly")
            result = {"error": f"Booking save failed ({type(exc).__name__}). No booking was confirmed."}
        try:
            self._log_turn(
                "tool",
                f"create_calendar_booking({args})",
                tool_name="create_calendar_booking", tool_args=args, tool_result=result,
            )
        except Exception:
            pass
        if isinstance(result, dict) and result.get("status") == "demo_confirmed" and result.get("booking_id"):
            self.last_booking = result
            self._finalize_pending = True
            self._turn_meta["booking_verified"] = True
            try:
                self.cards.extend(build_cards("create_calendar_booking", args, result))
            except Exception:
                pass
            name = result.get("resource") or prov.get("name") or "selected provider"
            bid = result["booking_id"]
            if btype == "hotel":
                when_str = f"{fmt_date_human(d['date'])} to {fmt_date_human(d['end_date'])}"
            else:
                when_str = f"{fmt_date_human(d['date'])} at {fmt_time_human(d['time'])}"
            self.booking_stage = None
            self.selected_provider = None
            self.booking_draft = {}
            return (
                f"Done! Your simulated booking for {name} ({when_str}) is saved to Riley's calendar "
                f"(status: demo confirmed, ID: {bid[:8]}). Remember, the provider was not contacted. "
                "Is there anything else I can help you with today?"
            )
        err = (result or {}).get("error") or "I could not save the booking to the database."
        if "mobile" in err.lower() or "full name" in err.lower():
            return self._advance_to_contact_or_confirm()
        if "slot" in err.lower() or "capacity" in err.lower() or "date" in err.lower() or "time" in err.lower():
            self.booking_stage = "schedule"
            self.booking_draft["time"] = ""
            if btype == "hotel":
                self.booking_draft["date"] = ""
                self.booking_draft["end_date"] = ""
        return f"I could not save that booking: {err}"

    async def _handle_booking_stage(self, cleaned: str) -> str:
        """Deterministic post-selection booking state machine for all domains."""
        stage = self.booking_stage
        prov = self.selected_provider or {}
        btype = prov.get("booking_type", "service")
        today = local_today()

        # Allow cancelling or switching provider at any booking stage
        if re.search(r"\b(different|another|change)\s+(hotel|dentist|doctor|lawyer|clinic|provider|place)\b", cleaned.lower()):
            self.booking_stage = None
            self.selected_provider = None
            self.booking_draft = {}
            if self.task_type == "room" and self.hotel_options:
                self.intake_stage = "hotel_select"
                return "No problem. Which hotel from the list would you like instead? Say its number or name, or give a new PIN or rating."
            if self.task_type == "dentist" and self.dentist_options:
                self.intake_stage = "dentist_select"
                return "No problem. Which dentist from the list would you like instead? Say its number or name, or give a new PIN or rating."
            self.intake_stage = "intent"
            return "No problem, I cancelled that draft. What would you like to search for instead?"

        if stage == "schedule":
            if is_no(cleaned) and not extract_dates(cleaned, today) and not extract_time(cleaned):
                self.booking_stage = None
                self.selected_provider = None
                self.booking_draft = {}
                return "No problem, I didn't book that. Is there anything else I can help you with today?"
            dates = extract_dates(cleaned, today)
            if btype == "hotel":
                if len(dates) >= 2:
                    self.booking_draft["date"] = dates[0].isoformat()
                    self.booking_draft["end_date"] = dates[1].isoformat()
                elif len(dates) == 1:
                    if not self.booking_draft.get("date"):
                        self.booking_draft["date"] = dates[0].isoformat()
                    else:
                        self.booking_draft["end_date"] = dates[0].isoformat()
                return await self._check_draft_schedule()
            else:
                if dates:
                    self.booking_draft["date"] = dates[0].isoformat()
                tm = extract_time(cleaned)
                if tm:
                    self.booking_draft["time"] = tm
                return await self._check_draft_schedule()

        if stage == "name":
            if is_no(cleaned):
                self.booking_stage = None
                self.selected_provider = None
                self.booking_draft = {}
                return "No problem, I did not save the booking. Is there anything else I can help you with today?"
            name_clean = re.sub(r"^(?:my name is|i am|i'm|it's|its|this is)\s+", "", cleaned, flags=re.I).strip(" .!,")
            if len(name_clean) < 2 or re.fullmatch(r"[\d\W]+", name_clean):
                return "Please share your full name so I can attach it to your booking."
            parts = name_clean.split()
            if len(parts) >= 2:
                self.first_name, self.surname = parts[0], " ".join(parts[1:])
                self.customer_name = f"{self.first_name} {self.surname}".strip()
                if re.fullmatch(r"[6-9]\d{9}", str(self.customer_phone or "")):
                    self.booking_stage = "confirm_booking"
                    return self._booking_confirmation_prompt()
                self.booking_stage = "phone"
                return f"Thanks, {self.first_name}. What is your 10-digit Indian mobile number?"
            self.first_name = name_clean
            self.booking_stage = "surname"
            return "May I have your surname as well?"

        if stage == "surname":
            surname_clean = re.sub(r"^(?:my surname is|my last name is|it's|its)\s+", "", cleaned, flags=re.I).strip(" .!,")
            if len(surname_clean) < 1 or re.fullmatch(r"[\d\W]+", surname_clean):
                return "Please share your surname."
            self.surname = surname_clean
            self.customer_name = f"{self.first_name} {self.surname}".strip()
            if re.fullmatch(r"[6-9]\d{9}", str(self.customer_phone or "")):
                self.booking_stage = "confirm_booking"
                return self._booking_confirmation_prompt()
            self.booking_stage = "phone"
            return f"Thanks, {self.first_name}. What is your 10-digit Indian mobile number?"

        if stage == "phone":
            if is_no(cleaned) and not extract_digit_sequence(cleaned):
                self.booking_stage = None
                self.selected_provider = None
                self.booking_draft = {}
                return "No problem, I did not save the booking. Is there anything else I can help you with today?"
            phone, error, _count = normalize_indian_mobile(cleaned)
            if error:
                self.friction.record("invalid_input")
                return error
            self.pending_phone = phone
            self.booking_stage = "confirm_phone"
            return f"I heard {spoken_digits(phone)}. Is that correct?"

        if stage == "confirm_phone":
            # Allow user to immediately supply a replacement 10-digit number
            maybe_phone, maybe_err, _ = normalize_indian_mobile(cleaned)
            if maybe_phone and not maybe_err and maybe_phone != self.pending_phone:
                self.friction.record("phone_rejected")
                self.pending_phone = maybe_phone
                return f"Got it, I heard {spoken_digits(maybe_phone)}. Is that correct?"
            if is_yes(cleaned):
                full_name = f"{self.first_name} {self.surname}".strip() or (self.customer_name or "").strip()
                try:
                    await asyncio.to_thread(self._flush_audit_if_remote)
                    self.customer_id = self.repo.update_customer_profile(
                        self.customer_id, self.first_name, self.surname, self.pending_phone
                    ) or self.customer_id
                except Exception as exc:
                    logger.warning("Could not persist customer profile: %s", exc)
                    self.friction.record("invalid_input")
                    self.booking_stage = "phone"
                    return "I couldn't save that phone number right now. Please provide it again."
                self.customer_name = full_name
                self.customer_phone = self.pending_phone
                self.pending_phone = None
                self.booking_stage = "confirm_booking"
                return self._booking_confirmation_prompt()
            if is_no(cleaned):
                self.friction.record("phone_rejected")
                self.booking_stage = "phone"
                self.pending_phone = None
                return "No problem. Please say your 10-digit Indian mobile number again."
            self.friction.record("invalid_input")
            return "Please say yes if I heard the number correctly, or no to repeat it."

        if stage == "confirm_booking":
            # Check if the user wants to modify the date or time before confirming
            new_dates = extract_dates(cleaned, today)
            new_time = extract_time(cleaned)
            if (new_dates or new_time) and not is_yes(cleaned):
                if btype == "hotel":
                    if len(new_dates) >= 2:
                        self.booking_draft["date"] = new_dates[0].isoformat()
                        self.booking_draft["end_date"] = new_dates[1].isoformat()
                    elif len(new_dates) == 1:
                        if "check out" in cleaned.lower() or "checkout" in cleaned.lower():
                            self.booking_draft["end_date"] = new_dates[0].isoformat()
                        else:
                            self.booking_draft["date"] = new_dates[0].isoformat()
                            if self.booking_draft.get("end_date") and self.booking_draft["end_date"] <= self.booking_draft["date"]:
                                self.booking_draft["end_date"] = ""
                else:
                    if new_dates:
                        self.booking_draft["date"] = new_dates[0].isoformat()
                    if new_time:
                        self.booking_draft["time"] = new_time
                self.booking_stage = "schedule"
                return await self._check_draft_schedule()
            if is_yes(cleaned):
                return await self._execute_confirmed_booking()
            if is_no(cleaned):
                self.booking_stage = None
                self.selected_provider = None
                self.booking_draft = {}
                return "No problem, I did not save that booking. Would you like to change anything or search for something else?"
            return "Please say yes to save this simulated booking to Riley's calendar, or no to cancel it."

        return "How would you like to proceed?"

    async def _handle_booking_lookup(self, cleaned: str) -> str:
        """Answer 'is my booking confirmed' / 'check my bookings' from the real database."""
        from app.booking_calendar import calendar_service
        phone, err, _ = normalize_indian_mobile(cleaned)
        lookup_cid = self.customer_id
        if phone and not err and hasattr(self.repo, "get_customer_by_phone"):
            found = await asyncio.to_thread(self.repo.get_customer_by_phone, phone)
            if found:
                lookup_cid = found["id"]
            else:
                return f"I couldn't find any saved bookings under mobile number {phone}. You can also check all bookings on the Bookings page."
        rows = await asyncio.to_thread(calendar_service.list_bookings, customer_id=lookup_cid, limit=10)
        if not rows and not self.customer_phone and not (phone and not err):
            self.intake_stage = "lookup_phone"
            return "I don't see any bookings under this session yet. Share your 10-digit Indian mobile number and I'll look up your saved bookings, or open the Bookings tab to see the full calendar."
        if not rows:
            self.intake_stage = "intent"
            return "You don't have any saved bookings on file yet. Would you like to search for a dentist, doctor, lawyer, or hotel?"
        self.intake_stage = "intent"
        summaries = []
        for r in rows[:3]:
            det = r.get("details") if isinstance(r.get("details"), dict) else {}
            rname = det.get("resource_name") or r.get("resource_id") or "Booking"
            status = "cancelled" if r.get("status") == "cancelled" else "demo confirmed"
            when_raw = str(r.get("start_at") or "")[:16].replace("T", " ")
            summaries.append(f"{rname} ({when_raw}, {status})")
        extra = f" Plus {len(rows) - 3} more on the Bookings page." if len(rows) > 3 else ""
        return f"I found {len(rows)} simulated booking{'s' if len(rows) != 1 else ''}: " + "; ".join(summaries) + "." + extra + " Is there anything else I can help you with today?"

    async def _fast_track_from_intent(self, extracted: dict[str, Any], cleaned: str) -> str:
        """Advance directly through every slot already provided in a one-shot English/Hinglish utterance."""
        from app.llm.llm_engine import new_conversation
        task = extracted["task_type"]
        self.task_type = task
        self.task_context = cleaned
        self.intake_messages.append({"role": "user", "content": cleaned})
        saved_turns = 0

        if extracted.get("dates"):
            self.prefilled_dates = list(extracted["dates"])
        if extracted.get("time"):
            self.prefilled_time = str(extracted["time"])
        if extracted.get("concern"):
            self.prefilled_concern = str(extracted["concern"])

        if task == "flight":
            try: local_today_d = dt.datetime.now(ZoneInfo(settings.default_timezone)).date()
            except Exception: local_today_d = dt.datetime.now(ZoneInfo("Asia/Kolkata")).date()
            self.conversation = new_conversation(self.customer_name, local_today_d.strftime("%Y-%m-%d (%A)"), self.task_context)
            self.conversation.extend(self.intake_messages)
            self.intake_stage = "ready"
            reply = "Where would you like to fly from and to, and what is your departure date?"
            self.conversation.append({"role": "assistant", "content": reply})
            return reply

        if task == "room":
            if extracted.get("guest_count") is not None:
                self.guest_count = int(extracted["guest_count"])
                saved_turns += 1
            if extracted.get("postal_code"):
                self.postal_code = str(extracted["postal_code"])
                saved_turns += 1
            if extracted.get("rating_preference") is not None:
                self.rating_preference = float(extracted["rating_preference"])
                self._rating_prefilled = True
                saved_turns += 1
            self._turn_meta["fast_track_turns_saved"] = saved_turns
            if self.guest_count is None:
                self.intake_stage = "guest_count"
                return "How many guests will be staying?"
            if not self.postal_code:
                self.intake_stage = "pin"
                return "Thanks. What six-digit PIN code should I search around?"
            if extracted.get("rating_preference") is None:
                self.intake_stage = "rating_preference"
                return "What minimum hotel rating would you prefer, from 0 to 5?"
            return await self._run_hotel_search()

        # Healthcare (dentist / doctor), Legal, Local Service
        if extracted.get("postal_code"):
            self.postal_code = str(extracted["postal_code"])
            saved_turns += 1
        if extracted.get("locality"):
            self.locality = str(extracted["locality"])
            saved_turns += 1
        if extracted.get("rating_preference") is not None:
            self.rating_preference = float(extracted["rating_preference"])
            self._rating_prefilled = True

        if not self.postal_code:
            self._turn_meta["fast_track_turns_saved"] = saved_turns
            self.intake_stage = "pin"
            return "May I have the six-digit PIN code for the area you want to search?"

        if task == "dentist" and await asyncio.to_thread(has_pin, self.postal_code):
            if extracted.get("rating_preference") is not None:
                saved_turns += 1
                self._turn_meta["fast_track_turns_saved"] = saved_turns
                return await self._run_dentist_search()
            self._turn_meta["fast_track_turns_saved"] = saved_turns
            self.intake_stage = "dentist_rating"
            return "I have dentists on file for that PIN. What minimum rating would you prefer, from 0 to 5?"

        if not self.locality:
            self._turn_meta["fast_track_turns_saved"] = saved_turns
            self.intake_stage = "locality"
            return "Which locality or neighbourhood are you located in?"

        # Both PIN and locality are already known!
        if self.prefilled_concern:
            saved_turns += 1
            self._turn_meta["fast_track_turns_saved"] = saved_turns
            return await self._run_osm_provider_search(self.prefilled_concern)

        self._turn_meta["fast_track_turns_saved"] = saved_turns
        try: local_today_d = dt.datetime.now(ZoneInfo(settings.default_timezone)).date()
        except Exception: local_today_d = dt.datetime.now(ZoneInfo("Asia/Kolkata")).date()
        self.conversation = new_conversation(self.customer_name, local_today_d.strftime("%Y-%m-%d (%A)"), self.task_context)
        self.conversation.extend(self.intake_messages)
        self.intake_stage = "provider_query" if task in {"doctor", "dentist", "lawyer", "service"} else "ready"
        next_questions = {
            "dentist": "What dental treatment or concern should I look for?",
            "doctor": "What medical specialty or concern should I look for?",
            "lawyer": "What type of legal matter do you need help with?",
            "service": "What specific service or requirement should I look for?",
        }
        reply = next_questions.get(task, "What would you like me to look for?")
        self.conversation.append({"role": "assistant", "content": reply})
        return reply

    async def send(self, message: str) -> str:
        from app.llm.llm_engine import llm_engine, new_conversation
        t_turn_start = time.perf_counter()
        cleaned = message.strip()
        self.cards = []
        self._turn_meta = {
            "language_mode": detect_language_mode(cleaned),
            "slots_extracted_count": 0,
            "fast_track_turns_saved": 0,
            "retrieval_latency_ms": None,
            "retrieval_strategy": None,
            "hallucination_intercepted": False,
            "booking_verified": False,
            "medicine_refused": False,
        }
        self.language_mode = self._turn_meta["language_mode"]
        if self.ended:
            return "This Riley session has ended. Please start a new session to continue."
        if not cleaned:
            self.friction.record("empty_stt")
            return "Sorry, I didn't catch that. Could you please repeat?"
        cfi_before = self.friction.cfi
        self.state_machine.transition(CallState.PROCESSING)
        self._log_turn("user", cleaned)
        farewell = re.sub(r"[^a-z ]", "", cleaned.lower()).strip()
        last_assistant = next((m.get("content", "") for m in reversed(self.conversation)
                               if m.get("role") == "assistant"), "").lower()
        explicit_farewell = farewell in {"goodbye", "bye", "end the call", "thats all", "that is all", "im done", "i am done", "done for now", "nothing else", "alvida", "bas itna hi"}
        thanks_farewell = farewell in {"thanks", "thank you", "thank you very much", "dhanyavaad", "shukriya"} and (not self.booking_stage) and ("anything else" in last_assistant or self.intake_stage == "intent")
        contextual_no = farewell in {"no", "nope", "nahi"} and "anything else" in last_assistant and not self.booking_stage
        if explicit_farewell or thanks_farewell or contextual_no:
            reply = "Thank you for choosing Riley. Have a great day. Goodbye."
            self.state_machine.transition(CallState.ENDING)
            self._log_turn("assistant", reply)
            await asyncio.to_thread(self._flush_audit_if_remote)
            self.repo.end_call(self.call_id, status="completed", end_reason="user_goodbye")
            self.end_persisted = True
            self.ended = True
            self._spawn(self._refresh_call_summary())   # transcript summary is saved automatically
            self.state_machine.transition(CallState.ENDED)
            self.last_spoken_text = reply
            self.last_voice_profile = compute_voice_profile(
                intake_stage=self.intake_stage, booking_stage=None, task_type=self.task_type, cfi=self.friction.cfi
            )
            return reply

        booking_created_this_turn = False

        async def generate_llm_reply() -> str:
            nonlocal booking_created_this_turn
            def on_tool_call(name, args, result):
                nonlocal booking_created_this_turn
                self._log_turn("tool", f"{name}({args})",
                               tool_name=name, tool_args=args, tool_result=result)
                if name == "search_csv_hotels" and isinstance(result, dict):
                    self.hotel_options = list(result.get("options") or [])
                if name == "search_real_local_providers" and isinstance(result, dict):
                    self.provider_options = list(result.get("results") or [])
                if (name == "create_calendar_booking" and isinstance(result, dict)
                        and result.get("status") == "demo_confirmed" and result.get("booking_id")):
                    self.last_booking, self._finalize_pending = result, True
                    booking_created_this_turn = True
                    self._turn_meta["booking_verified"] = True
                try:
                    self.cards.extend(build_cards(name, args, result))
                except Exception:
                    pass  # cards are a display extra; never break the chat reply
            parts = []
            # Once the hotel search has run, the model must never search again on its own:
            # that re-run was the "I found N hotels" loop. Re-searching is handled in code.
            disabled = ({"search_csv_hotels"} if self.task_type == "room"
                        else {"search_csv_dentists"} if self.task_type == "dentist" else None)
            async for token in llm_engine.generate_reply(
                self.conversation, self.customer_id, self.call_id, on_tool_call=on_tool_call,
                disabled_tools=disabled,
            ):
                parts.append(token)
            return "".join(parts).strip() or "Sorry, I didn't catch that. Could you say that once more?"

        if self.booking_stage:
            self.conversation.append({"role": "user", "content": cleaned})
            reply = await self._handle_booking_stage(cleaned)
            self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "lookup_phone":
            reply = await self._handle_booking_lookup(cleaned)
            self.conversation.append({"role": "user", "content": cleaned})
            self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "intent" and is_booking_lookup_intent(cleaned):
            reply = await self._handle_booking_lookup(cleaned)
            self.conversation.append({"role": "user", "content": cleaned})
            self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "intent":
            extracted = extract_multislot_intent(cleaned, local_today())
            self._turn_meta["slots_extracted_count"] = len(extracted.get("slots_extracted") or [])
            if extracted.get("medicine_blocked") or is_medicine_out_of_scope(cleaned):
                self._turn_meta["medicine_refused"] = True
                reply = "Medicine and pharmacy discovery is out of scope for Riley. I can help find licensed doctors, dentists, clinics, hospitals, lawyers, or hotels instead."
                self.intake_messages.append({"role": "user", "content": cleaned})
            elif not extracted.get("task_type"):
                reply = "I can help find doctors, dentists, lawyers, hotels, flights and local services. What would you like to find?"
                self.intake_messages.append({"role": "user", "content": cleaned})
            else:
                reply = await self._fast_track_from_intent(extracted, cleaned)
        elif self.intake_stage == "guest_count":
            nums = re.findall(r"\d+", cleaned)
            guests = int(nums[0]) if nums else 0
            if not guests:
                for tok in re.findall(r"[a-z]+", cleaned.lower()):
                    if tok in ALL_NUMBER_WORDS:
                        guests = ALL_NUMBER_WORDS[tok]
                        break
            if not 1 <= guests <= 20:
                self.friction.record("invalid_input")
                reply = "Please tell me the number of guests, from 1 to 20."
            else:
                self.guest_count = guests
                if self.postal_code and self._rating_prefilled:
                    self._turn_meta["fast_track_turns_saved"] = 2
                    reply = await self._run_hotel_search()
                elif self.postal_code:
                    self._turn_meta["fast_track_turns_saved"] = 1
                    self.intake_stage = "rating_preference"
                    reply = "What minimum hotel rating would you prefer, from 0 to 5?"
                else:
                    self.intake_stage = "pin"
                    reply = "Thanks. What six-digit PIN code should I search around?"
        elif self.intake_stage == "rating_preference":
            found = re.search(r"(?:[0-5](?:\.\d)?)", cleaned)
            parsed_rating = extract_rating_preference(cleaned)
            if found or parsed_rating is not None or re.search(r"\b(any|none|no preference|no minimum|doesn'?t matter|whatever|koi bhi)\b", cleaned.lower()):
                self.rating_preference = float(found.group(0)) if found else (float(parsed_rating) if parsed_rating is not None else 0.0)
                self.intake_messages.extend([
                    {"role":"assistant","content":"What minimum hotel rating would you prefer, from 0 to 5?"},
                    {"role":"user","content":str(self.rating_preference)},
                ])
                reply = await self._run_hotel_search()
            else:
                self.friction.record("invalid_input")
                reply = "What minimum hotel rating would you prefer, from 0 to 5?"
        elif self.intake_stage == "hotel_select":
            reply = await self._handle_hotel_selection(cleaned)
        elif self.intake_stage == "dentist_rating":
            found = re.search(r"[0-5](?:\.\d)?", cleaned)
            parsed_rating = extract_rating_preference(cleaned)
            if found or parsed_rating is not None or re.search(r"\b(any|none|no preference|no minimum|doesn'?t matter|whatever|koi bhi)\b", cleaned.lower()):
                self.rating_preference = float(found.group(0)) if found else (float(parsed_rating) if parsed_rating is not None else 0.0)
                self.intake_messages.extend([
                    {"role": "assistant", "content": "What minimum dentist rating would you prefer, from 0 to 5?"},
                    {"role": "user", "content": str(self.rating_preference)},
                ])
                reply = await self._run_dentist_search()
            else:
                self.friction.record("invalid_input")
                reply = "What minimum dentist rating would you prefer, from 0 to 5?"
        elif self.intake_stage == "dentist_select":
            reply = await self._handle_dentist_selection(cleaned)
        elif self.intake_stage == "provider_query":
            self.intake_messages.append({"role": "user", "content": cleaned})
            reply = await self._run_osm_provider_search(cleaned)
        elif self.intake_stage == "provider_select":
            reply = await self._handle_provider_selection(cleaned)
        elif self.intake_stage == "pin":
            digits = extract_digit_sequence(cleaned)
            if len(digits) < 6:
                self.friction.record("invalid_input")
                remaining = 6 - len(digits)
                unit = "digit" if remaining == 1 else "digits"
                reply = f"I have {len(digits)} digits. Please provide the remaining {remaining} {unit}."
            elif len(digits) > 6:
                self.friction.record("invalid_input")
                reply = "I heard more than six digits. Please provide your exact six-digit PIN code."
            elif not re.fullmatch(r"[1-9]\d{5}", digits):
                self.friction.record("invalid_input")
                reply = "That does not look like a valid Indian PIN code. Please provide six digits beginning from 1 to 9."
            else:
                self.postal_code = digits
                if self.task_type == "room":
                    self.intake_messages.extend([
                        {"role":"assistant","content":"What six-digit PIN code should I search around?"},
                        {"role":"user","content":digits},
                    ])
                    if self._rating_prefilled:
                        self._turn_meta["fast_track_turns_saved"] = self._turn_meta.get("fast_track_turns_saved", 0) + 1
                        reply = await self._run_hotel_search()
                    else:
                        self.intake_stage = "rating_preference"
                        reply = "What minimum hotel rating would you prefer, from 0 to 5?"
                elif self.task_type == "dentist" and await asyncio.to_thread(has_pin, digits):
                    self.intake_messages.extend([
                        {"role": "assistant", "content": "May I have the six-digit PIN code for the area you want to search?"},
                        {"role": "user", "content": digits},
                    ])
                    if self._rating_prefilled:
                        self._turn_meta["fast_track_turns_saved"] = self._turn_meta.get("fast_track_turns_saved", 0) + 1
                        reply = await self._run_dentist_search()
                    else:
                        self.intake_stage = "dentist_rating"
                        reply = "I have dentists on file for that PIN. What minimum rating would you prefer, from 0 to 5?"
                else:
                    self.intake_stage = "locality"
                    self.intake_messages.extend([
                        {"role": "assistant", "content": "May I have the six-digit PIN code for the area you want to search?"},
                        {"role": "user", "content": digits},
                    ])
                    reply = "Which locality or neighbourhood are you located in?"
        elif self.intake_stage == "locality":
            locality = cleaned.strip(" .,!")
            # If disambiguating multiple geocoded candidates, accept a number ("1", "first") too.
            if self._location_candidates:
                picked = match_hotel_choice(locality, [{"name": c} for c in self._location_candidates])
                if picked is not None:
                    locality = picked["name"]
            if len(locality) < 2 or re.fullmatch(r"\d+", locality):
                self.friction.record("invalid_input")
                reply = "Please tell me the locality or neighbourhood name, not another PIN code."
            else:
                self.locality = locality
                self._location_candidates = []
                self.intake_messages.extend([
                    {"role": "assistant", "content": "Which locality or neighbourhood are you located in?"},
                    {"role": "user", "content": locality},
                ])
                today_d = local_today()
                self.conversation = new_conversation(self.customer_name, today_d.strftime("%Y-%m-%d (%A)"), self.task_context)
                self.conversation.extend(self.intake_messages)
                queued_concern = self._pending_concern if self._pending_concern is not None else (self.prefilled_concern or None)
                if queued_concern is not None and self.task_type in {"doctor", "dentist", "lawyer", "service"}:
                    self._pending_concern = None
                    self.prefilled_concern = None
                    reply = await self._run_osm_provider_search(queued_concern)
                else:
                    self.intake_stage = "provider_query" if self.task_type in {"doctor", "dentist", "lawyer", "service"} else "ready"
                    next_questions = {
                        "room": "What are your check-in and check-out dates?",
                        "dentist": "What dental treatment or concern should I look for?",
                        "doctor": "What medical specialty or concern should I look for?",
                        "lawyer": "What type of legal matter do you need help with?",
                        "service": "What specific service or requirement should I look for?",
                    }
                    reply = next_questions.get(self.task_type, "What would you like me to look for?")
                self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "first_name":
            self.conversation.append({"role": "user", "content": cleaned})
            parts = cleaned.split()
            if len(parts) >= 2:
                self.first_name, self.surname = parts[0], " ".join(parts[1:])
                self.intake_stage = "phone"
                reply = f"Thanks, {self.first_name}. What is your 10-digit Indian mobile number?"
            else:
                self.first_name = cleaned
                self.intake_stage = "surname"
                reply = "May I have your surname as well?"
            self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "surname":
            self.surname = cleaned
            self.conversation.append({"role": "user", "content": cleaned})
            self.intake_stage = "phone"
            reply = f"Thanks, {self.first_name}. What is your 10-digit Indian mobile number?"
            self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "phone":
            phone, error, _digit_count = normalize_indian_mobile(cleaned)
            if error:
                self.friction.record("invalid_input")
                reply = error
            else:
                self.pending_phone = phone
                self.intake_stage = "confirm_phone"
                reply = f"I heard {spoken_digits(phone)}. Is that correct?"
                self.conversation.append({"role": "user", "content": phone})
                self.conversation.append({"role": "assistant", "content": reply})
        elif self.intake_stage == "confirm_phone":
            maybe_phone, maybe_err, _ = normalize_indian_mobile(cleaned)
            if maybe_phone and not maybe_err and maybe_phone != self.pending_phone:
                self.friction.record("phone_correction")
                self.pending_phone = maybe_phone
                reply = f"Got it, I heard {spoken_digits(maybe_phone)}. Is that correct?"
                self.conversation.append({"role": "user", "content": maybe_phone})
                self.conversation.append({"role": "assistant", "content": reply})
            elif is_yes(cleaned):
                full_name = f"{self.first_name} {self.surname}".strip()
                try:
                    await asyncio.to_thread(self._flush_audit_if_remote)
                    self.customer_id = self.repo.update_customer_profile(
                        self.customer_id, self.first_name, self.surname, self.pending_phone
                    ) or self.customer_id
                except Exception:
                    self.intake_stage = "phone"
                    reply = "I couldn't save that phone number. Please provide it again."
                else:
                    self.customer_name = full_name
                    self.customer_phone = self.pending_phone
                    self.conversation.append({"role": "user", "content": "Yes, that number is correct."})
                    self.intake_stage = "ready"
                    reply = await generate_llm_reply()
                    self.conversation.append({"role": "assistant", "content": reply})
                    if "?" in reply and not self.customer_name and "name" in reply.lower():
                        self.intake_stage = "first_name"
                    elif "?" in reply and not self.customer_phone and any(word in reply.lower() for word in ("phone", "mobile")):
                        self.intake_stage = "phone"
            elif is_no(cleaned):
                self.intake_stage = "phone"
                self.pending_phone = None
                reply = "No problem. Please say your 10-digit Indian mobile number again."
                self.conversation.append({"role": "user", "content": "The number is incorrect."})
                self.conversation.append({"role": "assistant", "content": reply})
            else:
                reply = "Please say yes if I heard the number correctly, or no to repeat it."
        else:
            # If the user just selected a real provider returned by search_real_local_providers,
            # move straight into the deterministic booking pipeline so dates, contact, and DB write are guaranteed.
            chosen_osm = match_hotel_choice(cleaned, self.provider_options) if self.provider_options else None
            if chosen_osm is not None:
                self.conversation.append({"role": "user", "content": cleaned})
                btype = chosen_osm.get("booking_type") or chosen_osm.get("domain") or "service"
                ptype = chosen_osm.get("provider_type") or chosen_osm.get("type") or btype
                self._start_booking_for_provider(chosen_osm, booking_type=btype, provider_type=ptype, details=self.task_context)
                if self.selected_provider.get("booking_type") == "hotel":
                    reply = f"Great choice, {chosen_osm.get('name')}. What are your check-in and check-out dates?"
                else:
                    reply = f"Great choice, {chosen_osm.get('name')}. What date and time would you like the appointment?"
                self.conversation.append({"role": "assistant", "content": reply})
            elif is_booking_lookup_intent(cleaned):
                self.conversation.append({"role": "user", "content": cleaned})
                reply = await self._handle_booking_lookup(cleaned)
                self.conversation.append({"role": "assistant", "content": reply})
            else:
                self.conversation.append({"role": "user", "content": cleaned})
                reply = await generate_llm_reply()
                # Hallucination guard: never let a small local LLM claim a booking was saved
                # when create_calendar_booking did not actually execute and confirm on this turn.
                if not booking_created_this_turn and re.search(
                    r"\b(has been|have|was)\s+(saved|booked|confirmed|simulated)\b.{0,60}\b(calendar|booking|appointment|reservation)\b",
                    reply,
                    re.I,
                ):
                    self._turn_meta["hallucination_intercepted"] = True
                    self.friction.record("hallucination_blocked")
                    logger.warning("Intercepted hallucinated booking confirmation from LLM: %s", reply[:160])
                    reply = (
                        "I haven't saved anything to Riley's calendar yet. Please choose a specific provider from the list "
                        "and confirm your preferred date, time, full name, and 10-digit mobile number so I can save it."
                    )
                lowered = reply.lower()
                asks_name = any(phrase in lowered for phrase in ("your name", "full name", "may i have your name", "what name should i put"))
                asks_phone = any(phrase in lowered for phrase in ("phone number", "mobile number", "contact number", "number to reach"))
                if "?" in reply and not self.customer_name and asks_name:
                    self.intake_stage = "first_name"
                    reply = "Before I take your contact number, may I have your full name?"
                elif "?" in reply and not self.customer_phone and asks_phone:
                    if not self.customer_name:
                        self.intake_stage = "first_name"
                        reply = "Before I take your contact number, may I have your full name?"
                    else:
                        self.intake_stage = "phone"
                        reply = "What is your 10-digit Indian mobile number?"
                self.conversation.append({"role": "assistant", "content": reply})

        # Smooth progress decays friction toward 0.0 when no new friction occurred this turn
        if self.friction.cfi == cfi_before and cfi_before > 0:
            self.friction.record("smooth_progress")

        self._log_turn("assistant", reply)
        if self._finalize_pending:
            await self._finalize_booking()

        has_provider_cards = any(c.get("type") == "providers" and c.get("items") for c in self.cards)
        voice_profile = compute_voice_profile(
            intake_stage=self.intake_stage,
            booking_stage=self.booking_stage,
            task_type=self.task_type,
            cfi=self.friction.cfi,
            has_provider_cards=has_provider_cards,
        )
        spoken_text, cog_stats = build_spoken_text(reply, cards=self.cards, voice_profile=voice_profile)
        turn_latency_ms = round((time.perf_counter() - t_turn_start) * 1000.0, 2)
        self.last_spoken_text = spoken_text
        self.last_voice_profile = voice_profile
        self.last_turn_telemetry = {
            "call_id": self.call_id,
            "task_type": self.task_type,
            "intake_stage": self.intake_stage,
            "booking_stage": self.booking_stage,
            "language_mode": self._turn_meta["language_mode"],
            "turn_latency_ms": turn_latency_ms,
            "retrieval_latency_ms": self._turn_meta.get("retrieval_latency_ms"),
            "retrieval_strategy": self._turn_meta.get("retrieval_strategy"),
            "cfi": self.friction.cfi,
            "prosody_mode": voice_profile["mode"],
            "speech_rate": voice_profile["speech_rate"],
            "slots_extracted_count": self._turn_meta["slots_extracted_count"],
            "fast_track_turns_saved": self._turn_meta["fast_track_turns_saved"],
            "cognitive_load_reduction_pct": cog_stats["cognitive_load_reduction_pct"],
            "raw_words": cog_stats["raw_words"],
            "spoken_words": cog_stats["spoken_words"],
            "hallucination_intercepted": self._turn_meta["hallucination_intercepted"],
            "booking_verified": self._turn_meta["booking_verified"],
            "medicine_refused": self._turn_meta["medicine_refused"],
        }
        telemetry_store.record_turn(self.last_turn_telemetry)

        self.state_machine.transition(CallState.SPEAKING)
        self.state_machine.transition(CallState.LISTENING)
        return reply

@router.get("/health")
async def web_health():
    sb = _supabase()
    if sb is not None:
        ok = True
        try:
            sb.table("customers").select("id").limit(1).execute()
        except Exception:
            ok = False
        return {"status": "ok" if ok else "degraded", "storage_backend": "supabase", "database": "Supabase PostgreSQL", "database_exists": ok}
    return {"status": "ok", "storage_backend": "sqlite", "database": str(_db_path()), "database_exists": _db_path().exists()}

@router.post("/session")
async def start_session(req: StartSessionRequest):
    session = WebChatSession(req.session_key.strip())
    session_id = str(uuid.uuid4())
    _sessions[session_id] = session
    return {
        "session_id": session_id,
        "reply": session.greeting,
        "spoken_text": session.last_spoken_text,
        "voice_profile": session.last_voice_profile,
        "customer_name": session.customer_name,
    }

@router.post("/chat")
async def chat(req: ChatRequest):
    session = _sessions.get(req.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found. Start a new session.")
    try:
        reply = await session.send(req.message.strip())
        return {
            "reply": reply,
            "spoken_text": getattr(session, "last_spoken_text", reply),
            "ended": session.ended,
            "end_persisted": session.end_persisted,
            "cards": getattr(session, "cards", []),
            "voice_profile": getattr(session, "last_voice_profile", None),
            "telemetry": getattr(session, "last_turn_telemetry", None),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent request failed: {type(exc).__name__}")


@router.get("/telemetry")
async def get_telemetry():
    return telemetry_store.summary()


@router.post("/telemetry/client")
async def post_client_telemetry(req: ClientTelemetryRequest):
    session = _sessions.get(req.session_id) if req.session_id else None
    cfi = None
    if session is not None and req.event_type == "barge_in":
        cfi = session.friction.record("barge_in")
    saved = telemetry_store.record_client_event({
        "session_id": req.session_id,
        "call_id": session.call_id if session else None,
        "event_type": req.event_type,
        "ttfa_ms": req.ttfa_ms,
        "barge_in_cut_ms": req.barge_in_cut_ms,
        "speech_rate": req.speech_rate,
        "prosody_mode": req.prosody_mode,
        "cfi": cfi,
    })
    return {"ok": True, "cfi": cfi, "event": saved}


@router.get("/telemetry/export")
async def export_telemetry(format: str = "csv"):
    fmt = (format or "csv").strip().lower()
    if fmt == "json":
        return Response(
            content=json.dumps({"summary": telemetry_store.summary(), "rows": telemetry_store.export_rows()}, indent=2, default=str),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="riley-research-telemetry.json"'},
        )
    return Response(
        content=telemetry_store.export_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="riley-research-telemetry.csv"'},
    )


@router.post("/transcribe")
async def transcribe_audio(audio: UploadFile = File(...)):
    """Transcribe a browser-recorded audio clip with the local faster-whisper model."""
    import os, shutil, subprocess, tempfile
    if not shutil.which("ffmpeg"):
        raise HTTPException(status_code=503, detail="ffmpeg is required for browser microphone audio. Install it with: brew install ffmpeg")
    raw = await audio.read()
    if not raw:
        raise HTTPException(status_code=400, detail="No microphone audio received")
    suffix = ".webm" if "webm" in (audio.content_type or "") else ".audio"
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
            f.write(raw); temp_path = f.name
        converted = subprocess.run(["ffmpeg", "-v", "error", "-i", temp_path, "-f", "s16le", "-ac", "1", "-ar", "16000", "pipe:1"], capture_output=True, timeout=45)
        if converted.returncode != 0 or not converted.stdout:
            raise HTTPException(status_code=422, detail="Could not decode microphone audio. Try recording again.")
        from app.stt.stt_engine import stt_engine
        text = await __import__("asyncio").to_thread(stt_engine.transcribe_pcm16, converted.stdout, 16000)
        return {"text": text}
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="Audio conversion timed out") from exc
    finally:
        if temp_path and os.path.exists(temp_path): os.unlink(temp_path)

@router.post("/speech")
async def speech(req: SpeechRequest):
    from app.tts.tts_engine import tts_engine
    try:
        audio = bytearray()
        async for chunk in tts_engine.synthesize_stream(req.text):
            audio.extend(chunk)
        if not audio:
            raise RuntimeError("TTS engine returned an empty audio stream")
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(tts_engine.output_sample_rate)
            wav.writeframes(bytes(audio))
        return Response(content=buffer.getvalue(), media_type="audio/wav")
    except Exception as exc:
        model_path = Path(settings.piper_model_path)
        detail = str(exc)
        if settings.tts_engine.lower() == "piper" and not model_path.exists():
            detail = f"Piper voice model is missing: {model_path}. Browser voice fallback will be used."
        raise HTTPException(status_code=503, detail=detail[:500]) from exc

@router.get("/dashboard")
async def dashboard():
    sb = _supabase()
    if sb is not None:
        customers_total = _sb_count(sb, "customers")
        calls_total = _sb_count(sb, "calls")
        calendar_total = _sb_count(sb, "calendar_bookings")
        calendar_appointments = sum(_sb_count(sb, "calendar_bookings", {"booking_type": kind}) for kind in ("healthcare", "legal", "service", "doctor", "dentist", "lawyer"))
        return {
            "customers": customers_total, "calls": calls_total,
            "appointments": calendar_appointments,
            "calendar_bookings": calendar_total,
            "bookings": calendar_total,
            "database": "Supabase PostgreSQL", "storage": "Supabase",
        }
    tables = _tables()
    def count(table: str) -> int:
        if table not in tables:
            return 0
        with _connect() as db:
            return int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    calendar_total = count("calendar_bookings")
    calendar_appointments = 0
    if "calendar_bookings" in tables:
        with _connect() as db:
            calendar_appointments = int(db.execute(
                "SELECT COUNT(*) FROM calendar_bookings WHERE lower(booking_type) IN ('healthcare','legal','service','doctor','dentist','lawyer')"
            ).fetchone()[0])
    return {
        "customers": count("customers"), "calls": count("calls"),
        "appointments": calendar_appointments,
        "calendar_bookings": calendar_total,
        "bookings": calendar_total,
        "database": str(_db_path()),
        "storage": "SQLite (local)" if settings.storage_backend.lower() == "sqlite" else "Supabase Free Cloud"
    }

def _sb_customer_map(sb, customer_ids: set[str]) -> dict[str, dict]:
    ids = [cid for cid in customer_ids if cid]
    if not ids:
        return {}
    try:
        rows = sb.table("customers").select("id,full_name,phone_number").in_("id", ids).execute().data or []
    except Exception:
        rows = sb.table("customers").select("id,full_name,phone_number").execute().data or []
    return {str(c["id"]): c for c in rows}


def _enrich_calendar_row(row: dict, customer_map: dict[str, dict]) -> dict[str, Any]:
    row = dict(row)
    details = row.get("details")
    if isinstance(details, str):
        try:
            details = json.loads(details or "{}")
        except (TypeError, json.JSONDecodeError):
            details = {}
        row["details"] = details
    elif not isinstance(details, dict):
        row["details"] = {}
    customer = customer_map.get(str(row.get("customer_id")), {})
    row["customer_name"] = customer.get("full_name")
    row["customer_phone"] = customer.get("phone_number")
    row["source"] = "calendar"
    btype = str(row.get("booking_type") or "").lower()
    canonical = (row["details"].get("canonical_domain")
                 or {"doctor": "healthcare", "dentist": "healthcare", "healthcare": "healthcare",
                     "lawyer": "legal", "legal": "legal", "room": "hotel", "hotel": "hotel"}.get(btype, btype or "service"))
    row["display_type"] = row["details"].get("provider_type") or canonical or "reservation"
    row["domain"] = canonical
    row["is_appointment"] = canonical in {"healthcare", "legal", "service"} or btype in {"healthcare", "legal", "service", "doctor", "dentist", "lawyer"}
    return row


@router.get("/bookings")
async def bookings(limit: int = 100):
    """Return both modern calendar bookings and legacy clinic appointments.

    These are two real tables in the original project. Fetching each table
    independently avoids the old LIMIT allocation bug where a full calendar
    table could hide every row from appointments.
    """
    limit = max(1, min(limit, 500))
    sb = _supabase()
    if sb is not None:
        result: list[dict[str, Any]] = []
        cal_rows = sb.table("calendar_bookings").select("*").order("start_at", desc=True).limit(limit).execute().data or []
        appt_rows = sb.table("appointments").select("*").order("start_time", desc=True).limit(limit).execute().data or []
        cids = {str(r.get("customer_id")) for r in cal_rows + appt_rows if r.get("customer_id")}
        customer_map = _sb_customer_map(sb, cids)
        for row in cal_rows:
            result.append(_enrich_calendar_row(row, customer_map))
        for row in appt_rows:
            row = dict(row)
            customer = customer_map.get(str(row.get("customer_id")), {})
            row["customer_name"] = customer.get("full_name")
            row["customer_phone"] = customer.get("phone_number")
            row["source"] = "legacy_appointment"
            row["display_type"] = "legacy clinic appointment"
            row["booking_type"] = _infer_appointment_type(row.get("service_id"))
            row["resource_name"] = row.get("staff_id") or row.get("service_id") or "Clinic appointment"
            row["is_appointment"] = True
            result.append(row)
        result.sort(key=lambda x: str(x.get("start_at") or x.get("start_time") or x.get("created_at") or ""), reverse=True)
        return result[:limit]
    tables = _tables()
    result: list[dict[str, Any]] = []
    with _connect() as db:
        if "calendar_bookings" in tables:
            rows = db.execute(
                """SELECT b.*, c.full_name AS customer_name, c.phone_number AS customer_phone
                   FROM calendar_bookings b LEFT JOIN customers c ON c.id=b.customer_id
                   ORDER BY COALESCE(b.start_at,b.created_at) DESC LIMIT ?""", (limit,)
            ).fetchall()
            for raw in rows:
                row = dict(raw)
                try:
                    row["details"] = json.loads(row.get("details") or "{}")
                except (TypeError, json.JSONDecodeError):
                    row["details"] = {}
                row["source"] = "calendar"
                row["display_type"] = row.get("booking_type") or "reservation"
                row["domain"] = {"doctor": "healthcare", "dentist": "healthcare", "healthcare": "healthcare",
                                 "lawyer": "legal", "legal": "legal", "room": "hotel", "hotel": "hotel"}.get(
                                     str(row.get("booking_type", "")).lower(), row.get("booking_type"))
                row["is_appointment"] = str(row.get("booking_type", "")).lower() in {"healthcare", "legal", "service", "doctor", "dentist", "lawyer"}
                result.append(row)
        if "appointments" in tables:
            rows = db.execute(
                """SELECT a.*, c.full_name AS customer_name, c.phone_number AS customer_phone
                   FROM appointments a LEFT JOIN customers c ON c.id=a.customer_id
                   ORDER BY COALESCE(a.start_time,a.created_at) DESC LIMIT ?""", (limit,)
            ).fetchall()
            for raw in rows:
                row = dict(raw)
                row["source"] = "legacy_appointment"
                row["display_type"] = "legacy clinic appointment"
                row["booking_type"] = _infer_appointment_type(row.get("service_id"))
                row["resource_name"] = row.get("staff_id") or row.get("service_id") or "Clinic appointment"
                row["is_appointment"] = True
                result.append(row)
    result.sort(key=lambda x: str(x.get("start_at") or x.get("start_time") or x.get("created_at") or ""), reverse=True)
    return result[:limit]


def _infer_appointment_type(service_id: Any) -> str:
    value = str(service_id or "").lower()
    if "dent" in value or "tooth" in value or "oral" in value:
        return "dentist"
    if "law" in value or "legal" in value or "advoc" in value:
        return "lawyer"
    return "appointment"

@router.get("/customers")
async def customers(limit: int = 100):
    sb = _supabase()
    if sb is not None:
        return sb.table("customers").select("*").order("created_at", desc=True).limit(max(1, min(limit, 500))).execute().data or []
    if "customers" not in _tables():
        return []
    return _rows("SELECT * FROM customers ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 500)),))

@router.get("/calls")
async def calls(limit: int = 100):
    sb = _supabase()
    if sb is not None:
        call_rows = sb.table("calls").select("*").order("started_at", desc=True).limit(max(1, min(limit, 500))).execute().data or []
        cids = {str(r.get("customer_id")) for r in call_rows if r.get("customer_id")}
        customer_map = _sb_customer_map(sb, cids)
        for row in call_rows:
            c = customer_map.get(str(row.get("customer_id")), {})
            row["customer_name"] = c.get("full_name")
            row["customer_phone"] = c.get("phone_number")
        return call_rows
    tables = _tables()
    if "calls" not in tables:
        return []
    # Add a safe, additive summary column for existing databases. Existing rows/data stay intact.
    with _connect() as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(calls)")}
        if "summary" not in cols:
            db.execute("ALTER TABLE calls ADD COLUMN summary TEXT")
    if "customers" in tables:
        return _rows("SELECT calls.*, customers.full_name AS customer_name, customers.phone_number AS customer_phone FROM calls LEFT JOIN customers ON customers.id=calls.customer_id ORDER BY calls.started_at DESC LIMIT ?", (max(1, min(limit, 500)),))
    return _rows("SELECT * FROM calls ORDER BY started_at DESC LIMIT ?", (max(1, min(limit, 500)),))

@router.get("/calls/{call_id}/history")
async def call_history(call_id: str):
    sb = _supabase()
    if sb is not None:
        await asyncio.to_thread(audit_queue.flush, 3.0)
        return sb.table("chat_history").select("role,content,tool_name,tool_args,tool_result,created_at").eq("call_id", call_id).order("created_at").execute().data or []
    if "chat_history" not in _tables():
        return []
    return _rows("SELECT role, content, tool_name, tool_args, tool_result, created_at FROM chat_history WHERE call_id=? ORDER BY created_at", (call_id,))


@router.post("/calls/{call_id}/summary")
async def generate_call_summary(call_id: str, force: bool = False):
    """Return the saved summary, or create one from the transcript (force=true re-creates it)."""
    from app.call_summary import CallNotFound, NoTranscript, summarize_call
    try:
        return await summarize_call(call_id, force=force)
    except CallNotFound:
        raise HTTPException(status_code=404, detail="Call not found")
    except NoTranscript:
        raise HTTPException(status_code=422, detail="No transcript exists for this call")


@router.get("/analytics")
async def analytics():
    sb = _supabase()
    if sb is not None:
        call_rows = sb.table("calls").select("started_at").execute().data or []
        calendar_rows = sb.table("calendar_bookings").select("booking_type,status,created_at").execute().data or []

        def counts_by_day(rows: list[dict], field: str) -> list[dict]:
            totals: dict[str, int] = {}
            for row in rows:
                value = str(row.get(field) or "")[:10]
                if value: totals[value] = totals.get(value, 0) + 1
            return [{"day": day, "total": total} for day, total in sorted(totals.items(), reverse=True)[:14]][::-1]

        daily_calls = counts_by_day(call_rows, "started_at")
        daily_bookings = counts_by_day(calendar_rows, "created_at")
        by_type_counts: dict[str, int] = {}
        status_counts: dict[str, int] = {}
        for row in calendar_rows:
            kind = str(row.get("booking_type") or "unknown")
            status = str(row.get("status") or "unknown")
            by_type_counts[kind] = by_type_counts.get(kind, 0) + 1
            status_counts[status] = status_counts.get(status, 0) + 1
        return {
            "daily_calls": daily_calls,
            "daily_bookings": daily_bookings,
            "booking_types": [{"label": k, "total": v} for k, v in sorted(by_type_counts.items(), key=lambda x: x[1], reverse=True)],
            "booking_statuses": [{"label": k, "total": v} for k, v in sorted(status_counts.items())],
        }

    tables = _tables()
    with _connect() as db:
        daily_calls = []
        if "calls" in tables:
            daily_calls = [dict(r) for r in db.execute("SELECT substr(started_at,1,10) AS day, COUNT(*) AS total FROM calls GROUP BY substr(started_at,1,10) ORDER BY day DESC LIMIT 14").fetchall()]
        daily_bookings = []
        if "calendar_bookings" in tables:
            daily_bookings = [dict(r) for r in db.execute("SELECT substr(created_at,1,10) AS day, COUNT(*) AS total FROM calendar_bookings GROUP BY substr(created_at,1,10) ORDER BY day DESC LIMIT 14").fetchall()]
        by_type = []
        if "calendar_bookings" in tables:
            by_type = [dict(r) for r in db.execute("SELECT booking_type AS label, COUNT(*) AS total FROM calendar_bookings GROUP BY booking_type ORDER BY total DESC").fetchall()]
        statuses = []
        if "calendar_bookings" in tables:
            statuses = [dict(r) for r in db.execute("SELECT status AS label, COUNT(*) AS total FROM calendar_bookings GROUP BY status").fetchall()]
    return {"daily_calls": list(reversed(daily_calls)), "daily_bookings": list(reversed(daily_bookings)), "booking_types": by_type, "booking_statuses": statuses}


@router.get("/system")
async def system_status():
    import httpx
    db_path = _db_path()
    ollama = {"available": False, "models": []}
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            response = await client.get(settings.ollama_base_url.rstrip("/") + "/api/tags")
            response.raise_for_status()
            data = response.json()
            ollama = {"available": True, "models": [m.get("name", "") for m in data.get("models", [])]}
    except Exception:
        pass
    supabase_mode = settings.storage_backend.strip().lower() == "supabase"
    return {
        "database": {"path": "Supabase PostgreSQL" if supabase_mode else str(db_path),
                     "exists": True if supabase_mode else db_path.exists(),
                     "size_bytes": 0 if supabase_mode else (db_path.stat().st_size if db_path.exists() else 0),
                     "mode": "Supabase" if supabase_mode else "SQLite"},
        "integrations": {
            "openstreetmap": True,
            "flight_search": "disabled_no_paid_api",
            "calendar_mode": "Simulated only",
        },
        "ollama": ollama,
        "llm": {"model": settings.llm_model, "temperature": settings.llm_temperature, "max_tokens": settings.llm_max_tokens},
        "speech": {"stt_model": settings.stt_model_size, "stt_device": settings.stt_device, "tts_engine": settings.tts_engine, "piper_model_exists": Path(settings.piper_model_path).exists() if settings.tts_engine == "piper" else None},
        "environment": settings.app_env,
    }


_KB_FILES = {"company_info": "company_info.json", "services": "services.json", "staff": "staff.json", "policies_faq": "policies_faq.json"}

def _kb_dir() -> Path:
    path = Path(settings.kb_dir)
    return path if path.is_absolute() else Path.cwd() / path

@router.get("/knowledge")
async def get_knowledge():
    result = {}
    for key, filename in _KB_FILES.items():
        path = _kb_dir() / filename
        try:
            result[key] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except json.JSONDecodeError:
            result[key] = {"_error": "Invalid JSON", "_raw": path.read_text(encoding="utf-8")}
    return result

class KnowledgeUpdate(BaseModel):
    content: dict[str, Any]

@router.put("/knowledge/{key}")
async def update_knowledge(key: str, req: KnowledgeUpdate):
    if key not in _KB_FILES:
        raise HTTPException(status_code=404, detail="Unknown knowledge-base section")
    path = _kb_dir() / _KB_FILES[key]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(req.content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"saved": True, "section": key, "path": str(path)}

async def _get_single_booking_enriched(booking_id: str) -> dict[str, Any] | None:
    from app.booking_calendar import calendar_service
    sb = _supabase()
    row = calendar_service.get_booking(booking_id)
    if row:
        if sb is not None:
            cmap = _sb_customer_map(sb, {str(row.get("customer_id") or "")})
            return _enrich_calendar_row(row, cmap)
        cmap = {}
        if row.get("customer_id") and "customers" in _tables():
            crows = _rows("SELECT id, full_name, phone_number FROM customers WHERE id=?", (row["customer_id"],))
            if crows:
                cmap[str(row["customer_id"])] = crows[0]
        return _enrich_calendar_row(row, cmap)
    # Fallback to legacy appointments
    rows = [r for r in await bookings(500) if str(r.get("id")) == booking_id]
    return rows[0] if rows else None


@router.get("/bookings/{booking_id}")
async def get_booking(booking_id: str):
    row = await _get_single_booking_enriched(booking_id)
    if not row:
        raise HTTPException(status_code=404, detail="Booking not found")
    return row


@router.put("/bookings/{booking_id}")
async def update_booking(booking_id: str, req: BookingUpdateRequest):
    from app.booking_calendar import calendar_service
    result = calendar_service.update_booking(booking_id, date=req.date, time=req.time, end_date=req.end_date)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@router.patch("/bookings/{booking_id}/status")
async def update_booking_status(booking_id: str, req: BookingStatusRequest):
    from app.booking_calendar import calendar_service
    result = calendar_service.set_booking_status(booking_id, req.status)
    if result.get("error"):
        code = 404 if "not found" in result["error"].lower() else 400
        raise HTTPException(status_code=code, detail=result["error"])
    return result


@router.post("/bookings/{booking_id}/cancel")
async def cancel_booking(booking_id: str):
    from app.booking_calendar import calendar_service
    result = calendar_service.cancel_booking(booking_id)
    if not result:
        raise HTTPException(status_code=404, detail="Booking not found")
    return result


@router.get("/customers/{customer_id}")
async def customer_detail(customer_id: str):
    sb = _supabase()
    if sb is not None:
        customer_rows = sb.table("customers").select("*").eq("id", customer_id).limit(1).execute().data or []
        if not customer_rows:
            raise HTTPException(status_code=404, detail="Customer not found")
        bookings = sb.table("calendar_bookings").select("*").eq("customer_id", customer_id).order("created_at", desc=True).execute().data or []
        legacy = sb.table("appointments").select("*").eq("customer_id", customer_id).order("created_at", desc=True).execute().data or []
        calls_data = sb.table("calls").select("*").eq("customer_id", customer_id).order("started_at", desc=True).execute().data or []
        return {"customer": customer_rows[0], "bookings": list(bookings) + list(legacy), "calls": calls_data}

    tables = _tables()
    with _connect() as db:
        customer = db.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone() if "customers" in tables else None
        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")
        bookings = []
        calls_data = []
        if "calendar_bookings" in tables:
            bookings.extend([dict(r) for r in db.execute("SELECT * FROM calendar_bookings WHERE customer_id=? ORDER BY created_at DESC", (customer_id,)).fetchall()])
        if "appointments" in tables:
            bookings.extend([dict(r) for r in db.execute("SELECT * FROM appointments WHERE customer_id=? ORDER BY created_at DESC", (customer_id,)).fetchall()])
        if "calls" in tables:
            calls_data = [dict(r) for r in db.execute("SELECT * FROM calls WHERE customer_id=? ORDER BY started_at DESC", (customer_id,)).fetchall()]
    return {"customer": dict(customer), "bookings": bookings, "calls": calls_data}


# ---------------------------------------------------------------------------
# Free calendar service: standard .ics files (works with Apple/Google/Outlook calendars)
# ---------------------------------------------------------------------------
def _ics_response(rows: list[dict], filename: str) -> Response:
    return Response(content=build_ics(rows), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/calendar.ics")
async def calendar_feed():
    """Every saved booking as one calendar file (also usable as a subscription URL)."""
    return _ics_response(await bookings(500), "riley-calendar.ics")


@router.get("/bookings/{booking_id}/ics")
async def booking_ics(booking_id: str):
    row = await _get_single_booking_enriched(booking_id)
    if not row:
        raise HTTPException(status_code=404, detail="Booking not found")
    return _ics_response([row], "riley-booking.ics")


@router.get("/bookings/{booking_id}/record")
async def booking_record(booking_id: str):
    """Everything saved for one booking: the calendar entry, its summary, the call summary and the transcript."""
    from app.call_summary import get_call_summary
    from app.ics import google_calendar_url
    row = await _get_single_booking_enriched(booking_id)
    if not row:
        raise HTTPException(status_code=404, detail="Booking not found")
    details = row.get("details")
    if isinstance(details, str):
        try: details = json.loads(details)
        except ValueError: details = {}
    call_id = row.get("call_id")
    return {
        "booking": row, "call_id": call_id,
        "booking_summary": (details or {}).get("call_summary"),
        "call_summary": get_call_summary(str(call_id)) if call_id else None,
        "transcript": await call_history(str(call_id)) if call_id else [],
        "calendar": {"ics_url": f"/api/bookings/{booking_id}/ics", "google_calendar_url": google_calendar_url(row)},
    }


# ---------------------------------------------------------------------------
# Self-check: finds missing tables/columns (e.g. "customers.session_key does not exist")
# ---------------------------------------------------------------------------
_EXPECTED_COLUMNS = {
    "customers": ["id", "phone_number", "session_key", "first_name", "last_name", "full_name", "created_at"],
    "calls": ["id", "customer_id", "call_sid", "status", "started_at", "summary"],
    "chat_history": ["id", "call_id", "customer_id", "role", "content", "tool_name", "tool_args", "tool_result", "created_at"],
    "calendar_bookings": ["id", "booking_type", "resource_id", "customer_id", "call_id", "start_at", "end_at", "details", "status", "created_at"],
    "provider_searches": ["id", "category", "data_source", "result_count", "results", "created_at"],
    "csv_providers": ["id", "category", "name", "pincode", "rating"],
}
_COLUMN_FIX = {
    ("customers", "session_key"): "alter table public.customers add column if not exists session_key text;\ncreate unique index if not exists customers_session_key_key on public.customers(session_key);",
    ("customers", "first_name"): "alter table public.customers add column if not exists first_name text;",
    ("customers", "last_name"): "alter table public.customers add column if not exists last_name text;",
    ("calls", "summary"): "alter table public.calls add column if not exists summary text;",
}
_RELOAD = "notify pgrst, 'reload schema';"


@router.get("/diagnostics")
async def diagnostics():
    checks: list[dict] = []
    sb = _supabase()
    if sb is not None:
        for table, columns in _EXPECTED_COLUMNS.items():
            try:
                sb.table(table).select(",".join(columns)).limit(1).execute()
                checks.append({"name": f"Table {table}", "ok": True, "detail": "all expected columns exist"})
            except Exception as exc:
                text = str(exc)
                missing = None
                for col in columns:
                    if f"{table}.{col}" in text or f"column {col}" in text:
                        missing = col
                        break
                fix = _COLUMN_FIX.get((table, missing)) if missing else None
                checks.append({
                    "name": f"Table {table}", "ok": False,
                    "detail": (f"column '{missing}' is missing" if missing else
                               ("table does not exist" if "does not exist" in text or "PGRST205" in text else text[:160])),
                    "fix": ((fix + "\n" if fix else "") + "-- Run supabase/migrations/20261121_full_schema_sync.sql in Supabase SQL Editor\n" + _RELOAD),
                })
        try:
            sb.rpc("create_demo_calendar_booking", {
                "p_id": "00000000-0000-0000-0000-000000000000", "p_booking_type": "healthcare", "p_resource_id": "__diagnostic__",
                "p_customer_id": "00000000-0000-0000-0000-000000000000", "p_call_id": "00000000-0000-0000-0000-000000000000",
                "p_start_at": "2000-01-01T00:00:00Z", "p_end_at": "2000-01-01T00:30:00Z", "p_details": {}, "p_capacity": 1}).execute()
            checks.append({"name": "Booking function & domains", "ok": True, "detail": "create_demo_calendar_booking accepts unified domains"})
        except Exception as exc:
            text = str(exc)
            missing_fn = "PGRST202" in text or "Could not find the function" in text
            legacy_check = "calendar_bookings_booking_type_check" in text or "23514" in text
            if missing_fn:
                checks.append({"name": "Booking function & domains", "ok": False,
                               "detail": "function create_demo_calendar_booking is missing",
                               "fix": "Run supabase/migrations/20261121_full_schema_sync.sql in Supabase SQL Editor, then:\n" + _RELOAD})
            elif legacy_check:
                checks.append({"name": "Booking function & domains", "ok": False,
                               "detail": "legacy check constraint detected (bookings still save via compatibility mapping; run migration to upgrade)",
                               "fix": "Run supabase/migrations/20261121_full_schema_sync.sql in Supabase SQL Editor, then:\n" + _RELOAD})
            else:
                checks.append({"name": "Booking function & domains", "ok": True, "detail": "create_demo_calendar_booking exists and accepts unified domains"})
        backend = "Supabase"
    else:
        tables = _tables()
        for table in _EXPECTED_COLUMNS:
            ok = table in tables
            checks.append({"name": f"Table {table}", "ok": ok,
                           "detail": "found" if ok else "will be created automatically on first use"})
        backend = "SQLite"
    return {"backend": backend, "ok": all(c["ok"] for c in checks), "checks": checks}

