import csv
from pathlib import Path

def test_csv_hotel_search_returns_real_names_and_filters(tmp_path, monkeypatch):
    import app.provider_search as search
    from app.booking_calendar import CATALOG
    CATALOG.clear()
    result = search.search_csv_hotels("110059", 4, 3.0)
    assert result["count"] > 0
    assert all(x["postal_code"] == "110059" for x in result["options"])
    assert all(x["rating"] >= 3.0 for x in result["options"])
    names = {x["name"] for x in result["options"]}
    assert "Hotel Twamev Dwarka" in names
    assert "Hotel O by OYO Small Town" in names
    assert all(x["actual_availability_verified"] is False for x in result["options"])
    assert len(CATALOG) == result["count"]
    CATALOG.clear()

def test_hotel_search_rejects_bad_inputs():
    from app.provider_search import search_csv_hotels
    assert "error" in search_csv_hotels("123", 2)
    assert "error" in search_csv_hotels("110059", 0)
    assert "error" in search_csv_hotels("110059", 2, 8)
