"""After a booking: calendar entry carries the summary, call summary is saved, UI card is updated."""
import asyncio
import json
from pathlib import Path

from app.call_summary import build_booking_summary, save_booking_record, summarize_call
from app.ics import build_ics

BOOKING = {"status": "demo_confirmed", "booking_id": "b-1", "booking_type": "healthcare", "provider_type": "dentist",
           "resource": "Care32", "start_at": "2026-12-01T11:00:00+05:30", "end_at": "2026-12-01T11:30:00+05:30"}


def _repo(tmp_path):
    from app.db.supabase_client import SQLiteRepo
    return SQLiteRepo(str(Path(tmp_path) / "riley.sqlite3"))


def _seed(repo):
    call = repo.start_call("cust-1", "sid-1")
    with repo._connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS calendar_bookings (id TEXT PRIMARY KEY, booking_type TEXT NOT NULL, resource_id TEXT NOT NULL, "
                   "customer_id TEXT NOT NULL, call_id TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, details TEXT NOT NULL, "
                   "status TEXT NOT NULL DEFAULT 'demo_confirmed', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO calendar_bookings VALUES('b-1','healthcare','csvdentist:x','cust-1',?,?,?,?, 'demo_confirmed','now')",
                   (call["id"], BOOKING["start_at"], BOOKING["end_at"], json.dumps({"resource_name": "Care32"})))
    repo.log_chat_turn(call["id"], "cust-1", "user", "I need a dentist")
    repo.log_chat_turn(call["id"], "cust-1", "assistant", "Saved a simulated entry.")
    return call["id"]


def test_booking_summary_uses_only_booking_facts():
    text = build_booking_summary(customer_name="Asha Rao", booking=BOOKING, request="need a dentist for a check-up")
    assert "Asha Rao" in text and "Care32" in text and "healthcare (dentist)" in text
    assert "01 Dec 2026, 11:00-11:30" in text and "not contacted" in text and "b-1" in text


def test_summary_is_saved_on_call_and_booking_and_ends_up_in_the_ics(tmp_path):
    repo = _repo(tmp_path)
    call_id = _seed(repo)
    summary = build_booking_summary(customer_name="Asha Rao", booking=BOOKING)
    save_booking_record(call_id, "b-1", summary, repo)
    with repo._connect() as db:
        assert db.execute("SELECT summary FROM calls WHERE id=?", (call_id,)).fetchone()[0] == summary
        details = json.loads(db.execute("SELECT details FROM calendar_bookings WHERE id='b-1'").fetchone()[0])
    assert details["call_summary"] == summary and details["transcript_call_id"] == call_id
    ics = build_ics([{"id": "b-1", "booking_type": "healthcare", "start_at": BOOKING["start_at"],
                      "end_at": BOOKING["end_at"], "details": details}])
    assert "Call summary" in ics.replace("\r\n ", "") and "Care32" in ics


def test_llm_offline_keeps_the_booking_summary_instead_of_downgrading_it(tmp_path, monkeypatch):
    import httpx
    repo = _repo(tmp_path)
    call_id = _seed(repo)
    save_booking_record(call_id, "b-1", "BOOKING SUMMARY", repo)

    class Offline:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): raise httpx.ConnectError("offline")
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(httpx, "AsyncClient", Offline)
    out = asyncio.run(summarize_call(call_id, force=True, repo=repo))
    assert out["summary"] == "BOOKING SUMMARY" and out["generated_by"] == "kept"


def test_extractive_fallback_when_no_summary_exists(tmp_path, monkeypatch):
    import httpx
    repo = _repo(tmp_path)
    call_id = _seed(repo)

    class Offline:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): raise httpx.ConnectError("offline")
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(httpx, "AsyncClient", Offline)
    out = asyncio.run(summarize_call(call_id, repo=repo))
    assert out["generated_by"] == "extractive-fallback" and "I need a dentist" in out["summary"]
