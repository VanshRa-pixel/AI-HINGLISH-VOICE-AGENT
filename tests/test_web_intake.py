import asyncio
from unittest.mock import patch

from api.web import WebChatSession


class FakeRepo:
    def __init__(self):
        self.customer = {"id": "cust-1", "phone_number": "web-session", "full_name": None}
        self.calls = []
        self.profile = None
        self.ended = None

    def get_or_create_customer(self, phone_number):
        return self.customer

    def start_call(self, customer_id, call_sid, direction="local_voice"):
        return {"id": "call-1"}

    def log_chat_turn(self, *args, **kwargs):
        self.calls.append((args, kwargs))

    def update_customer_phone(self, customer_id, phone):
        self.customer["phone_number"] = phone

    def update_customer_name(self, customer_id, name):
        self.customer["full_name"] = name

    def update_customer_profile(self, customer_id, first, last, phone):
        self.profile = (first, last, phone)
        self.customer.update({"first_name": first, "last_name": last,
                              "full_name": f"{first} {last}", "phone_number": phone})
        return customer_id

    def end_call(self, call_id, status="completed", end_reason="", summary=None):
        self.ended = (call_id, status, end_reason, summary)


def test_initial_greeting_is_exact_and_waits_for_user_intent():
    fake = FakeRepo()
    with patch("app.db.supabase_client.repo", fake):
        session = WebChatSession("web-session")
        assert session.greeting == "Hello, I'm Riley, your AI assistant. How can I help you today?"
        assert session.intake_stage == "intent"
        assert session.pending_phone is None
        from app.core.state_machine import CallState
        assert session.state_machine.history == [CallState.IDLE, CallState.GREETING, CallState.LISTENING]


def test_intake_requires_pin_first_then_contact_after_provider_selection(tmp_path, monkeypatch):
    from pathlib import Path
    import app.booking_calendar as bc
    from app.config import settings
    fake = FakeRepo()
    monkeypatch.setattr(settings, "storage_backend", "sqlite")
    monkeypatch.setattr(bc.calendar_service, "path", Path(tmp_path) / "intake_cal.sqlite3")
    bc.calendar_service.__init__()
    bc.CATALOG.clear()

    def fake_osm_search(category, postal_code, query="", locality=""):
        return {
            "booking_type": "healthcare", "domain": "healthcare", "provider_type": category,
            "category": category, "search_area": f"{locality}, {postal_code}",
            "data_source": "OpenStreetMap", "count": 2,
            "results": [
                {"id": "osm:node:501", "name": "Smile Dental Nangloi", "booking_type": "healthcare",
                 "domain": "healthcare", "provider_type": "dentist", "type": "dentist",
                 "address": "Nangloi, 110059", "distance_km": 1.1, "data_source": "OpenStreetMap"},
                {"id": "osm:node:502", "name": "Care Dental Clinic", "booking_type": "healthcare",
                 "domain": "healthcare", "provider_type": "dentist", "type": "dentist",
                 "address": "Nangloi, 110059", "distance_km": 2.3, "data_source": "OpenStreetMap"},
            ],
        }

    with patch("app.db.supabase_client.repo", fake):
        session = WebChatSession("web-session")
        # This test covers the OpenStreetMap path (PIN -> locality -> deterministic OSM search -> booking intake).
        # PINs that ARE in the supplied dentist list take the CSV path instead (see test_hotel_flow_no_loop.py).
        with patch("app.llm.tools.search_real_local_providers", side_effect=fake_osm_search), \
                patch("api.web.has_pin", return_value=False):
            async def flow():
                assert "six-digit PIN" in await session.send("I need a dentist")
                assert "remaining 1 digit" in (await session.send("11005")).lower()
                assert "more than six" in (await session.send("1100591")).lower()
                assert "locality" in (await session.send("110059")).lower()
                assert "not another pin" in (await session.send("110060")).lower()
                assert "dental treatment" in (await session.send("Nangloi")).lower()
                assert session.postal_code == "110059"
                assert session.locality == "Nangloi"
                assert fake.profile is None  # no contact intake before selecting a result
                listing = await session.send("root canal")
                assert "smile dental nangloi" in listing.lower()
                assert "date and time" in (await session.send("I choose the first dentist")).lower()
                assert "full name" in (await session.send("tomorrow 11 am")).lower()
                assert "10-digit" in (await session.send("Aarav Sharma")).lower()
                assert "i have 6 digits" in (await session.send("343344")).lower()
                assert "remaining 1 digit" in (await session.send("987654321")).lower()
                assert "more than 10" in (await session.send("98765432101")).lower()
                readback = await session.send("9876543210")
                assert "9, 8, 7, 6, 5, 4, 3, 2, 1, 0" in readback
                assert fake.profile is None  # persisted only after digit confirmation
                assert "again" in (await session.send("no")).lower()
                readback = await session.send("+91 9876543210")
                assert "is that correct" in readback.lower()
                assert "should i save this booking" in (await session.send("yes")).lower()
            asyncio.run(flow())
    assert fake.profile == ("Aarav", "Sharma", "9876543210")


def test_goodbye_ends_session_and_persists_summary():
    fake = FakeRepo()
    with patch("app.db.supabase_client.repo", fake):
        session = WebChatSession("web-session")
        reply = asyncio.run(session.send("Goodbye"))
        assert reply == "Thank you for choosing Riley. Have a great day. Goodbye."
        assert fake.ended[1:3] == ("completed", "user_goodbye")
        assert session.end_persisted is True
        from app.core.state_machine import CallState
        assert session.state_machine.state == CallState.ENDED
        assert "ended" in asyncio.run(session.send("hello")).lower()


def test_existing_phone_profile_is_reused_instead_of_duplicate_customer(tmp_path):
    from app.db.supabase_client import SQLiteRepo

    repo = SQLiteRepo(str(tmp_path / "customers.sqlite3"))
    existing = repo.get_or_create_customer("9876543210")
    temporary = repo.get_or_create_customer("web-temp")
    call = repo.start_call(temporary["id"], "web-call-temp")
    repo.log_chat_turn(call["id"], temporary["id"], "user", "hello")

    target_id = repo.update_customer_profile(
        temporary["id"], "Aarav", "Sharma", "9876543210"
    )

    assert target_id == existing["id"]
    with repo._connect() as db:
        customers = db.execute("SELECT id,first_name,last_name,phone_number FROM customers").fetchall()
        call_row = db.execute("SELECT customer_id FROM calls WHERE id=?", (call["id"],)).fetchone()
        chat_row = db.execute("SELECT customer_id FROM chat_history WHERE call_id=?", (call["id"],)).fetchone()
    assert len(customers) == 1
    assert call_row["customer_id"] == existing["id"]
    assert chat_row["customer_id"] == existing["id"]
    assert dict(customers[0]) == {
        "id": existing["id"], "first_name": "Aarav", "last_name": "Sharma",
        "phone_number": "9876543210"
    }


def test_sqlite_dev_repo_can_persist_provider_search_snapshot(tmp_path):
    from app.db.supabase_client import SQLiteRepo
    repo = SQLiteRepo(str(tmp_path / "searches.sqlite3"))
    saved = repo.save_provider_search({
        "category": "dentist", "location_query": "Nangloi, 110059", "query": "root canal",
        "data_source": "OpenStreetMap", "result_count": 1,
        "results": [{"id": "osm:node:1", "name": "Example Dental"}],
    })
    assert saved["category"] == "dentist"
    with repo._connect() as db:
        row = db.execute("SELECT category, result_count, results FROM provider_searches").fetchone()
    assert row["category"] == "dentist"
    assert row["result_count"] == 1
    assert "Example Dental" in row["results"]


def test_local_session_uses_session_key_not_placeholder_phone_number(tmp_path):
    from app.db.supabase_client import SQLiteRepo
    repo = SQLiteRepo(str(tmp_path / "session-keys.sqlite3"))
    customer = repo.get_or_create_customer("terminal-session-test")
    assert customer["phone_number"] is None
    assert customer["session_key"] == "terminal-session-test"
    repo.update_customer_profile(customer["id"], "Aarav", "Sharma", "9876543210")
    with repo._connect() as db:
        row = db.execute("SELECT phone_number,session_key FROM customers").fetchone()
    assert row["phone_number"] == "9876543210"
    assert row["session_key"] is None


def test_existing_sqlite_customer_table_migrates_without_losing_phone_data(tmp_path):
    import sqlite3
    from app.db.supabase_client import SQLiteRepo
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE customers(id TEXT PRIMARY KEY, phone_number TEXT UNIQUE NOT NULL, full_name TEXT, email TEXT, notes TEXT, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO customers VALUES('old-customer','9876543210','Existing Customer',NULL,NULL,'2026-01-01T00:00:00Z')")
    repo = SQLiteRepo(str(path))
    with repo._connect() as db:
        existing = db.execute("SELECT phone_number,full_name FROM customers WHERE id='old-customer'").fetchone()
        phone_column = next(row for row in db.execute("PRAGMA table_info(customers)") if row["name"] == "phone_number")
    assert existing["phone_number"] == "9876543210"
    assert existing["full_name"] == "Existing Customer"
    assert phone_column["notnull"] == 0
