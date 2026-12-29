"""Automated verification of Riley's 4 publishable research innovations & speedups:
  1. Speculative Hedged Geo-Racing + Mirror Circuit Breaker + Transparent MCPR Ranking
  2. One-Shot Multi-Slot Hinglish / Indian Code-Switched NLU & Fast-Track Intake
  3. Context- & Friction-Adaptive Paraverbal Controller (CF-APC) & Cognitive-Load Mitigation
  4. Non-Blocking Async Audit Queue & Real-Time Research Telemetry Export
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from pathlib import Path
from unittest.mock import patch

import pytest


def _setup_isolated_sqlite(tmp_path: Path, monkeypatch):
    import app.booking_calendar as bc
    import app.db.supabase_client as sc
    import app.llm.tools as tools
    from app.config import settings

    db_file = str(tmp_path / "research_suite.sqlite3")
    monkeypatch.setattr(settings, "storage_backend", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", db_file)
    sqlite_repo = sc.SQLiteRepo(db_file)
    monkeypatch.setattr(sc, "repo", sqlite_repo)
    monkeypatch.setattr(tools, "repo", sqlite_repo)
    monkeypatch.setattr(bc.calendar_service, "path", Path(db_file))
    bc.calendar_service.__init__()
    bc.CATALOG.clear()
    return sqlite_repo, bc.calendar_service, db_file


# ---------------------------------------------------------------------------
# 1. Speculative Hedged Geo-Racing, Mirror Circuit Breaker, & MCPR Ranking
# ---------------------------------------------------------------------------

def test_hedged_race_beats_stalled_overpass_and_caches_winner(monkeypatch):
    import app.provider_search as ps

    ps._overpass_cache.clear()
    ps._mirror_health.clear()
    monkeypatch.setattr(ps, "HEDGE_DELAY_SECONDS", 0.08)

    def slow_overpass(query, **_kwargs):
        time.sleep(0.5)
        return {"elements": []}, "2026-01-01T00:00:00Z", False

    def fast_nominatim(lat, lon, radius, cat):
        return (
            {"elements": [{"type": "node", "id": 123, "lat": lat, "lon": lon, "tags": {"name": "Fast Clinic", "amenity": "clinic"}}]},
            "2026-01-01T00:00:00Z",
        )

    monkeypatch.setattr(ps, "_overpass_search", slow_overpass)
    monkeypatch.setattr(ps, "_nominatim_poi_fallback", fast_nominatim)

    t0 = time.perf_counter()
    payload, _fetched, cache_hit, strategy = ps._hedged_osm_fetch(
        "[out:json];node(1);", 28.62, 77.06, 10000, "doctor", lenient=True
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert strategy == "hedged_nominatim_race"
    assert cache_hit is False
    assert payload["elements"][0]["tags"]["name"] == "Fast Clinic"
    assert elapsed_ms < 350.0  # beat the 500ms slow Overpass via hedged Nominatim

    # Second call with same query must hit cache immediately in < 5 ms
    t1 = time.perf_counter()
    payload2, _, cache_hit2, strategy2 = ps._hedged_osm_fetch(
        "[out:json];node(1);", 28.62, 77.06, 10000, "doctor", lenient=True
    )
    assert cache_hit2 is True
    assert strategy2 == "cache_hit"
    assert (time.perf_counter() - t1) * 1000.0 < 20.0
    assert payload2["elements"][0]["tags"]["name"] == "Fast Clinic"


def test_circuit_breaker_bypasses_open_mirrors_directly_to_nominatim(monkeypatch):
    import app.provider_search as ps

    ps._overpass_cache.clear()
    ps._mirror_health.clear()
    for url in ps.OVERPASS_URLS:
        ps._record_mirror_result(url, ok=False, latency_ms=6000.0)

    health = ps.get_geo_mirror_health()
    assert all(info["circuit_open"] for info in health.values())

    def fail_if_overpass_called(*_a, **_k):
        raise AssertionError("Overpass should be bypassed when all mirror circuits are open")

    monkeypatch.setattr(ps, "_overpass_search", fail_if_overpass_called)
    monkeypatch.setattr(
        ps,
        "_nominatim_poi_fallback",
        lambda lat, lon, r, c: (
            {"elements": [{"type": "node", "id": 77, "lat": lat, "lon": lon, "tags": {"name": "Bypass Doctor"}}]},
            "2026-01-01T00:00:00Z",
        ),
    )

    payload, _, cache_hit, strategy = ps._hedged_osm_fetch(
        "[out:json];node(2);", 28.62, 77.06, 10000, "doctor", lenient=True
    )
    assert strategy == "circuit_breaker_nominatim"
    assert cache_hit is False
    assert payload["elements"][0]["tags"]["name"] == "Bypass Doctor"
    ps._mirror_health.clear()


def test_mcpr_ranking_transparent_and_never_fabricates():
    from app.ranking import score_csv_provider, score_osm_provider

    near_rich = score_osm_provider(
        {"distance_km": 0.9, "address": "Uttam Nagar", "phone": "+91112233", "opening_hours": "9-6", "specialty": "cardiology", "requested_specialty_verified_in_listing": True},
        has_query=True,
    )
    far_sparse = score_osm_provider({"distance_km": 8.5, "address": "Far Area"}, has_query=True)

    assert near_rich["ranking_score"] > far_sparse["ranking_score"]
    assert near_rich["ranking_breakdown"]["rating_verified"] is False  # never pretends OSM has ratings
    assert 0.0 <= far_sparse["ranking_score"] <= 1.0

    csv_hi = score_csv_provider({"rating": 4.9})
    csv_lo = score_csv_provider({"rating": 3.2})
    csv_none = score_csv_provider({})
    assert csv_hi["ranking_score"] > csv_lo["ranking_score"] > csv_none["ranking_score"]
    assert csv_hi["ranking_breakdown"]["rating_verified"] is True
    assert csv_none["ranking_breakdown"]["rating_verified"] is False


# ---------------------------------------------------------------------------
# 2. One-Shot Multi-Slot Hinglish / Indian Code-Switched NLU & Fast-Track
# ---------------------------------------------------------------------------

def test_hinglish_multislot_extraction_dates_times_digits_and_safety():
    from app.booking_flow import extract_dates, extract_time, is_yes, is_no
    from app.hinglish_nlu import extract_multislot_intent
    from app.utils.validation import normalize_indian_mobile

    ref = dt.date(2026, 11, 20)
    res = extract_multislot_intent("110059 mein 3 logon ke liye 4 star hotel kal se parso tak", ref)
    assert res["language_mode"] in {"hinglish", "hindi_romanized"}
    assert res["task_type"] == "room"
    assert res["postal_code"] == "110059"
    assert res["guest_count"] == 3
    assert res["rating_preference"] == 4.0
    assert res["dates"] == ["2026-11-21", "2026-11-22"]
    assert len(res["slots_extracted"]) >= 5

    # Hindi times & dates
    assert extract_dates("parso", ref) == [dt.date(2026, 11, 22)]
    assert extract_time("subah saade 10 baje") == "10:30"
    assert extract_time("shaam 5 baje") == "17:00"
    assert is_yes("haanji theek hai") is True
    assert is_no("nahi galat hai") is True

    # Hindi spoken mobile digits
    phone, err, count = normalize_indian_mobile("nau aath saat chhe paanch chaar teen do ek shunya")
    assert err is None and phone == "9876543210" and count == 10

    # Hindi medicine/pharmacy out-of-scope safety guard
    med = extract_multislot_intent("mujhe bukhar ki dawai chahiye medical store se", ref)
    assert med["medicine_blocked"] is True


def test_hinglish_oneshot_hotel_fast_track_saves_turns_and_persists(tmp_path, monkeypatch):
    import api.web as web

    _repo, cal, _db = _setup_isolated_sqlite(tmp_path, monkeypatch)
    session = web.WebChatSession("hinglish-hotel-e2e")
    monkeypatch.setattr(session, "_refresh_call_summary", lambda: asyncio.sleep(0))

    async def flow():
        # Turn 1 supplies domain + PIN + guests + rating + check-in/out dates all at once!
        listing = await session.send("110059 mein 2 logon ke liye 4 star hotel kal se parso tak")
        assert session.intake_stage == "hotel_select"
        assert session.guest_count == 2
        assert session.postal_code == "110059"
        assert session.rating_preference == 4.0
        assert session.last_turn_telemetry["fast_track_turns_saved"] >= 3
        assert session.last_turn_telemetry["language_mode"] in {"hinglish", "hindi_romanized"}
        assert session.cards and session.cards[0]["items"][0].get("ranking_score") is not None

        # Turn 2: select option #1 -> skips date prompt because kal..parso already extracted!
        after_pick = await session.send("1")
        assert "full name" in after_pick.lower()
        assert session.booking_stage == "name"

        # Turns 3-6: name -> Hindi spoken phone -> confirm phone -> confirm booking
        assert "10-digit" in (await session.send("Vansh Rajput")).lower()
        readback = await session.send("9891169766")
        assert "9, 8, 9, 1, 1, 6, 9, 7, 6, 6" in readback
        assert session.last_voice_profile["mode"] == "verification_slow"
        assert session.last_voice_profile["speech_rate"] <= 0.86

        confirm = await session.send("haanji")
        assert "should i save this booking" in confirm.lower()
        assert session.last_voice_profile["mode"] == "confirmation_clear"

        saved = await session.send("pakka")
        assert "saved to riley's calendar" in saved.lower()
        card = next(c for c in session.cards if c["type"] == "booking")
        assert cal.get_booking(card["booking_id"])["status"] == "demo_confirmed"

    asyncio.run(flow())


def test_hinglish_oneshot_dentist_and_doctor_fast_track(tmp_path, monkeypatch):
    import api.web as web
    import app.llm.tools as tools

    _setup_isolated_sqlite(tmp_path, monkeypatch)

    # A) Dentist CSV fast-track in one utterance
    s_den = web.WebChatSession("hinglish-dentist-e2e")
    monkeypatch.setattr(s_den, "_refresh_call_summary", lambda: asyncio.sleep(0))

    async def flow_dentist():
        listing = await s_den.send("110001 mein 4.5 star dentist kal subah 11 baje")
        assert s_den.intake_stage == "dentist_select"
        assert s_den.dentist_options
        after_pick = await s_den.send("1")
        assert "full name" in after_pick.lower()  # skipped date/time prompt!
    asyncio.run(flow_dentist())

    # B) Doctor OSM fast-track in one utterance (PIN + locality + specialty)
    monkeypatch.setattr(
        tools,
        "search_real_local_providers",
        lambda category, postal_code, query="", locality="": {
            "booking_type": "healthcare", "domain": "healthcare", "provider_type": "doctor",
            "category": category, "search_area": f"{locality}, {postal_code}",
            "data_source": "OpenStreetMap", "retrieval_strategy": "hedged_nominatim_race",
            "retrieval_latency_ms": 142.5, "count": 2,
            "results": [
                {"id": "osm:node:801", "name": "Heart Care Clinic", "address": "Uttam Nagar",
                 "distance_km": 1.2, "ranking_score": 0.87, "booking_type": "healthcare",
                 "provider_type": "doctor", "type": "doctor"},
                {"id": "osm:node:802", "name": "Metro Cardio Centre", "address": "Janakpuri",
                 "distance_km": 2.4, "ranking_score": 0.72, "booking_type": "healthcare",
                 "provider_type": "doctor", "type": "doctor"},
            ],
        },
    )
    s_doc = web.WebChatSession("hinglish-doctor-e2e")
    monkeypatch.setattr(s_doc, "_refresh_call_summary", lambda: asyncio.sleep(0))

    async def flow_doctor():
        listing = await s_doc.send("Find a cardiologist in Uttam Nagar 110059 tomorrow at 10:30 am")
        assert s_doc.intake_stage == "provider_select"
        assert "Heart Care Clinic" in listing
        after_pick = await s_doc.send("1")
        assert "full name" in after_pick.lower()
    asyncio.run(flow_doctor())


# ---------------------------------------------------------------------------
# 3. CF-APC Adaptive Prosody & Cognitive-Load Reduction
# ---------------------------------------------------------------------------

def test_cfapc_friction_adaptation_and_cognitive_load_reduction():
    from app.prosody_controller import FrictionTracker, build_spoken_text, compute_voice_profile

    ft = FrictionTracker()
    assert ft.cfi == 0.0
    ft.record("invalid_input")
    ft.record("barge_in")
    assert ft.cfi >= 0.35

    prof_repair = compute_voice_profile(
        intake_stage="pin", booking_stage=None, task_type="room", cfi=ft.cfi, has_provider_cards=True
    )
    assert prof_repair["mode"] == "friction_repair"
    assert prof_repair["speech_rate"] < 0.92
    assert prof_repair["spoken_max_items"] == 2

    # Smooth progress recovers CFI exponentially
    for _ in range(5):
        ft.record("smooth_progress")
    assert ft.cfi < 0.15

    # Listing condensation trims spoken word count while keeping full chat cards
    items = [
        {"name": f"Hotel Example {i}", "rating": 4.5, "price": 2500 + i * 200, "location": "Uttam Nagar, New Delhi"}
        for i in range(1, 7)
    ]
    long_reply = "I found 6 hotels in PIN 110059. " + " ".join(
        f"{i}. Hotel Example {i}, rated 4.5 out of 5, located in Uttam Nagar New Delhi, sample estimate rupees {2500 + i * 200} per night, Deluxe Room."
        for i in range(1, 7)
    ) + " Which hotel would you like?"
    prof_list = compute_voice_profile(
        intake_stage="hotel_select", booking_stage=None, task_type="room", cfi=0.0, has_provider_cards=True
    )
    spoken, stats = build_spoken_text(
        long_reply,
        cards=[{"type": "providers", "total": 6, "items": items}],
        voice_profile=prof_list,
    )
    assert prof_list["mode"] == "concise_listing"
    assert "Hotel Example 1" in spoken and "Hotel Example 3" in spoken
    assert "Hotel Example 6" not in spoken  # capped to top 3 for audio channel
    assert stats["cognitive_load_reduction_pct"] > 30.0


# ---------------------------------------------------------------------------
# 4. Async Audit Queue & Research Telemetry Endpoints
# ---------------------------------------------------------------------------

def test_async_audit_queue_and_telemetry_endpoints(tmp_path, monkeypatch):
    import api.web as web
    from app.db.async_logger import BackgroundWriteQueue

    _setup_isolated_sqlite(tmp_path, monkeypatch)

    # Async queue executes off the calling thread and flushes cleanly
    q = BackgroundWriteQueue()
    recorded = []
    q.submit(lambda: (time.sleep(0.03), recorded.append("ok")), label="test_write")
    assert len(recorded) == 0  # did not block caller
    q.flush(timeout=2.0)
    assert recorded == ["ok"]
    assert q.stats()["completed"] >= 1

    async def api_checks():
        sess = await web.start_session(web.StartSessionRequest())
        sid = sess["session_id"]
        assert sess.get("voice_profile") is not None

        chat_res = await web.chat(web.ChatRequest(session_id=sid, message="110059 mein 2 logon ke liye 4 star hotel"))
        assert chat_res["spoken_text"]
        assert chat_res["voice_profile"]["mode"] == "concise_listing"
        assert chat_res["telemetry"]["turn_latency_ms"] >= 0

        # Client telemetry endpoint records TTFA & barge-in (and raises session CFI on barge-in)
        bi_res = await web.post_client_telemetry(
            web.ClientTelemetryRequest(session_id=sid, event_type="barge_in", barge_in_cut_ms=18.4, speech_rate=0.98, prosody_mode="concise_listing")
        )
        assert bi_res["ok"] is True
        assert bi_res["cfi"] > 0.0

        summary = await web.get_telemetry()
        assert summary["total_turns"] >= 1
        assert summary["barge_in_cut_ms"]["count"] >= 1

        csv_resp = await web.export_telemetry(format="csv")
        assert "turn_latency_ms" in csv_resp.body.decode("utf-8")
        json_resp = await web.export_telemetry(format="json")
        assert '"summary"' in json_resp.body.decode("utf-8")

    asyncio.run(api_checks())
