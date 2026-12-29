import pytest

@pytest.fixture(autouse=True)
def reset_nominatim_cache():
    import app.provider_search as search
    search._nominatim_cache.clear()
    search._last_nominatim_request = 0.0
    search._overpass_cache.clear()
    yield
    search._nominatim_cache.clear()
    search._last_nominatim_request = 0.0
    search._overpass_cache.clear()


from app.config import settings
from app.provider_search import search_real_places, search_real_flights


def test_places_rejects_unsupported_category():
    result = search_real_places("airline", "201301")
    assert "error" in result


def test_places_rejects_invalid_postal_code():
    result = search_real_places("dentist", "!!")
    assert "valid postal" in result["error"]


def test_flight_search_is_disabled_without_paid_api_dependency():
    result = search_real_flights("DEL", "BOM", "2099-01-01")
    assert result["setup_required"] is False
    assert result["live_flight_search"] is False
    assert result["paid_api_dependency"] is False


def test_medicine_and_pharmacy_search_are_out_of_scope():
    assert "out of scope" in search_real_places("pharmacy", "110059")["error"].lower()
    assert "out of scope" in search_real_places("medicine", "110059")["error"].lower()


def test_service_categories_are_supported():
    from app.provider_search import CATEGORY_FILTERS, _category
    assert _category("beauty salon") == "beauty_salon"
    assert _category("general physician") == "doctor"
    assert _category("heart specialist") == "cardiologist"
    assert _category("law firm") == "lawyer"
    assert "salon" in CATEGORY_FILTERS
    assert "mechanic" in CATEGORY_FILTERS
    assert "hospital" in CATEGORY_FILTERS


def test_osm_search_normalises_real_dentist_and_marks_unverified_specialty(monkeypatch):
    import app.provider_search as search

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self.payload

    def fake_get(*args, **kwargs):
        assert kwargs["params"].get("q") == "Nangloi, 110059"
        return FakeResponse([{"lat": "28.62", "lon": "77.08", "display_name": "Nangloi, Delhi, 110059", "address": {"postcode": "110059"}}])

    def fake_post(*args, **kwargs):
        assert "amenity" in kwargs["data"]["data"]
        return FakeResponse({"elements": [{
            "type": "node", "id": 1234, "lat": 28.62, "lon": 77.08,
            "tags": {"name": "Root Canal Dental Clinic", "amenity": "dentist",
                     "healthcare:speciality": "dentistry", "addr:city": "Delhi",
                     "phone": "+91-1111111111"}
        }]})

    monkeypatch.setattr(search.httpx, "get", fake_get)
    monkeypatch.setattr(search.httpx, "post", fake_post)
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    result = search.search_real_places("dentist", "110059", query="root canal", locality="Nangloi")
    assert result["count"] == 1
    provider = result["results"][0]
    assert provider["name"] == "Root Canal Dental Clinic"
    assert provider["phone"] == "+91-1111111111"
    assert provider["query_match"] is True
    assert provider["requested_service_verified_in_listing"] is False
    assert provider["booking_type"] == "healthcare"
    assert provider["domain"] == "healthcare"
    assert provider["provider_type"] == "dentist"
    assert provider["data_source"] == "OpenStreetMap"
    assert provider["source_url"].endswith("/node/1234")
    assert provider["osm_id"] == "1234"
    assert provider["is_real_directory_listing"] is True


def test_search_registers_only_real_search_result(monkeypatch):
    import app.provider_search as search
    from app.booking_calendar import CATALOG

    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse([{"lat": "28.6", "lon": "77.1", "display_name": "Nangloi, Delhi, 110059", "address": {"postcode": "110059"}}]))
    monkeypatch.setattr(search.httpx, "post", lambda *a, **k: FakeResponse({"elements": [
        {"type": "node", "id": 987, "lat": 28.6, "lon": 77.1,
         "tags": {"name": "Actual Local Salon", "shop": "beauty"}}
    ]}))
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    CATALOG.clear()
    result = search.search_real_places("salon", "110059", locality="Nangloi")
    assert result["count"] == 1
    assert len(CATALOG) == 1
    assert CATALOG[0]["name"] == "Actual Local Salon"
    assert CATALOG[0]["type"] == "service"


def test_unknown_local_service_uses_free_text_business_search(monkeypatch):
    import app.provider_search as search
    from app.booking_calendar import CATALOG

    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse([{"lat": "28.6", "lon": "77.1", "display_name": "Nangloi, Delhi, 110059", "address": {"postcode": "110059"}}]))
    def fake_post(*args, **kwargs):
        query = kwargs["data"]["data"]
        assert '["shop"]' in query and '["office"]' in query
        return FakeResponse({"elements": [
            {"type": "node", "id": 888, "lat": 28.6, "lon": 77.1,
             "tags": {"name": "Local Tailor", "shop": "tailor"}},
            {"type": "node", "id": 889, "lat": 28.6, "lon": 77.1,
             "tags": {"name": "Nearby Pharmacy", "amenity": "pharmacy"}},
        ]})
    monkeypatch.setattr(search.httpx, "post", fake_post)
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    CATALOG.clear()
    result = search.search_real_places("tailor_shop", "110059", locality="Nangloi")
    assert result["count"] == 1
    assert result["results"][0]["name"] == "Local Tailor"
    assert CATALOG[0]["type"] == "service"


def test_model_tools_expose_real_discovery_not_demo_catalog_or_medicine():
    from app.llm.tools import TOOL_SCHEMAS
    names = {item["function"]["name"] for item in TOOL_SCHEMAS}
    assert "search_real_local_providers" in names
    assert "search_real_flights" in names
    assert "search_booking_options" not in names
    provider_tool = next(x for x in TOOL_SCHEMAS if x["function"]["name"] == "search_real_local_providers")
    description = provider_tool["function"]["description"].lower()
    assert "medicines" in description and "out of scope" in description


def test_healthcare_search_uses_confirmed_locality_and_fixed_ten_km_radius(monkeypatch):
    import app.provider_search as search

    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    def fake_get(*args, **kwargs):
        params = kwargs["params"]
        assert params["q"] == "Nangloi, 110059"
        assert params["limit"] == 5
        return FakeResponse([
            {"lat": "28.67", "lon": "77.06", "display_name": "Nangloi, Delhi, 110059"},
            {"lat": "28.60", "lon": "77.10", "display_name": "Other locality"},
        ])

    def fake_post(*args, **kwargs):
        assert "(around:10000,28.67,77.06)" in kwargs["data"]["data"]
        return FakeResponse({"elements": []})

    monkeypatch.setattr(search.httpx, "get", fake_get)
    monkeypatch.setattr(search.httpx, "post", fake_post)
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    result = search.search_real_places("dentist", "110059", locality="Nangloi")
    assert result["search_area"] == "Nangloi, 110059"
    assert result["search_center"] == {"latitude": 28.67, "longitude": 77.06}


def test_indian_healthcare_search_requires_pin_and_locality():
    from app.provider_search import search_real_places
    assert "six-digit PIN" in search_real_places("doctor", "11005", locality="Nangloi")["error"]
    assert "locality" in search_real_places("doctor", "110059")["error"]


def test_haversine_filters_results_outside_ten_km(monkeypatch):
    import app.provider_search as search
    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse([
        {"lat": "28.6000", "lon": "77.1000", "display_name": "Nangloi, Delhi"}
    ]))
    monkeypatch.setattr(search.httpx, "post", lambda *a, **k: FakeResponse({"elements": [
        {"type": "node", "id": 1, "lat": 28.601, "lon": 77.101, "tags": {"name": "Nearby Dentist", "amenity": "dentist"}},
        {"type": "node", "id": 2, "lat": 29.0, "lon": 77.1, "tags": {"name": "Far Dentist", "amenity": "dentist"}},
    ]}))
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    result = search.search_real_places("dentist", "110059", locality="Nangloi")
    assert [item["name"] for item in result["results"]] == ["Nearby Dentist"]
    assert result["results"][0]["distance_km"] <= 10


def test_no_telephony_package_or_twilio_settings():
    from pathlib import Path
    from app.config import Settings
    assert not Path("app/telephony").exists()
    assert not hasattr(Settings(), "twilio_account_sid")




def test_ambiguous_geocoded_locality_requires_confirmation_before_overpass(monkeypatch):
    import app.provider_search as search
    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload
    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse([
        {"lat": "28.6", "lon": "77.1", "display_name": "Nangloi, Delhi, India", "address": {"postcode": "110059"}},
        {"lat": "28.7", "lon": "77.2", "display_name": "Nangloi Extension, Delhi, India", "address": {"postcode": "110059"}},
    ]))
    def should_not_search(*_args, **_kwargs):
        raise AssertionError("Overpass must not run until the ambiguous locality is confirmed")
    monkeypatch.setattr(search.httpx, "post", should_not_search)
    result = search.search_real_places("dentist", "110059", locality="Nangloi")
    assert result["needs_location_confirmation"] is True
    assert len(result["candidates"]) == 2


def test_non_healthcare_indian_pin_requires_locality_too():
    from app.provider_search import search_real_places
    result = search_real_places("lawyer", "110059")
    assert "locality" in result["error"]


def test_zero_cost_flight_search_never_calls_paid_provider():
    from app.provider_search import search_real_flights
    result = search_real_flights("Delhi", "Mumbai", "2027-01-15")
    assert result["live_flight_search"] is False
    assert result["paid_api_dependency"] is False
    assert "will not invent" in result["error"]



def test_three_primary_domains_keep_provider_subtypes_distinct():
    from app.provider_search import _normalise_osm

    doctor = _normalise_osm({
        "type": "node", "id": 101, "lat": 28.6, "lon": 77.1,
        "tags": {"name": "Real GP", "amenity": "doctors", "healthcare:speciality": "general"}
    }, "doctor")
    dentist = _normalise_osm({
        "type": "node", "id": 102, "lat": 28.6, "lon": 77.1,
        "tags": {"name": "Real Dentist", "amenity": "dentist", "healthcare:speciality": "dentistry"}
    }, "dentist")
    lawyer = _normalise_osm({
        "type": "node", "id": 103, "lat": 28.6, "lon": 77.1,
        "tags": {"name": "Real Law Office", "office": "lawyer"}
    }, "lawyer")
    hotel = _normalise_osm({
        "type": "node", "id": 104, "lat": 28.6, "lon": 77.1,
        "tags": {"name": "Real Hotel", "tourism": "hotel"}
    }, "hotel")

    assert doctor["booking_type"] == dentist["booking_type"] == "healthcare"
    assert doctor["provider_type"] == "doctor"
    assert dentist["provider_type"] == "dentist"
    assert lawyer["booking_type"] == "legal"
    assert hotel["booking_type"] == "hotel"
    assert all(x["source_url"] and x["osm_id"] and x["retrieved_at"] for x in
               (doctor, dentist, lawyer, hotel))


def test_specialist_only_returned_when_source_tags_confirm_specialty(monkeypatch):
    import app.provider_search as search

    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    monkeypatch.setattr(search.httpx, "get", lambda *a, **k: FakeResponse([
        {"lat": "28.6", "lon": "77.1", "display_name": "Nangloi, Delhi, 110059", "address": {"postcode": "110059"}}
    ]))
    monkeypatch.setattr(search.httpx, "post", lambda *a, **k: FakeResponse({"elements": [
        {"type": "node", "id": 1, "lat": 28.601, "lon": 77.101,
         "tags": {"name": "General Doctor", "amenity": "doctors"}},
        {"type": "node", "id": 2, "lat": 28.602, "lon": 77.102,
         "tags": {"name": "Tagged Cardiologist", "amenity": "doctors",
                  "healthcare:speciality": "cardiology"}},
    ]}))
    monkeypatch.setattr(search, "_persist_search", lambda payload: None)
    result = search.search_real_places("cardiologist", "110059", locality="Nangloi")
    assert [row["name"] for row in result["results"]] == ["Tagged Cardiologist"]
    assert result["results"][0]["requested_specialty_verified_in_listing"] is True


def test_booking_tool_schema_uses_three_primary_domains():
    from app.llm.tools import TOOL_SCHEMAS
    schemas = {x["function"]["name"]: x["function"] for x in TOOL_SCHEMAS}
    for name in ("check_calendar_availability", "create_calendar_booking"):
        enum = schemas[name]["parameters"]["properties"]["booking_type"]["enum"]
        assert "healthcare" in enum
        assert "legal" in enum
        assert "hotel" in enum
        assert "dentist" not in enum
        assert "doctor" not in enum



def test_nominatim_identical_queries_are_cached(monkeypatch):
    import app.provider_search as search
    calls = {"count": 0}

    class FakeResponse:
        def raise_for_status(self): return None
        def json(self): return [{"lat": "28.6", "lon": "77.1"}]

    def fake_get(*_args, **_kwargs):
        calls["count"] += 1
        return FakeResponse()

    monkeypatch.setattr(search.httpx, "get", fake_get)
    monkeypatch.setattr(search, "NOMINATIM_MIN_INTERVAL_SECONDS", 0)
    params = {"format": "jsonv2", "q": "Nangloi, 110059"}
    assert search._nominatim_search(params)[0]["lat"] == "28.6"
    assert search._nominatim_search(params)[0]["lat"] == "28.6"
    assert calls["count"] == 1


def test_overpass_identical_queries_are_cached(monkeypatch):
    import app.provider_search as search
    calls = {"count": 0}

    class FakeResponse:
        def raise_for_status(self): return None
        def json(self): return {"elements": [{"type": "node", "id": 1}]}

    def fake_post(*_args, **_kwargs):
        calls["count"] += 1
        return FakeResponse()

    monkeypatch.setattr(search.httpx, "post", fake_post)
    payload1, fetched1, cache1 = search._overpass_search("[out:json];node(1);out;")
    payload2, fetched2, cache2 = search._overpass_search("[out:json];node(1);out;")
    assert payload1 == payload2
    assert fetched1 == fetched2
    assert cache1 is False
    assert cache2 is True
    assert calls["count"] == 1
