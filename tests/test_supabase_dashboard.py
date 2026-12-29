import asyncio
from unittest.mock import patch

from api import web


class Result:
    def __init__(self, data):
        self.data = data
        self.count = len(data)


class Query:
    def __init__(self, tables, name):
        self.tables = tables
        self.name = name
        self.filters = {}
    def select(self, *_args, **_kwargs): return self
    def eq(self, key, value): self.filters[key] = value; return self
    def limit(self, *_args): return self
    def order(self, *_args, **_kwargs): return self
    def execute(self):
        rows = list(self.tables.get(self.name, []))
        for key, value in self.filters.items():
            rows = [row for row in rows if str(row.get(key)) == str(value)]
        return Result(rows)


class FakeSupabase:
    def __init__(self, tables): self.tables = tables
    def table(self, name): return Query(self.tables, name)


def test_customer_detail_reads_supabase_not_local_sqlite():
    fake = FakeSupabase({
        "customers": [{"id": "cust-1", "full_name": "Aarav Sharma"}],
        "calendar_bookings": [{"id": "book-1", "customer_id": "cust-1", "booking_type": "doctor"}],
        "appointments": [],
        "calls": [{"id": "session-1", "customer_id": "cust-1"}],
    })
    with patch.object(web, "_supabase", return_value=fake):
        result = asyncio.run(web.customer_detail("cust-1"))
    assert result["customer"]["full_name"] == "Aarav Sharma"
    assert result["bookings"][0]["id"] == "book-1"
    assert result["calls"][0]["id"] == "session-1"


def test_analytics_aggregates_supabase_calendar_and_sessions():
    fake = FakeSupabase({
        "calls": [{"started_at": "2026-11-12T10:00:00Z"}],
        "calendar_bookings": [{"booking_type": "doctor", "status": "demo_confirmed", "created_at": "2026-11-12T10:00:00Z"}],
        "appointments": [],
    })
    with patch.object(web, "_supabase", return_value=fake):
        result = asyncio.run(web.analytics())
    assert result["daily_calls"] == [{"day": "2026-11-12", "total": 1}]
    assert result["daily_bookings"] == [{"day": "2026-11-12", "total": 1}]
    assert result["booking_types"] == [{"label": "doctor", "total": 1}]
    assert result["booking_statuses"] == [{"label": "demo_confirmed", "total": 1}]


def test_dashboard_counts_calendar_bookings_as_canonical_source():
    fake = FakeSupabase({
        "customers": [{"id": "c1"}],
        "calls": [{"id": "s1"}],
        "calendar_bookings": [{"id": "b1", "booking_type": "doctor"}],
        # Retained legacy rows must not inflate the canonical simulated booking count.
        "appointments": [{"id": "legacy-1"}, {"id": "legacy-2"}],
    })
    with patch.object(web, "_supabase", return_value=fake):
        result = asyncio.run(web.dashboard())
    assert result["bookings"] == 1
    assert result["calendar_bookings"] == 1
    assert result["appointments"] == 1


def test_supabase_schema_uses_nullable_phone_and_unique_session_key():
    from pathlib import Path
    schema = Path("supabase/schema.sql").read_text()
    assert "phone_number    text unique," in schema
    assert "session_key     text unique" in schema
    assert "alter column phone_number drop not null" in schema



def test_dashboard_counts_unified_domains_and_excludes_hotel_stays_from_appointments():
    fake = FakeSupabase({
        "customers": [{"id": "c1"}],
        "calls": [{"id": "s1"}],
        "calendar_bookings": [
            {"id": "b1", "booking_type": "healthcare"},
            {"id": "b2", "booking_type": "legal"},
            {"id": "b3", "booking_type": "hotel"},
        ],
    })
    with patch.object(web, "_supabase", return_value=fake):
        result = asyncio.run(web.dashboard())
    assert result["calendar_bookings"] == 3
    assert result["appointments"] == 2
