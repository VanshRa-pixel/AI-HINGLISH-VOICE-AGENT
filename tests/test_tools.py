"""Tests legacy tool safety and verified simulated-booking preconditions."""
import datetime as dt
from unittest.mock import patch

import pytest

from app.llm import tools


def _next_monday() -> str:
    today = dt.date.today()
    days_ahead = (0 - today.weekday()) % 7 or 7
    return (today + dt.timedelta(days=days_ahead)).isoformat()


def test_legacy_catalog_does_not_expose_sample_clinic_services():
    result = tools.check_availability(service_name="Dental Cleaning", date=_next_monday())
    assert "error" in result
    assert "Unknown service" in result["error"]


@patch("app.llm.tools.repo")
def test_check_availability_unknown_service(mock_repo):
    result = tools.check_availability(service_name="Brain Surgery", date=_next_monday())
    assert "error" in result


@patch("app.llm.tools.repo")
def test_cancel_appointment_no_match(mock_repo):
    mock_repo.get_customer_appointments.return_value = []
    result = tools.cancel_appointment(customer_id="cust_test")
    assert "error" in result


def test_lookup_policy_or_faq_does_not_invent_unconfigured_policy():
    result = tools.lookup_policy_or_faq(topic="cancellation")
    assert result["answer"] is None


def test_booking_rejects_staff_not_qualified_for_service():
    date = _next_monday()
    result = tools.book_appointment(
        service_name="Root Canal Treatment", staff_id="staff_001", date=date, time="09:00",
        customer_id="cust_test", call_id="call_test",
    )
    assert "error" in result
    assert "Unknown service" in result["error"]


def test_availability_rejects_past_date():
    yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    result = tools.check_availability(service_name="Dental Cleaning", date=yesterday)
    assert "error" in result


def test_booking_rejects_off_hours_slot():
    date = _next_monday()
    result = tools.book_appointment(
        service_name="Dental Cleaning", staff_id="staff_001", date=date, time="18:00",
        customer_id="cust_test", call_id="call_test",
    )
    assert "error" in result


def test_simulated_booking_requires_verified_customer_contact(monkeypatch):
    import app.llm.tools as tools
    class FakeRepo:
        def __init__(self, customer): self.customer = customer
        def get_customer_by_id(self, _customer_id): return self.customer
    monkeypatch.setattr(tools, "repo", FakeRepo({"full_name": "Aarav Sharma", "phone_number": None}))
    result = tools.create_calendar_booking("doctor", "osm:node:1", "2099-01-01", "10:00", customer_id="c1", call_id="s1")
    assert "confirm an exact 10-digit" in result["error"]
