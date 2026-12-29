import datetime as dt
from app.ics import build_ics, google_calendar_url, event_fields
from app.cards import build_cards

ROW = {"id": "b1", "booking_type": "dentist", "domain": "healthcare", "status": "demo_confirmed",
       "start_at": "2026-11-20T10:00:00+05:30", "end_at": "2026-11-20T10:30:00+05:30",
       "customer_name": "Asha Rao", "customer_phone": "9876543210",
       "details": {"resource_name": "Smile, Dental; Care", "address": "Sector 5, Delhi", "phone": "011 555"}}


def test_ics_is_valid_and_converts_ist_to_utc():
    text = build_ics([ROW], now=dt.datetime(2026, 11, 15, tzinfo=dt.timezone.utc))
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n")
    assert "DTSTART:20261120T043000Z" in text and "DTEND:20261120T050000Z" in text   # 10:00 IST = 04:30 UTC
    assert "UID:b1@riley.local" in text and "STATUS:CONFIRMED" in text
    assert "Smile\\, Dental\\; Care" in text                                          # commas/semicolons escaped
    assert "has NOT been contacted" in text.replace("\r\n ", "")                      # honest simulated label (after unfolding)
    assert all(len(l.encode()) <= 75 for l in text.split("\r\n"))                     # folded lines


def test_cancelled_booking_is_marked_cancelled_and_bad_rows_are_skipped():
    text = build_ics([{**ROW, "status": "cancelled"}, {"id": "x", "start_at": "garbage"}, {"details": {}}])
    assert "STATUS:CANCELLED" in text and text.count("BEGIN:VEVENT") == 1


def test_naive_timestamps_are_treated_as_ist_and_details_may_be_json_text():
    row = {"id": "b2", "start_at": "2026-11-20T10:00:00", "details": '{"resource_name":"Hotel Sun"}'}
    e = event_fields(row)
    assert e["start"] == dt.datetime(2026, 11, 20, 4, 30, tzinfo=dt.timezone.utc) and "Hotel Sun" in e["title"]
    assert e["end"] - e["start"] == dt.timedelta(minutes=30)


def test_google_calendar_link_is_prefilled():
    url = google_calendar_url(ROW)
    assert url.startswith("https://calendar.google.com/calendar/render?action=TEMPLATE")
    assert "dates=20261120T043000Z/20261120T050000Z" in url and "Sector%205%2C%20Delhi" in url


def test_provider_cards_use_only_returned_data():
    result = {"data_source": "OpenStreetMap", "provider_type": "dentist", "search_area": "Nangloi, 110059", "count": 2,
              "search_widened": True, "radius_km": 25.0,
              "results": [{"name": "A Dental", "distance_km": 3.2, "phone": None, "google_maps_url": "https://g/x", "secret": "no"},
                          {"name": "B Dental", "address": "Main Rd"}]}
    card = build_cards("search_real_providers_x", {}, result)
    assert card == []
    card = build_cards("search_real_local_providers", {}, result)[0]
    assert card["type"] == "providers" and card["title"] == "Dentist near Nangloi, 110059"
    assert card["items"][0] == {"name": "A Dental", "distance_km": 3.2, "google_maps_url": "https://g/x"}
    assert "25 km" in card["note"]


def test_empty_flights_and_booking_cards():
    assert build_cards("search_real_local_providers", {}, {"count": 0, "results": []})[0]["type"] == "empty"
    assert build_cards("search_real_local_providers", {}, {"error": "x"}) == []
    f = build_cards("search_real_flights", {"departure_date": "2027-01-15"},
                    {"origin_code": "DEL", "destination_code": "BOM", "search_links": [{"label": "Google Flights", "url": "https://g"}]})[0]
    assert f["type"] == "flights" and f["title"] == "Flights DEL → BOM · 2027-01-15"
    b = build_cards("create_calendar_booking", {}, {"status": "demo_confirmed", "booking_id": "b9", "resource": "Hotel Sun",
                                                    "start_at": "2026-11-20T10:00:00+05:30", "end_at": "2026-11-21T10:00:00+05:30"})[0]
    assert b["ics_url"] == "/api/bookings/b9/ics"
    assert build_cards("create_calendar_booking", {}, {"error": "x"}) == []
