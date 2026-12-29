"""Free/open-source discovery improvements: valid Overpass queries, lenient widening, flight links."""
import re
import pytest


@pytest.fixture(autouse=True)
def reset_caches():
    import app.provider_search as search
    for c in (search._nominatim_cache, search._overpass_cache):
        c.clear()
    search._last_nominatim_request = 0.0
    yield
    for c in (search._nominatim_cache, search._overpass_cache):
        c.clear()
    search._last_nominatim_request = 0.0


class FakeResponse:
    def __init__(self, payload): self.payload = payload
    def raise_for_status(self): return None
    def json(self): return self.payload


GEO = [{"lat": "28.67", "lon": "77.06", "display_name": "Nangloi, Delhi, 110059", "address": {"postcode": "110059"}}]


def _hospital(name="City Clinic", dlat=0.0):
    return {"type": "node", "id": 7, "lat": 28.67 + dlat, "lon": 77.06,
            "tags": {"name": name, "amenity": "clinic", "phone": "+91 99999 00000"}}


def test_multi_tag_overpass_query_uses_real_newlines_not_backslash_n(monkeypatch):
    """Regression: a literal backslash-n between statements made every multi-tag search invalid."""
    import app.provider_search as search
    seen = []
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse(GEO))
    def fake_post(*a, **k):
        seen.append(k["data"]["data"]); return FakeResponse({"elements": []})
    monkeypatch.setattr(search.httpx, "post", fake_post)
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    search.search_real_places("doctor", "110059", locality="Nangloi")   # 'doctor' has two OSM tags
    assert seen and "\\n" not in seen[0] and "\\" not in seen[0]
    assert seen[0].count("around:10000") == 2


def test_strict_mode_never_widens(monkeypatch):
    import app.provider_search as search
    seen = []
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse(GEO))
    monkeypatch.setattr(search.httpx, "post", lambda *a, **k: (seen.append(k["data"]["data"]), FakeResponse({"elements": []}))[1])
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    result = search.search_real_places("doctor", "110059", locality="Nangloi")
    assert len(seen) == 1 and result["search_widened"] is False and result["radius_km"] == 10.0


def test_lenient_mode_widens_to_25km_with_broad_tags_when_empty(monkeypatch):
    import app.provider_search as search
    seen = []
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse(GEO))
    def fake_post(*a, **k):
        q = k["data"]["data"]; seen.append(q)
        # first (10 km) pass finds nothing; the 25 km pass finds a clinic ~18 km away
        return FakeResponse({"elements": [_hospital(dlat=0.16)] if "around:25000" in q else []})
    monkeypatch.setattr(search.httpx, "post", fake_post)
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    result = search.search_real_places("doctor", "110059", locality="Nangloi", lenient=True)
    assert len(seen) == 2 and "around:10000" in seen[0] and "around:25000" in seen[1]
    assert result["search_widened"] is True and result["radius_km"] == 25.0
    assert result["count"] == 1 and result["results"][0]["name"] == "City Clinic"
    assert result["results"][0]["distance_km"] > 10


def test_lenient_geocode_falls_back_to_pin_only(monkeypatch):
    import app.provider_search as search
    calls = []
    def fake_get(*a, **k):
        calls.append(dict(k["params"]))
        return FakeResponse([] if "q" in k["params"] else GEO)    # 'locality, PIN' unknown, PIN alone known
    monkeypatch.setattr(search.httpx, "get", fake_get)
    monkeypatch.setattr(search.httpx, "post", lambda *a, **k: FakeResponse({"elements": [_hospital()]}))
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    strict = search.search_real_places("hotel", "110059", locality="Tiny Colony")
    assert "error" in strict                                       # unchanged default behaviour
    search._nominatim_cache.clear(); search._last_nominatim_request = 0.0
    lenient = search.search_real_places("hotel", "110059", locality="Tiny Colony", lenient=True)
    assert "error" not in lenient and lenient["location_approximate"] is True


def test_listing_has_free_map_links(monkeypatch):
    from app.provider_search import _normalise_osm
    item = _normalise_osm({"type": "node", "id": 1, "lat": 28.6, "lon": 77.1,
                           "tags": {"name": "Smile Dental", "amenity": "dentist", "addr:city": "Delhi"}}, "dentist")
    assert item["google_maps_url"].startswith("https://www.google.com/maps/search/?api=1&query=Smile+Dental")
    assert item["directions_url"].endswith("destination=28.6,77.1")


def test_flight_links_are_plain_search_pages_without_fares():
    from app.provider_search import search_real_flights, flight_search_links
    r = search_real_flights("Delhi", "Mumbai", "2027-01-15", adults=2, return_date="2027-01-20")
    assert r["live_flight_search"] is False and r["paid_api_dependency"] is False
    assert r["origin_code"] == "DEL" and r["destination_code"] == "BOM"
    urls = {l["label"]: l["url"] for l in r["search_links"]}
    assert "Flights%20from%20DEL%20to%20BOM%20on%202027-01-15" in urls["Google Flights"]
    assert urls["Skyscanner"].startswith("https://www.skyscanner.co.in/transport/flights/del/bom/270115/270120/")
    assert urls["Kayak"] == "https://www.kayak.co.in/flights/DEL-BOM/2027-01-15/2027-01-20/2adults"
    assert not any(re.search(r"price|fare", str(v), re.I) for v in r if v not in ("error",))
    assert flight_search_links("", "Mumbai", "2027-01-15") == []
