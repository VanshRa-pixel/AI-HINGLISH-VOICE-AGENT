"""End-to-end tests for Riley's booking persistence, calendar synchronization, and error handling."""
from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path
import pytest

from app.booking_flow import extract_dates, extract_time, is_booking_lookup_intent, is_yes, is_no


def _setup_sqlite(tmp_path, monkeypatch):
    import app.booking_calendar as bc
    import app.db.supabase_client as sc
    import app.llm.tools as tools
    from app.config import settings

    db_file = str(Path(tmp_path) / "e2e.sqlite3")
    monkeypatch.setattr(settings, "storage_backend", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", db_file)
    sqlite_repo = sc.SQLiteRepo(db_file)
    monkeypatch.setattr(sc, "repo", sqlite_repo)
    monkeypatch.setattr(tools, "repo", sqlite_repo)
    monkeypatch.setattr(bc.calendar_service, "path", Path(db_file))
    bc.calendar_service.__init__()
    bc.CATALOG.clear()
    return sqlite_repo, bc.calendar_service, db_file


def test_natural_date_and_time_parsing():
    ref = dt.date(2026, 11, 21)
    assert extract_dates("tommorw 9am and day after tommorow 10pm", ref) == [
        dt.date(2026, 11, 22), dt.date(2026, 11, 23)
    ]
    assert extract_dates("check in 25 November and checkout 27 November", ref) == [
        dt.date(2026, 11, 25), dt.date(2026, 11, 27)
    ]
    assert extract_dates("tomorrow for 3 nights", ref) == [
        dt.date(2026, 11, 22), dt.date(2026, 11, 25)
    ]
    assert extract_dates("2026-12-05", ref) == [dt.date(2026, 12, 5)]
    assert extract_time("tomorrow at 9am") == "09:00"
    assert extract_time("11:30 am") == "11:30"
    assert extract_time("3 pm") == "15:00"
    assert extract_time("16:30") == "16:30"
    assert extract_time("6 in the evening") == "18:00"
    assert is_yes("yes proceed") and is_yes("confirm") and not is_yes("yes but change to 3pm")
    assert is_no("no thanks") and is_no("cancel")
    assert is_booking_lookup_intent("Is my booking confirmed for my hotel")
    assert is_booking_lookup_intent("check my bookings")


def test_full_hotel_booking_lifecycle_persists_survives_restart_reschedules_and_cancels(tmp_path, monkeypatch):
    import api.web as web
    from app.booking_calendar import LocalCalendarService

    sqlite_repo, cal, db_file = _setup_sqlite(tmp_path, monkeypatch)
    session = web.WebChatSession("web-hotel-e2e")
    monkeypatch.setattr(session, "_refresh_call_summary", lambda: asyncio.sleep(0))

    async def flow():
        assert "guests" in (await session.send("Find a hotel")).lower()
        assert "pin" in (await session.send("4")).lower()
        assert "rating" in (await session.send("110059")).lower()
        listing = await session.send("4")
        assert "which hotel would you like" in listing.lower()
        chosen_name = session.hotel_options[0]["name"]
        assert "check-in" in (await session.send("I choose " + chosen_name)).lower()
        # Realistic user phrasing with typos from real transcripts
        assert "full name" in (await session.send("tommorw 9am and day after tommorow 10pm")).lower()
        assert "10-digit" in (await session.send("Vansh Rajput")).lower()
        readback = await session.send("9891169766")
        assert "9, 8, 9, 1, 1, 6, 9, 7, 6, 6" in readback
        confirm_prompt = await session.send("yes correct")
        assert chosen_name in confirm_prompt and "should i save this booking" in confirm_prompt.lower()
        saved_reply = await session.send("yes")
        assert "saved to riley's calendar" in saved_reply.lower()
        card = next(c for c in session.cards if c["type"] == "booking")
        assert card["calendar_saved"] is True
        booking_id = card["booking_id"]

        # Verify persisted in DB + returned by /api/bookings + /api/bookings/{id}/record
        all_rows = await web.bookings(100)
        assert any(r["id"] == booking_id and r["customer_name"] == "Vansh Rajput" and r["customer_phone"] == "9891169766" for r in all_rows)
        rec = await web.booking_record(booking_id)
        assert rec["booking"]["id"] == booking_id
        assert rec["booking_summary"] and chosen_name in rec["booking_summary"]
        assert len(rec["transcript"]) >= 10

        # Simulate backend restart: fresh LocalCalendarService instance reading same SQLite DB
        restarted_cal = LocalCalendarService.__new__(LocalCalendarService)
        restarted_cal.path = Path(db_file)
        restarted_cal.__init__()
        persisted = restarted_cal.get_booking(booking_id)
        assert persisted is not None and persisted["status"] == "demo_confirmed"

        # Reschedule hotel stay
        new_in = (dt.date.today() + dt.timedelta(days=10)).isoformat()
        new_out = (dt.date.today() + dt.timedelta(days=12)).isoformat()
        updated = await web.update_booking(booking_id, web.BookingUpdateRequest(date=new_in, end_date=new_out))
        assert updated["start_at"].startswith(new_in) and updated["end_at"].startswith(new_out)

        # Cancel & restore status
        cancelled = await web.cancel_booking(booking_id)
        assert cancelled["status"] == "cancelled"
        restored = await web.update_booking_status(booking_id, web.BookingStatusRequest(status="demo_confirmed"))
        assert restored["status"] == "demo_confirmed"

        # Booking lookup intent checks real DB instead of looping into hotel search
        lookup = await session.send("Is my booking confirmed for my hotel?")
        assert chosen_name in lookup and "guests" not in lookup.lower()

    asyncio.run(flow())


def test_customer_profile_merge_preserves_existing_calendar_bookings(tmp_path, monkeypatch):
    sqlite_repo, cal, _ = _setup_sqlite(tmp_path, monkeypatch)
    from app.booking_calendar import register_real_resource

    existing = sqlite_repo.get_or_create_customer("9876543210", full_name="Existing User")
    temp = sqlite_repo.get_or_create_customer("web-temp-merge")
    call = sqlite_repo.start_call(temp["id"], "call-merge-1")
    register_real_resource({"id": "osm:node:merge1", "type": "doctor", "name": "Merge Clinic", "duration_minutes": 30, "capacity": 1})
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    created = cal.create("healthcare", "osm:node:merge1", day, "10:00", "", "checkup", temp["id"], call["id"])
    assert created["status"] == "demo_confirmed"

    merged_id = sqlite_repo.update_customer_profile(temp["id"], "Existing", "User", "9876543210")
    assert merged_id == existing["id"]
    booking = cal.get_booking(created["booking_id"])
    assert booking is not None
    assert booking["customer_id"] == existing["id"]


def test_supabase_legacy_booking_type_check_constraint_retries_cleanly(monkeypatch):
    from app.booking_calendar import LocalCalendarService, CATALOG, register_real_resource

    calls = []

    class FakeResp:
        def __init__(self, data):
            self.data = data

    class FakeRPC:
        def __init__(self, payload):
            self.payload = payload
        def execute(self):
            calls.append(self.payload["p_booking_type"])
            if self.payload["p_booking_type"] == "hotel":
                raise RuntimeError('Error 23514: violates check constraint "calendar_bookings_booking_type_check"')
            return FakeResp([{"id": self.payload["p_id"], "status": "demo_confirmed"}])

    class FakeSupabase:
        def rpc(self, _name, payload):
            return FakeRPC(payload)

    service = LocalCalendarService.__new__(LocalCalendarService)
    service.supabase = FakeSupabase()
    monkeypatch.setattr(service, "availability", lambda *_a, **_k: {"available": True})
    CATALOG.clear()
    register_real_resource({"id": "csvhotel:legacy1", "type": "hotel", "name": "Legacy Constraint Hotel", "capacity": 1, "duration_minutes": 1440})
    d1 = (dt.date.today() + dt.timedelta(days=4)).isoformat()
    d2 = (dt.date.today() + dt.timedelta(days=5)).isoformat()
    result = service.create("hotel", "csvhotel:legacy1", d1, "", d2, "2 guests", "cust-1", "call-1")
    assert result["status"] == "demo_confirmed"
    assert calls == ["hotel", "room"]


def test_hallucination_guard_blocks_fake_llm_booking_confirmation(tmp_path, monkeypatch):
    import api.web as web
    import app.llm.llm_engine as eng

    _setup_sqlite(tmp_path, monkeypatch)
    session = web.WebChatSession("web-hallucination-guard")
    session.intake_stage = "ready"
    session.conversation = [{"role": "system", "content": "sys"}]

    async def fake_hallucinating_llm(*_a, **_k):
        yield "Your hotel reservation has been saved to your calendar!"

    monkeypatch.setattr(eng.llm_engine, "generate_reply", fake_hallucinating_llm)
    reply = asyncio.run(session.send("book it"))
    assert "haven't saved anything" in reply.lower()


def test_deterministic_doctor_osm_flow_never_hallucinates_and_saves_booking(tmp_path, monkeypatch):
    import api.web as web
    import app.llm.llm_engine as eng
    import app.llm.tools as tools

    _sqlite_repo, cal, _db_file = _setup_sqlite(tmp_path, monkeypatch)

    async def fail_if_llm_used(*_a, **_k):
        raise AssertionError("Doctor OSM discovery & booking must not rely on 3B LLM")
        yield ""
    monkeypatch.setattr(eng.llm_engine, "generate_reply", fail_if_llm_used)

    def fake_osm_search(category, postal_code, query="", locality=""):
        assert category == "doctor" and postal_code == "110059" and locality == "Uttam Nagar"
        return {
            "booking_type": "healthcare", "domain": "healthcare", "provider_type": "doctor",
            "category": "doctor", "search_area": "Uttam Nagar, 110059",
            "data_source": "OpenStreetMap", "count": 2,
            "results": [
                {"id": "osm:node:9001", "name": "Dr. Atul Anand", "booking_type": "healthcare",
                 "domain": "healthcare", "provider_type": "doctor", "type": "doctor",
                 "address": "Uttam Nagar, 110059, Delhi", "distance_km": 1.84, "data_source": "OpenStreetMap"},
                {"id": "osm:node:9002", "name": "Dr. Lalit Duggal", "booking_type": "healthcare",
                 "domain": "healthcare", "provider_type": "doctor", "type": "doctor",
                 "address": "Janakpuri, 110058, Delhi", "distance_km": 2.16, "data_source": "OpenStreetMap"},
            ],
        }
    monkeypatch.setattr(tools, "search_real_local_providers", fake_osm_search)

    session = web.WebChatSession("web-doctor-e2e")
    monkeypatch.setattr(session, "_refresh_call_summary", lambda: asyncio.sleep(0))

    async def flow():
        # Medicine/pharmacy stays strictly out of scope
        med = await session.send("Find a pharmacy near me")
        assert "out of scope" in med.lower()
        assert "pin" in (await session.send("Find a doctor near me")).lower()
        assert "locality" in (await session.send("110059")).lower()
        assert "medical specialty" in (await session.send("Uttam Nagar")).lower()
        listing = await session.send("general physician")
        assert "Dr. Atul Anand" in listing and "1.84 km away" in listing
        assert "http" not in listing and "**" not in listing  # no raw URLs or markdown spoken aloud
        assert session.cards and session.cards[0]["items"][0]["name"] == "Dr. Atul Anand"
        assert "date and time" in (await session.send("1")).lower()
        assert "full name" in (await session.send("tomorrow at 10:30 am")).lower()
        assert "10-digit" in (await session.send("Riya Verma")).lower()
        assert "is that correct" in (await session.send("9876543211")).lower()
        assert "Dr. Atul Anand" in (await session.send("yes"))
        final = await session.send("yes")
        assert "saved to riley's calendar" in final.lower()
        card = next(c for c in session.cards if c["type"] == "booking")
        row = cal.get_booking(card["booking_id"])
        assert row is not None and row["status"] == "demo_confirmed"
        assert row["details"]["resource_name"] == "Dr. Atul Anand"
        assert row["details"]["provider_type"] == "doctor"
        assert "10:30" in row["start_at"]

    asyncio.run(flow())

