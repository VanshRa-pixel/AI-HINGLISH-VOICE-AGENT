import datetime as dt
from pathlib import Path
import pytest

from app.booking_calendar import calendar_service
from app.config import settings


@pytest.fixture(autouse=True)
def _isolate_sqlite_calendar(monkeypatch):
    """Keep calendar unit tests isolated to local SQLite regardless of .env Supabase credentials."""
    monkeypatch.setattr(settings, "storage_backend", "sqlite")
    yield
    calendar_service.supabase = None


def test_catalog_does_not_seed_fictional_providers():
    from app.booking_calendar import CATALOG
    assert CATALOG == []
    assert calendar_service.catalog("doctor") == []
    assert calendar_service.catalog("lawyer") == []


def test_doctor_calendar_availability_and_booking_are_persisted(tmp_path, monkeypatch):
    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "calendar.sqlite3")
    calendar_service.__init__()
    from app.booking_calendar import register_real_resource
    register_real_resource({
        "id": "osm:node:123", "type": "doctor", "name": "Real Directory Doctor",
        "duration_minutes": 30, "capacity": 1,
        "provider": {"data_source": "OpenStreetMap"},
    })
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    availability = calendar_service.availability("doctor", "osm:node:123", day)
    assert availability["available"] is True
    chosen_time = availability["slots"][0]
    result = calendar_service.create("doctor", "osm:node:123", day, chosen_time, "", "consultation", "customer-test", "call-test")
    assert result["status"] == "demo_confirmed"
    assert result["actual_provider_booking"] is False
    assert result["booking_id"]
    assert result["start_at"].endswith("+05:30")
    next_availability = calendar_service.availability("doctor", "osm:node:123", day)
    assert chosen_time not in next_availability["slots"]


def test_generic_local_service_uses_simulated_calendar(tmp_path, monkeypatch):
    from app.booking_calendar import register_real_resource
    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "service-calendar.sqlite3")
    calendar_service.__init__()
    register_real_resource({
        "id": "osm:node:456", "type": "service", "name": "Real Local Salon",
        "duration_minutes": 30, "capacity": 1,
        "provider_category": "salon", "provider": {"data_source": "OpenStreetMap"},
    })
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    slots = calendar_service.availability("service", "osm:node:456", day)
    assert slots["available"] is True
    created = calendar_service.create("service", "osm:node:456", day, slots["slots"][0],
                                      "", "haircut", "customer-test", "call-test")
    assert created["status"] == "demo_confirmed"
    assert created["actual_provider_booking"] is False


def test_supabase_calendar_does_not_claim_success_without_verified_row(monkeypatch):
    from app.booking_calendar import LocalCalendarService, CATALOG, register_real_resource

    class Result:
        data = []

    class Query:
        def select(self, *_a, **_k): return self
        def eq(self, *_a, **_k): return self
        def limit(self, *_a, **_k): return self
        def execute(self): return Result()

    class FakeSupabase:
        def rpc(self, *_a, **_k): return Query()
        def table(self, *_a, **_k): return Query()

    service = LocalCalendarService.__new__(LocalCalendarService)
    service.supabase = FakeSupabase()
    monkeypatch.setattr(service, "availability", lambda *_a, **_k: {
        "available": True, "slots": ["10:00"]
    })
    CATALOG.clear()
    register_real_resource({"id": "osm:node:verify", "type": "doctor",
                            "name": "Verified Listing", "duration_minutes": 30})
    future = (dt.date.today() + dt.timedelta(days=2)).isoformat()
    result = service.create("doctor", "osm:node:verify", future, "10:00", "",
                            "consultation", "customer-id", "call-id")
    assert "error" in result
    assert "No confirmation was issued" in result["error"]


def test_calendar_crud_retrieves_updates_and_cancels_simulated_booking(tmp_path, monkeypatch):
    from app.booking_calendar import register_real_resource
    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "crud-calendar.sqlite3")
    calendar_service.__init__()
    register_real_resource({
        "id": "osm:node:crud", "type": "doctor", "name": "Real Clinic Listing",
        "duration_minutes": 30, "capacity": 1,
        "provider": {"data_source": "OpenStreetMap"},
    })
    day = (dt.date.today() + dt.timedelta(days=4)).isoformat()
    created = calendar_service.create("doctor", "osm:node:crud", day, "10:00", "",
                                      "consultation", "customer-crud", "session-crud")
    booking_id = created["booking_id"]
    assert calendar_service.get_booking(booking_id)["status"] == "demo_confirmed"
    assert len(calendar_service.list_bookings(customer_id="customer-crud")) == 1
    new_day = (dt.date.today() + dt.timedelta(days=5)).isoformat()
    updated = calendar_service.update_booking(booking_id, date=new_day, time="11:00")
    assert updated["start_at"].startswith(new_day)
    cancelled = calendar_service.cancel_booking(booking_id)
    assert cancelled["status"] == "cancelled"


def test_legacy_naive_calendar_timestamps_migrate_to_configured_timezone(tmp_path):
    import sqlite3
    from app.booking_calendar import LocalCalendarService
    path = Path(tmp_path) / "legacy-timezone.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE calendar_bookings(id TEXT PRIMARY KEY, booking_type TEXT NOT NULL, resource_id TEXT NOT NULL, customer_id TEXT NOT NULL, call_id TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, details TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO calendar_bookings VALUES(?,?,?,?,?,?,?,?,?,?)", (
            "legacy-1", "doctor", "osm:node:old", "customer", "session",
            "2026-12-01T10:00:00", "2026-12-01T10:30:00", "{}", "demo_confirmed", "2026-11-01T00:00:00Z"
        ))
    service = LocalCalendarService.__new__(LocalCalendarService)
    service.path = path
    service.__init__()
    row = service.get_booking("legacy-1")
    assert row["start_at"].endswith("+05:30")
    assert row["end_at"].endswith("+05:30")


def test_flight_calendar_uses_source_departure_and_arrival_times(tmp_path, monkeypatch):
    from app.booking_calendar import register_real_resource
    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "flight-calendar.sqlite3")
    calendar_service.__init__()
    register_real_resource({
        "id": "flight:source-time", "type": "flight", "name": "AI101 DEL-BOM",
        "departure_time": "10:00", "departure_at": "2099-01-01T10:00:00+05:30",
        "arrival_at": "2099-01-01T12:00:00+05:30", "capacity": 1,
        "provider": {"data_source": "external flight offer fixture"},
    })
    availability = calendar_service.availability("flight", "flight:source-time", "2099-01-01")
    assert availability["available"] is True
    created = calendar_service.create("flight", "flight:source-time", "2099-01-01", "", "",
                                      "two passengers", "customer-flight", "session-flight")
    assert created["start_at"] == "2099-01-01T10:00:00+05:30"
    assert created["end_at"] == "2099-01-01T12:00:00+05:30"
    assert "cannot be rescheduled" in calendar_service.update_booking(
        created["booking_id"], date="2099-01-02"
    )["error"]



def test_doctor_and_dentist_share_one_healthcare_booking_domain(tmp_path, monkeypatch):
    from app.booking_calendar import LocalCalendarService, register_real_resource, CATALOG

    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "unified-healthcare.sqlite3")
    calendar_service.__init__()
    CATALOG.clear()

    register_real_resource({
        "id": "osm:node:doctor-1", "type": "doctor", "provider_type": "doctor",
        "provider_category": "doctor", "name": "Real Doctor Listing",
        "duration_minutes": 30, "capacity": 1,
        "provider": {"data_source": "OpenStreetMap", "source_url": "https://www.openstreetmap.org/node/doctor-1"},
    })
    register_real_resource({
        "id": "osm:node:dentist-1", "type": "dentist", "provider_type": "dentist",
        "provider_category": "dentist", "name": "Real Dentist Listing",
        "duration_minutes": 30, "capacity": 1,
        "provider": {"data_source": "OpenStreetMap", "source_url": "https://www.openstreetmap.org/node/dentist-1"},
    })

    assert {x["type"] for x in CATALOG} == {"healthcare"}
    assert len(calendar_service.catalog("healthcare")) == 2
    day = (dt.date.today() + dt.timedelta(days=4)).isoformat()

    doctor_slots = calendar_service.availability("doctor", "osm:node:doctor-1", day)
    dentist_slots = calendar_service.availability("dentist", "osm:node:dentist-1", day)
    assert doctor_slots["available"] and dentist_slots["available"]

    doctor_booking = calendar_service.create(
        "doctor", "osm:node:doctor-1", day, doctor_slots["slots"][0], "",
        "general consultation", "customer-health", "call-health"
    )
    dentist_booking = calendar_service.create(
        "dentist", "osm:node:dentist-1", day, dentist_slots["slots"][0], "",
        "dental consultation", "customer-health", "call-health"
    )

    assert doctor_booking["booking_type"] == "healthcare"
    assert dentist_booking["booking_type"] == "healthcare"
    assert doctor_booking["provider_type"] == "doctor"
    assert dentist_booking["provider_type"] == "dentist"
    saved_dentist = calendar_service.get_booking(dentist_booking["booking_id"])
    assert saved_dentist["details"]["provider_type"] == "dentist"
    assert saved_dentist["details"]["source_url"].endswith("/node/dentist-1")
    rows = calendar_service.list_bookings(customer_id="customer-health")
    assert len(rows) == 2
    assert {row["booking_type"] for row in rows} == {"healthcare"}


def test_legacy_booking_types_normalize_to_three_primary_domains():
    from app.booking_calendar import canonical_booking_type
    assert canonical_booking_type("doctor") == "healthcare"
    assert canonical_booking_type("dentist") == "healthcare"
    assert canonical_booking_type("lawyer") == "legal"
    assert canonical_booking_type("room") == "hotel"



def test_lawyer_and_hotel_use_their_own_canonical_domains(tmp_path, monkeypatch):
    from app.booking_calendar import register_real_resource, CATALOG

    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "legal-hotel.sqlite3")
    calendar_service.__init__()
    CATALOG.clear()
    register_real_resource({
        "id": "osm:node:law-office", "type": "lawyer", "provider_type": "lawyer",
        "provider_category": "lawyer", "name": "Real Law Office",
        "duration_minutes": 45, "capacity": 1,
        "provider": {"data_source": "OpenStreetMap", "source_url": "https://www.openstreetmap.org/node/201"},
    })
    register_real_resource({
        "id": "osm:node:hotel", "type": "hotel", "provider_type": "hotel",
        "provider_category": "hotel", "name": "Real Hotel Listing",
        "duration_minutes": 30, "capacity": 1,
        "provider": {"data_source": "OpenStreetMap", "source_url": "https://www.openstreetmap.org/node/202"},
    })

    day = (dt.date.today() + dt.timedelta(days=6)).isoformat()
    legal_slots = calendar_service.availability("lawyer", "osm:node:law-office", day)
    legal_booking = calendar_service.create(
        "legal", "osm:node:law-office", day, legal_slots["slots"][0], "",
        "initial legal consultation", "customer-domain", "call-domain"
    )
    assert legal_booking["booking_type"] == "legal"
    assert legal_booking["domain"] == "legal"

    checkout = (dt.date.today() + dt.timedelta(days=8)).isoformat()
    hotel_availability = calendar_service.availability("hotel", "osm:node:hotel", day, checkout)
    hotel_booking = calendar_service.create(
        "hotel", "osm:node:hotel", day, "", checkout,
        "2 guests", "customer-domain", "call-domain"
    )
    assert hotel_availability["available"] is True
    assert hotel_booking["booking_type"] == "hotel"
    assert hotel_booking["actual_provider_booking"] is False
    saved = calendar_service.get_booking(hotel_booking["booking_id"])
    assert saved["details"]["resource_name"] == "Real Hotel Listing"
    assert saved["details"]["source_url"].endswith("/node/202")
