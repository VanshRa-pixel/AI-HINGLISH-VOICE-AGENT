"""Real-world local discovery and flight-search adapters.

Directory listings are real OpenStreetMap records, not a guarantee of service
coverage, current contact details, prices, stock, inventory or appointment slots.
Riley never makes an external booking; it only stores clearly-labelled simulated
calendar entries in the configured database.
"""
from __future__ import annotations

import concurrent.futures
import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import settings
from app.ranking import score_csv_provider, score_osm_provider

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
OSM_HEADERS = {"User-Agent": "RileyVoiceAgent/2.0 (local service discovery demo)"}

# Nominatim's public endpoint asks applications to stay at or below one
# request per second. Cache identical geocoding requests for 24 hours and
# serialize cache misses so multiple voice sessions share the same rate limit.
NOMINATIM_CACHE_TTL_SECONDS = 24 * 60 * 60
NOMINATIM_MIN_INTERVAL_SECONDS = 1.0
_nominatim_cache: dict[tuple, tuple[float, list[dict[str, Any]]]] = {}
_nominatim_lock = threading.Lock()
_last_nominatim_request = 0.0
OVERPASS_CACHE_TTL_SECONDS = 30 * 60
_overpass_cache: dict[str, tuple[float, dict[str, Any], str]] = {}
_overpass_lock = threading.Lock()

# Health-scored circuit breaker for Overpass mirrors + speculative hedged racing.
HEDGE_DELAY_SECONDS = 1.6
CIRCUIT_OPEN_SECONDS = 300.0
_mirror_lock = threading.Lock()
_mirror_health: dict[str, dict[str, float]] = {}  # url -> {failures, open_until, ewma_ms}
_geo_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="riley-geo")
_disk_cache_lock = threading.Lock()
_GEO_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "geo_cache.sqlite3"

# Mtime-keyed in-memory hotel CSV index (eliminates per-query disk I/O).
_hotel_csv_lock = threading.Lock()
_hotel_csv_cache: dict[str, Any] = {"mtime": None, "by_pin": {}}


def _disk_cache_enabled() -> bool:
    return not bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _disk_cache_conn() -> sqlite3.Connection:
    _GEO_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(_GEO_CACHE_PATH, timeout=5)
    db.execute(
        "CREATE TABLE IF NOT EXISTS geo_cache("
        "cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, "
        "fetched_at TEXT NOT NULL, expires_at REAL NOT NULL)"
    )
    return db


def _disk_cache_get(kind: str, raw_key: str) -> tuple[Any, str] | None:
    if not _disk_cache_enabled():
        return None
    hkey = hashlib.sha256(f"{kind}:{raw_key}".encode()).hexdigest()
    now_wall = time.time()
    try:
        with _disk_cache_lock, _disk_cache_conn() as db:
            row = db.execute(
                "SELECT payload, fetched_at, expires_at FROM geo_cache WHERE cache_key=?",
                (hkey,),
            ).fetchone()
            if row and float(row[2]) > now_wall:
                return json.loads(row[0]), str(row[1])
    except Exception:
        return None
    return None


def _disk_cache_set(kind: str, raw_key: str, payload: Any, fetched_at: str, ttl_seconds: float) -> None:
    if not _disk_cache_enabled():
        return
    hkey = hashlib.sha256(f"{kind}:{raw_key}".encode()).hexdigest()
    try:
        with _disk_cache_lock, _disk_cache_conn() as db:
            db.execute(
                "INSERT OR REPLACE INTO geo_cache(cache_key,kind,payload,fetched_at,expires_at) VALUES(?,?,?,?,?)",
                (hkey, kind, json.dumps(payload, default=str), fetched_at, time.time() + ttl_seconds),
            )
    except Exception:
        pass


def _healthy_overpass_mirrors(max_mirrors: int | None = None) -> list[str]:
    now = time.monotonic()
    with _mirror_lock:
        ranked: list[tuple[float, str]] = []
        for idx, url in enumerate(OVERPASS_URLS):
            st = _mirror_health.get(url) or {}
            if st.get("open_until", 0.0) > now:
                continue
            ewma = st.get("ewma_ms", 1000.0 + idx * 50.0)
            ranked.append((ewma, url))
        ranked.sort(key=lambda pair: pair[0])
        urls = [u for _, u in ranked]
    return urls[:max_mirrors] if max_mirrors else urls


def _record_mirror_result(url: str, *, ok: bool, latency_ms: float) -> None:
    now = time.monotonic()
    with _mirror_lock:
        st = _mirror_health.setdefault(url, {"failures": 0.0, "open_until": 0.0, "ewma_ms": latency_ms})
        if ok:
            st["failures"] = 0.0
            st["open_until"] = 0.0
            st["ewma_ms"] = 0.3 * latency_ms + 0.7 * st.get("ewma_ms", latency_ms)
        else:
            st["failures"] = st.get("failures", 0.0) + 1.0
            # Open circuit immediately after timeout/error so subsequent voice turns never stall.
            st["open_until"] = now + CIRCUIT_OPEN_SECONDS


def get_geo_mirror_health() -> dict[str, dict[str, Any]]:
    now = time.monotonic()
    with _mirror_lock:
        out = {}
        for url in OVERPASS_URLS:
            st = _mirror_health.get(url) or {}
            open_rem = max(0.0, st.get("open_until", 0.0) - now)
            out[url] = {
                "circuit_open": open_rem > 0,
                "cooldown_seconds": round(open_rem, 1),
                "failures": int(st.get("failures", 0)),
                "ewma_ms": round(st.get("ewma_ms", 0.0), 1),
            }
        return out


def _nominatim_search(params: dict[str, Any]) -> list[dict[str, Any]]:
    global _last_nominatim_request
    cache_key = tuple(sorted((str(key), str(value)) for key, value in params.items()))
    now = time.monotonic()
    cached = _nominatim_cache.get(cache_key)
    if cached and now - cached[0] < NOMINATIM_CACHE_TTL_SECONDS:
        return [dict(row) for row in cached[1]]
    disk_hit = _disk_cache_get("nominatim", json.dumps(cache_key))
    if disk_hit is not None:
        rows_disk, _ = disk_hit
        if isinstance(rows_disk, list):
            _nominatim_cache[cache_key] = (now, [dict(row) for row in rows_disk])
            return [dict(row) for row in rows_disk]

    with _nominatim_lock:
        now = time.monotonic()
        cached = _nominatim_cache.get(cache_key)
        if cached and now - cached[0] < NOMINATIM_CACHE_TTL_SECONDS:
            return [dict(row) for row in cached[1]]
        wait = NOMINATIM_MIN_INTERVAL_SECONDS - (now - _last_nominatim_request)
        if _last_nominatim_request and wait > 0:
            time.sleep(wait)
        _last_nominatim_request = time.monotonic()
        response = httpx.get(NOMINATIM_URL, params=params, headers=OSM_HEADERS, timeout=15)
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("Nominatim returned an unexpected response")
        if len(_nominatim_cache) >= 512:
            _nominatim_cache.pop(next(iter(_nominatim_cache)))
        copied = [dict(row) for row in rows]
        _nominatim_cache[cache_key] = (time.monotonic(), copied)
        _disk_cache_set("nominatim", json.dumps(cache_key), copied, dt.datetime.now(dt.timezone.utc).isoformat(), NOMINATIM_CACHE_TTL_SECONDS)
        return [dict(row) for row in copied]


def _store_overpass_cache(query: str, payload: dict[str, Any], fetched_at: str) -> None:
    with _overpass_lock:
        if len(_overpass_cache) >= 128:
            _overpass_cache.pop(next(iter(_overpass_cache)))
        _overpass_cache[query] = (time.monotonic(), copy.deepcopy(payload), fetched_at)
    _disk_cache_set("overpass", query, payload, fetched_at, OVERPASS_CACHE_TTL_SECONDS)


def _overpass_search(query: str, *, max_mirrors: int | None = None, timeout: float = 12.0, respect_circuit: bool = False) -> tuple[dict[str, Any], str, bool]:
    """Query Overpass with in-memory + disk cache and optional circuit-breaker health routing."""
    now = time.monotonic()
    cached = _overpass_cache.get(query)
    if cached and now - cached[0] < OVERPASS_CACHE_TTL_SECONDS:
        return copy.deepcopy(cached[1]), cached[2], True
    disk_hit = _disk_cache_get("overpass", query)
    if disk_hit is not None:
        payload_disk, fetched_disk = disk_hit
        if isinstance(payload_disk, dict):
            _overpass_cache[query] = (now, copy.deepcopy(payload_disk), fetched_disk)
            return copy.deepcopy(payload_disk), fetched_disk, True

    with _overpass_lock:
        now = time.monotonic()
        cached = _overpass_cache.get(query)
        if cached and now - cached[0] < OVERPASS_CACHE_TTL_SECONDS:
            return copy.deepcopy(cached[1]), cached[2], True
        last_error = None
        if respect_circuit:
            mirrors = _healthy_overpass_mirrors(max_mirrors=max_mirrors)
            if not mirrors:
                raise httpx.HTTPError("All Overpass mirrors currently in circuit-breaker cooldown")
        else:
            mirrors = OVERPASS_URLS[:max_mirrors] if max_mirrors else OVERPASS_URLS
        for endpoint in mirrors:
            t0 = time.monotonic()
            try:
                response = httpx.post(endpoint, data={"data": query}, headers=OSM_HEADERS, timeout=timeout)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("elements", []), list):
                    raise ValueError("Overpass returned an unexpected response")
                _record_mirror_result(endpoint, ok=True, latency_ms=(time.monotonic() - t0) * 1000.0)
                fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()
                if len(_overpass_cache) >= 128:
                    _overpass_cache.pop(next(iter(_overpass_cache)))
                _overpass_cache[query] = (time.monotonic(), copy.deepcopy(payload), fetched_at)
                _disk_cache_set("overpass", query, payload, fetched_at, OVERPASS_CACHE_TTL_SECONDS)
                return payload, fetched_at, False
            except (httpx.HTTPError, ValueError) as exc:
                _record_mirror_result(endpoint, ok=False, latency_ms=(time.monotonic() - t0) * 1000.0)
                last_error = exc
        raise httpx.HTTPError(str(last_error or "Overpass unavailable"))


def _hedged_osm_fetch(
    overpass_query: str,
    lat: float,
    lon: float,
    radius: int,
    search_category: str,
    *,
    lenient: bool,
) -> tuple[dict[str, Any], str, bool, str]:
    """Speculative hedged retrieval: cache -> fast Overpass -> hedged Nominatim POI race."""
    now = time.monotonic()
    cached = _overpass_cache.get(overpass_query)
    if cached and now - cached[0] < OVERPASS_CACHE_TTL_SECONDS:
        return copy.deepcopy(cached[1]), cached[2], True, "cache_hit"
    disk_hit = _disk_cache_get("overpass", overpass_query)
    if disk_hit is not None:
        payload_disk, fetched_disk = disk_hit
        if isinstance(payload_disk, dict):
            _overpass_cache[overpass_query] = (now, copy.deepcopy(payload_disk), fetched_disk)
            return copy.deepcopy(payload_disk), fetched_disk, True, "disk_cache_hit"

    if not lenient:
        payload, fetched_at, cache_hit = _overpass_search(overpass_query)
        return payload, fetched_at, cache_hit, ("cache_hit" if cache_hit else "overpass_primary")

    # Fast bypass if all Overpass mirrors already tripped their circuit breakers
    if not _healthy_overpass_mirrors(max_mirrors=1):
        payload, fetched_at = _nominatim_poi_fallback(lat, lon, radius, search_category)
        _store_overpass_cache(overpass_query, payload, fetched_at)
        return payload, fetched_at, False, "circuit_breaker_nominatim"

    # Launch primary Overpass query; if it answers within HEDGE_DELAY_SECONDS use it directly.
    fut_overpass = _geo_executor.submit(
        _overpass_search, overpass_query, max_mirrors=1, timeout=6.0, respect_circuit=True
    )
    try:
        payload, fetched_at, cache_hit = fut_overpass.result(timeout=HEDGE_DELAY_SECONDS)
        return payload, fetched_at, cache_hit, ("cache_hit" if cache_hit else "overpass_primary")
    except concurrent.futures.TimeoutError:
        # Tail-latency hedge: Overpass exceeded HEDGE_DELAY_SECONDS -> fire Nominatim POI concurrently
        fut_nom = _geo_executor.submit(_nominatim_poi_fallback, lat, lon, radius, search_category)
        pending = {fut_overpass, fut_nom}
        last_exc: Exception | None = None
        while pending:
            done, pending = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
            for fut in done:
                try:
                    res = fut.result()
                except Exception as exc:
                    last_exc = exc
                    continue
                if fut is fut_overpass:
                    p, f_at, c_hit = res
                    return p, f_at, c_hit, "overpass_primary"
                p, f_at = res
                _store_overpass_cache(overpass_query, p, f_at)
                return p, f_at, False, "hedged_nominatim_race"
        raise httpx.HTTPError(str(last_exc or "All OpenStreetMap search sources failed"))
    except httpx.HTTPError:
        payload, fetched_at = _nominatim_poi_fallback(lat, lon, radius, search_category)
        _store_overpass_cache(overpass_query, payload, fetched_at)
        return payload, fetched_at, False, "fallback_nominatim"


_NOMINATIM_POI_RULES: dict[str, tuple[str, set[tuple[str, str]]]] = {
    "doctor": ("doctor", {("amenity", "doctors"), ("healthcare", "doctor"), ("amenity", "clinic"), ("healthcare", "clinic"), ("amenity", "hospital"), ("healthcare", "hospital")}),
    "dentist": ("dentist", {("amenity", "dentist"), ("healthcare", "dentist")}),
    "hospital": ("hospital", {("amenity", "hospital"), ("healthcare", "hospital")}),
    "clinic": ("clinic", {("amenity", "clinic"), ("healthcare", "clinic"), ("amenity", "doctors"), ("healthcare", "doctor")}),
    "physiotherapist": ("physiotherapist", {("healthcare", "physiotherapist"), ("amenity", "physiotherapist")}),
    "veterinary": ("veterinary", {("amenity", "veterinary")}),
    "lawyer": ("lawyer", {("office", "lawyer")}),
    "hotel": ("hotel", {("tourism", "hotel"), ("tourism", "guest_house"), ("tourism", "hostel")}),
    "hostel": ("hostel", {("tourism", "hostel"), ("tourism", "guest_house")}),
}


def _nominatim_poi_fallback(lat: float, lon: float, radius_m: int, search_category: str) -> tuple[dict[str, Any], str]:
    """Official OpenStreetMap Nominatim bounded POI fallback when Overpass mirrors time out."""
    rule = _NOMINATIM_POI_RULES.get(search_category)
    q_term = rule[0] if rule else search_category.replace("_", " ")
    allowed = rule[1] if rule else set()
    dlat = radius_m / 111320.0
    dlon = radius_m / (111320.0 * max(0.1, math.cos(math.radians(lat))))
    viewbox = f"{lon - dlon:.5f},{lat + dlat:.5f},{lon + dlon:.5f},{lat - dlat:.5f}"
    rows = _nominatim_search({
        "format": "jsonv2",
        "q": q_term,
        "viewbox": viewbox,
        "bounded": 1,
        "limit": 25,
        "extratags": 1,
        "addressdetails": 1,
    })
    elements: list[dict[str, Any]] = []
    for row in rows:
        cat = str(row.get("category") or row.get("class") or "").lower()
        typ = str(row.get("type") or "").lower()
        extratags = row.get("extratags") if isinstance(row.get("extratags"), dict) else {}
        if allowed and (cat, typ) not in allowed:
            # Also check extratags.healthcare (e.g. amenity=clinic + healthcare=dentist)
            hc = str(extratags.get("healthcare") or "").lower()
            if not (hc and ("healthcare", hc) in allowed):
                continue
        if not row.get("name") or row.get("osm_id") is None:
            continue
        addr = row.get("address") if isinstance(row.get("address"), dict) else {}
        tags: dict[str, Any] = {
            **extratags,
            "name": row.get("name"),
            cat: typ,
        }
        if addr.get("road"):
            tags.setdefault("addr:street", addr["road"])
        if addr.get("suburb") or addr.get("neighbourhood"):
            tags.setdefault("addr:suburb", addr.get("suburb") or addr.get("neighbourhood"))
        if addr.get("city") or addr.get("town") or addr.get("state_district"):
            tags.setdefault("addr:city", addr.get("city") or addr.get("town") or addr.get("state_district"))
        if addr.get("postcode"):
            tags.setdefault("addr:postcode", addr["postcode"])
        if addr.get("state"):
            tags.setdefault("addr:state", addr["state"])
        if extratags.get("mobile") and not tags.get("phone"):
            tags["phone"] = extratags["mobile"]
        try:
            el_lat, el_lon = float(row["lat"]), float(row["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        elements.append({
            "type": str(row.get("osm_type") or "node"),
            "id": row["osm_id"],
            "lat": el_lat,
            "lon": el_lon,
            "tags": tags,
        })
    return {"elements": elements}, dt.datetime.now(dt.timezone.utc).isoformat()


# Each category is a real OSM tag expression. `service` is a generic simulated
# appointment type used only for non-medical, non-travel local services.
CATEGORY_FILTERS: dict[str, tuple[str, ...]] = {
    "dentist": ('nwr["amenity"="dentist"]',),
    "doctor": ('nwr["amenity"="doctors"]', 'nwr["healthcare"="doctor"]'),
    "hospital": ('nwr["amenity"="hospital"]',),
    "clinic": ('nwr["amenity"="clinic"]', 'nwr["healthcare"="clinic"]'),
    "physiotherapist": ('nwr["healthcare"="physiotherapist"]', 'nwr["amenity"="physiotherapist"]'),
    "veterinary": ('nwr["amenity"="veterinary"]',),
    "lawyer": ('nwr["office"="lawyer"]',),
    "hotel": ('nwr["tourism"="hotel"]',),
    "hostel": ('nwr["tourism"="hostel"]',),
    "salon": ('nwr["shop"="beauty"]', 'nwr["shop"="hairdresser"]'),
    "beauty_salon": ('nwr["shop"="beauty"]',),
    "hair_salon": ('nwr["shop"="hairdresser"]',),
    "mechanic": ('nwr["shop"="car_repair"]', 'nwr["craft"="car_repair"]'),
    "car_repair": ('nwr["shop"="car_repair"]', 'nwr["craft"="car_repair"]'),
    "gym": ('nwr["leisure"="fitness_centre"]',),
    "tutor": ('nwr["office"="educational_institution"]', 'nwr["amenity"="language_school"]'),
    "consultant": ('nwr["office"="consulting"]',),
    "plumber": ('nwr["craft"="plumber"]',),
    "electrician": ('nwr["craft"="electrician"]',),
    "computer_repair": ('nwr["shop"="computer"]', 'nwr["craft"="electronics_repair"]'),
    "real_estate": ('nwr["office"="estate_agent"]',),
    "travel_agency": ('nwr["shop"="travel_agency"]',),
    "car_rental": ('nwr["amenity"="car_rental"]',),
    "coworking": ('nwr["office"="coworking"]',),
    "restaurant": ('nwr["amenity"="restaurant"]',),
    "cafe": ('nwr["amenity"="cafe"]',),
    "tailor": ('nwr["shop"="tailor"]',),
    "laundry": ('nwr["shop"="laundry"]', 'nwr["shop"="dry_cleaning"]'),
    "florist": ('nwr["shop"="florist"]',),
    "photographer": ('nwr["shop"="photo"]',),
    "bookstore": ('nwr["shop"="books"]',),
    "car_wash": ('nwr["amenity"="car_wash"]',),
    "pet_grooming": ('nwr["shop"="pet_grooming"]',),
    "locksmith": ('nwr["craft"="locksmith"]',),
    "accountant": ('nwr["office"="accountant"]',),
    "insurance": ('nwr["office"="insurance"]',),
    "optician": ('nwr["shop"="optician"]',),
    "hardware": ('nwr["shop"="hardware"]',),
    "mobile_phone": ('nwr["shop"="mobile_phone"]',),
    "furniture": ('nwr["shop"="furniture"]',),
}

ALIASES = {
    "medical": "doctor", "physician": "doctor", "general physician": "doctor",
    "general practitioner": "doctor", "gp": "doctor", "doctors": "doctor",
    "dental": "dentist", "dental clinic": "dentist",
    "cardiology": "cardiologist", "heart specialist": "cardiologist",
    "dermatology": "dermatologist", "skin specialist": "dermatologist",
    "orthopedic": "orthopaedic", "orthopaedic doctor": "orthopaedic",
    "bone specialist": "orthopaedic", "ent doctor": "ent_specialist",
    "law": "lawyer", "legal": "lawyer", "law firm": "lawyer",
    "hotels": "hotel", "accommodation": "hotel",
    "hairdresser": "hair_salon", "barber": "hair_salon",
    "car mechanic": "mechanic", "auto repair": "mechanic",
    "fitness": "gym", "personal trainer": "gym",
    "repair": "computer_repair", "real estate agent": "real_estate",
    "restaurant": "restaurant", "food": "restaurant",
}
MEDICINE_TERMS = {"medicine", "medicines", "medication", "medications", "pharmacy", "pharmacies",
                  "pharmacist", "chemist", "drugstore", "drugstores", "pharmaceutical"}

HEALTHCARE_CATEGORIES = {
    "doctor", "dentist", "hospital", "clinic", "physiotherapist", "veterinary",
    "cardiologist", "dermatologist", "orthopaedic", "orthopedist", "paediatrician",
    "pediatrician", "neurologist", "ophthalmologist", "psychiatrist", "gynaecologist",
    "gynecologist", "urologist", "ent_specialist",
}
LEGAL_CATEGORIES = {"lawyer"}
HOTEL_CATEGORIES = {"hotel", "hostel"}


def _domain_for_category(category: str) -> str:
    """Return one of Riley's three primary real-world booking domains."""
    if category in HEALTHCARE_CATEGORIES:
        return "healthcare"
    if category in LEGAL_CATEGORIES:
        return "legal"
    if category in HOTEL_CATEGORIES:
        return "hotel"
    return "service"


def _category(value: str) -> str:
    key = re.sub(r"\s+", " ", (value or "").strip().lower().replace("-", " "))
    key = ALIASES.get(key, key.replace(" ", "_"))
    return key


# ---------------------------------------------------------------------------
# Wider free OpenStreetMap searches used only in `lenient` mode (Riley's tool).
# Applied when the strict 10 km search finds nothing. Still real OSM data only.
# ---------------------------------------------------------------------------
def _broad_filters(search_category: str) -> tuple[str, ...]:
    if search_category in ("doctor", "clinic"):
        return ('nwr["amenity"~"^(clinic|doctors|hospital)$"]', 'nwr["healthcare"~"^(doctor|clinic|hospital|centre)$"]')
    if search_category == "dentist":
        return ('nwr["amenity"="dentist"]', 'nwr["healthcare"="dentist"]', 'nwr["name"~"dental|dentist",i]["name"]')
    if search_category == "hospital":
        return ('nwr["amenity"="hospital"]', 'nwr["healthcare"="hospital"]')
    if search_category in ("hotel", "hostel"):
        return ('nwr["tourism"~"^(hotel|guest_house|motel|hostel|apartment)$"]',)
    if search_category == "lawyer":
        return ('nwr["office"="lawyer"]', 'nwr["name"~"advocate|lawyer|law firm|legal",i]["office"]')
    return ()


def _lenient_geocode(postal_code: str, locality: str, country: str) -> list[dict[str, Any]]:
    """Fallback geocoding when 'locality, PIN' cannot be resolved: try the PIN alone, then the locality alone."""
    attempts: list[dict[str, Any]] = []
    if re.fullmatch(r"\d{4,10}", postal_code or ""):
        attempts.append({"format": "jsonv2", "limit": 1, "countrycodes": country, "postalcode": postal_code})
    if locality:
        attempts.append({"format": "jsonv2", "limit": 1, "countrycodes": country, "q": locality})
    for params in attempts:
        try:
            rows = _nominatim_search(params)
        except (httpx.HTTPError, ValueError):
            continue
        if rows:
            return rows[:1]
    return []


def _map_links(name: str | None, address: str | None, lat: Any, lon: Any) -> dict[str, str]:
    """Plain, free map links (no API key)."""
    from urllib.parse import quote_plus
    links: dict[str, str] = {}
    text = " ".join(x for x in (name, address) if x)
    if text:
        links["google_maps_url"] = "https://www.google.com/maps/search/?api=1&query=" + quote_plus(text)
    if lat is not None and lon is not None:
        links["directions_url"] = f"https://www.google.com/maps/dir/?api=1&destination={lat},{lon}"
    return links


# Major airports so city names can be turned into IATA codes for the free search links.
AIRPORT_CODES = {
    "delhi": "DEL", "new delhi": "DEL", "mumbai": "BOM", "bombay": "BOM", "bangalore": "BLR", "bengaluru": "BLR",
    "chennai": "MAA", "kolkata": "CCU", "calcutta": "CCU", "hyderabad": "HYD", "ahmedabad": "AMD", "pune": "PNQ",
    "goa": "GOI", "kochi": "COK", "cochin": "COK", "jaipur": "JAI", "lucknow": "LKO", "guwahati": "GAU",
    "patna": "PAT", "chandigarh": "IXC", "thiruvananthapuram": "TRV", "trivandrum": "TRV", "bhubaneswar": "BBI",
    "nagpur": "NAG", "indore": "IDR", "varanasi": "VNS", "srinagar": "SXR", "amritsar": "ATQ", "ranchi": "IXR",
    "raipur": "RPR", "bhopal": "BHO", "coimbatore": "CJB", "visakhapatnam": "VTZ", "vizag": "VTZ",
    "madurai": "IXM", "mangalore": "IXE", "jammu": "IXJ", "leh": "IXL", "port blair": "IXZ", "dehradun": "DED",
    "udaipur": "UDR", "jodhpur": "JDH", "vadodara": "BDQ", "surat": "STV", "kozhikode": "CCJ", "calicut": "CCJ",
    "tiruchirappalli": "TRZ", "trichy": "TRZ", "imphal": "IMF", "dibrugarh": "DIB", "agartala": "IXA",
    "dubai": "DXB", "abu dhabi": "AUH", "doha": "DOH", "singapore": "SIN", "bangkok": "BKK", "kuala lumpur": "KUL",
    "hong kong": "HKG", "london": "LHR", "new york": "JFK", "paris": "CDG", "frankfurt": "FRA", "toronto": "YYZ",
    "sydney": "SYD", "colombo": "CMB", "kathmandu": "KTM", "dhaka": "DAC",
}


def _airport_code(text: str) -> str | None:
    value = (text or "").strip()
    if re.fullmatch(r"[A-Za-z]{3}", value):
        return value.upper()
    return AIRPORT_CODES.get(re.sub(r"\s+", " ", value.lower()))


def flight_search_links(origin: str, destination: str, departure_date: str,
                        adults: int = 1, return_date: str = "") -> list[dict[str, str]]:
    """Free deep links to public flight search pages. These are links only: Riley never sees fares."""
    from urllib.parse import quote
    o_code, d_code = _airport_code(origin), _airport_code(destination)
    o, d = o_code or (origin or "").strip(), d_code or (destination or "").strip()
    if not o or not d:
        return []
    date_ok = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", departure_date or ""))
    ret_ok = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", return_date or ""))
    adults = max(1, min(int(adults or 1), 9))
    q = f"Flights from {o} to {d}" + (f" on {departure_date}" if date_ok else "") + (f" returning {return_date}" if date_ok and ret_ok else "")
    links = [{"label": "Google Flights", "url": "https://www.google.com/travel/flights?q=" + quote(q)}]
    if o_code and d_code and date_ok:
        ymd = lambda v: v[2:4] + v[5:7] + v[8:10]
        sky = f"https://www.skyscanner.co.in/transport/flights/{o_code.lower()}/{d_code.lower()}/{ymd(departure_date)}/"
        if ret_ok: sky += f"{ymd(return_date)}/"
        links.append({"label": "Skyscanner", "url": sky + f"?adultsv2={adults}"})
        kay = f"https://www.kayak.co.in/flights/{o_code}-{d_code}/{departure_date}/"
        if ret_ok: kay += f"{return_date}/"
        links.append({"label": "Kayak", "url": kay + f"{adults}adults"})
    return links


def _normalise_osm(element: dict[str, Any], category: str, retrieved_at: str | None = None) -> dict[str, Any]:
    tags = element.get("tags") or {}
    center = element.get("center") or {}
    lat = element.get("lat", center.get("lat"))
    lon = element.get("lon", center.get("lon"))
    address_parts = [
        tags.get("addr:housenumber"), tags.get("addr:street"),
        tags.get("addr:suburb") or tags.get("addr:neighbourhood"),
        tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:village"),
        tags.get("addr:postcode"), tags.get("addr:state"),
    ]
    address = ", ".join(str(x).strip() for x in address_parts if x)
    specialty = tags.get("healthcare:speciality") or tags.get("healthcare:specialty") or tags.get("healthcare")
    service_keys = ("healthcare:speciality", "healthcare:specialty", "healthcare", "amenity",
                    "shop", "office", "craft", "leisure", "tourism", "service", "speciality")
    searchable = " ".join(str(tags.get(key, "")) for key in service_keys if tags.get(key)).lower()
    return {
        "id": f"osm:{element.get('type')}:{element.get('id')}",
        "provider_id": str(element.get("id")),
        # `type` is the exact discovered OSM category (doctor/dentist/hotel...).
        # `booking_type` is the canonical Riley domain (healthcare/legal/hotel).
        "type": category,
        "provider_type": category,
        "domain": _domain_for_category(category),
        "booking_type": _domain_for_category(category),
        "name": tags.get("name") or tags.get("brand") or tags.get("operator"),
        "specialty": specialty,
        "address": address or tags.get("addr:full") or tags.get("description"),
        "location": {"latitude": lat, "longitude": lon},
        "phone": tags.get("phone") or tags.get("contact:phone"),
        "website": tags.get("website") or tags.get("contact:website"),
        "opening_hours": tags.get("opening_hours"),
        "rating": None,  # OSM is not a ratings source; never invent one.
        "maps_url": f"https://www.openstreetmap.org/{element.get('type')}/{element.get('id')}",
        "source_url": f"https://www.openstreetmap.org/{element.get('type')}/{element.get('id')}",
        **_map_links(tags.get("name") or tags.get("brand") or tags.get("operator"), address or tags.get("addr:full"), lat, lon),
        "osm_type": element.get("type"),
        "osm_id": str(element.get("id")),
        "data_source": "OpenStreetMap",
        "attribution": "© OpenStreetMap contributors",
        "retrieved_at": retrieved_at or dt.datetime.now(dt.timezone.utc).isoformat(),
        "is_real_directory_listing": True,
        "data_is_live_business_info": True,
        "service_tags": searchable,
        "availability_is_simulated": True,
    }



def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two coordinates, in kilometres."""
    radius = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))

def _persist_search(payload: dict[str, Any]) -> None:
    """Persist the search snapshot in Supabase (queued asynchronously for low latency)."""
    try:
        from app.db.supabase_client import repo
        if hasattr(repo, "save_provider_search"):
            if hasattr(repo, "client"):
                from app.db.async_logger import audit_queue
                audit_queue.submit(lambda: repo.save_provider_search(payload), label="save_provider_search")
            else:
                repo.save_provider_search(payload)
    except Exception:
        return


def search_real_places(category: str, postal_code: str, query: str = "", limit: int = 8,
                       country_code: str | None = None, radius_m: int = 10000,
                       locality: str = "", lenient: bool = False) -> dict:
    """Search named OSM listings around an Indian PIN or a city/locality."""
    requested_category = (category or "").strip().lower()
    if requested_category in MEDICINE_TERMS:
        return {"error": "Medicine and pharmacy discovery is out of scope for Riley. Riley can help find licensed healthcare providers instead."}
    category = _category(category)
    requested_provider_type = category
    # Specialist searches use the OSM doctor feature class and then match only
    # source-supplied speciality tags. Never infer a specialty from a name.
    specialty_aliases = {
        "cardiologist": ("cardiology", "cardiologist"),
        "dermatologist": ("dermatology", "dermatologist"),
        "orthopaedic": ("orthopaedics", "orthopedic", "orthopaedic"),
        "orthopedist": ("orthopaedics", "orthopedic", "orthopaedic"),
        "paediatrician": ("paediatrics", "pediatrics", "paediatric"),
        "pediatrician": ("paediatrics", "pediatrics", "pediatric"),
        "neurologist": ("neurology", "neurologist"),
        "ophthalmologist": ("ophthalmology", "ophthalmologist"),
        "psychiatrist": ("psychiatry", "psychiatrist"),
        "gynaecologist": ("gynaecology", "gynecology", "gynaecologist"),
        "gynecologist": ("gynaecology", "gynecology", "gynecologist"),
        "urologist": ("urology", "urologist"),
        "ent_specialist": ("otorhinolaryngology", "ent", "ear nose throat"),
    }
    required_specialty_terms = specialty_aliases.get(category, ())
    search_category = "doctor" if required_specialty_terms else category
    filters = CATEGORY_FILTERS.get(search_category)
    generic_search = filters is None
    if generic_search:
        # Free-text fallback covers additional OSM-mapped local business types.
        category = category or "service"
        filters = (
            'nwr(around:{radius},{lat},{lon})["name"]["shop"];',
            'nwr(around:{radius},{lat},{lon})["name"]["office"];',
            'nwr(around:{radius},{lat},{lon})["name"]["craft"];',
            'nwr(around:{radius},{lat},{lon})["name"]["amenity"];',
            'nwr(around:{radius},{lat},{lon})["name"]["leisure"];',
            'nwr(around:{radius},{lat},{lon})["name"]["tourism"];',
            'nwr(around:{radius},{lat},{lon})["name"]["healthcare"];',
        )
    postal_query = (postal_code or "").strip()
    locality = (locality or "").strip()
    healthcare_categories = HEALTHCARE_CATEGORIES
    if category in healthcare_categories and (country_code or settings.default_country_code or "IN").upper() == "IN":
        if not re.fullmatch(r"[1-9]\d{5}", postal_query):
            return {"error": "Please provide a valid postal code: Indian healthcare discovery requires an exact six-digit PIN code."}
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,'-]{1,159}", locality) or re.fullmatch(r"\d{6}", locality):
            return {"error": "Please provide the locality or neighbourhood after the six-digit PIN code."}
    elif (country_code or settings.default_country_code or "IN").upper() == "IN" and re.fullmatch(r"[1-9]\d{5}", postal_query) and not locality:
        return {"error": "Please provide the locality or neighbourhood for this PIN code before I search nearby listings."}
    elif not re.fullmatch(r"[A-Za-z0-9 ,.'-]{3,80}", postal_query):
        return {"error": "Please provide a valid postal code, PIN, city or locality."}
    country = (country_code or settings.default_country_code or "IN").strip().lower()
    if not re.fullmatch(r"[a-z]{2}", country):
        return {"error": "Country code must be a two-letter ISO code."}
    t_search_start = time.perf_counter()
    location_query = ", ".join(part for part in (locality, postal_query) if part)
    retrieval_strategy = "overpass_primary"
    try:
        geo_params = {"format": "jsonv2", "limit": 5 if locality else 1, "countrycodes": country}
        if locality:
            # Resolve the specific neighbourhood inside the supplied PIN/postcode.
            geo_params["q"] = location_query
        elif re.fullmatch(r"\d{4,10}", postal_query):
            geo_params["postalcode"] = postal_query
        else:
            geo_params["q"] = postal_query
        matches = _nominatim_search(geo_params)
        geocode_fallback = False
        if not matches and lenient:
            matches = _lenient_geocode(postal_query, locality, country)
            geocode_fallback = bool(matches)
        if not matches:
            return {"error": f"I could not locate '{location_query}'. Try another PIN code, city or nearby locality."}
        if locality:
            locality_key = locality.casefold()
            matches = [row for row in matches if locality_key in str(row.get("display_name", "")).casefold()]
            if not matches and lenient:
                matches = _lenient_geocode(postal_query, locality, country)
                geocode_fallback = bool(matches)
            if not matches:
                return {"error": f"I could not verify that {locality} belongs to PIN {postal_query}. Please confirm the locality or PIN."}
            # Prefer explicit postcode matches. If multiple distinct localities
            # still match, stop and ask the user to disambiguate instead of
            # silently choosing the first geocoder result.
            postal_matches = [row for row in matches
                              if str((row.get("address") or {}).get("postcode", "")).replace(" ", "") == postal_query]
            if postal_matches:
                matches = postal_matches
            unique = {str(row.get("display_name") or ""): row for row in matches}
            if len(unique) > 1:
                return {
                    "needs_location_confirmation": True,
                    "data_source": "Nominatim",
                    "postal_code": postal_query,
                    "locality": locality,
                    "candidates": list(unique.keys())[:5],
                    "message": "I found multiple places matching that locality and PIN. Please confirm the exact locality/address before I search nearby providers.",
                }
        lat, lon = float(matches[0]["lat"]), float(matches[0]["lon"])
        resolved_location = str(matches[0].get("display_name") or location_query)
        def _collect(radius: int, filters: tuple) -> tuple:
            clauses = "\n".join(
                f"  {selector.format(radius=radius, lat=lat, lon=lon)}" if "{radius}" in selector
                else f"  {selector}(around:{radius},{lat},{lon});"
                for selector in filters
            )
            overpass_query = f"""[out:json][timeout:10];
    (
    {clauses}
    );
    out center tags;"""
            payload, overpass_fetched_at, overpass_cache_hit, strat = _hedged_osm_fetch(
                overpass_query, lat, lon, radius, search_category, lenient=lenient
            )
            results = [_normalise_osm(item, search_category, overpass_fetched_at)
                       for item in payload.get("elements", [])]
            deduplicated: dict[str, dict[str, Any]] = {}
            for item in results:
                if item.get("name") and item.get("id"):
                    deduplicated[item["id"]] = item
            results = list(deduplicated.values())
            # Preserve the requested specialty/provider type separately from the
            # underlying OSM feature class. Specialist claims require matching tags.
            for item in results:
                item["provider_type"] = requested_provider_type
                item["domain"] = _domain_for_category(requested_provider_type)
                item["booking_type"] = _domain_for_category(requested_provider_type)
                if required_specialty_terms:
                    tagged_specialty = str(item.get("specialty") or "").lower().replace("_", " ")
                    item["requested_specialty_verified_in_listing"] = any(
                        term in tagged_specialty for term in required_specialty_terms
                    )
            if required_specialty_terms:
                # Do not present a general doctor as a specialist unless the
                # source record explicitly carries a matching specialty tag.
                results = [item for item in results if item.get("requested_specialty_verified_in_listing")]
            # Apply a second independent distance check instead of trusting the remote
            # Overpass filter alone. Records without coordinates cannot be verified.
            located = []
            for item in results:
                coords = item.get("location") or {}
                try:
                    distance = _haversine_km(lat, lon, float(coords["latitude"]), float(coords["longitude"]))
                except (KeyError, TypeError, ValueError):
                    continue
                if distance <= radius / 1000.0:
                    item["distance_km"] = round(distance, 2)
                    located.append(item)
            results = located
            search_term = ((query or "").strip() or (requested_category.replace("_", " ").replace(" shop", "") if generic_search else "")).lower()
            # Never expose pharmacies through the generic business catch-all.
            results = [item for item in results if not any(
                term in (item.get("service_tags") or "").lower()
                for term in ("pharmacy", "chemist", "drugstore")
            )]
            if search_term:
                terms = [term for term in re.split(r"\W+", search_term) if len(term) > 1]
                for item in results:
                    source_haystack = " ".join(str(item.get(k) or "") for k in ("specialty", "service_tags")).lower().replace("_", " ")
                    display_haystack = " ".join(str(item.get(k) or "") for k in ("name", "address", "specialty", "service_tags")).lower().replace("_", " ")
                    item["query_match"] = bool(terms) and all(term in display_haystack for term in terms)
                    # A provider name/address match is not proof of a treatment or specialty.
                    item["requested_service_verified_in_listing"] = bool(terms) and all(term in source_haystack for term in terms)
                # Keep general providers visible if no listing explicitly describes
                # the requested service, but never imply that they offer it.
                if generic_search:
                    results = [item for item in results if item.get("query_match")]
                for item in results:
                    item.update(score_osm_provider(item, has_query=True))
                results.sort(key=lambda item: (not item.get("query_match", False), -item.get("ranking_score", 0.0), item.get("distance_km", 999.0), item["name"].lower()))
            else:
                for item in results:
                    item.update(score_osm_provider(item, has_query=False))
                results.sort(key=lambda item: (-item.get("ranking_score", 0.0), item.get("distance_km", 999.0), item["name"].lower()))
            results = results[:max(1, min(int(limit), 15))]
            return results, overpass_fetched_at, overpass_cache_hit, strat

        radius_used, search_widened = 10000, False
        results, overpass_fetched_at, overpass_cache_hit, retrieval_strategy = _collect(radius_used, filters)
        if not results and lenient:
            broad = _broad_filters(search_category)
            if broad:
                results, overpass_fetched_at, overpass_cache_hit, retrieval_strategy = _collect(25000, broad)
                if results:
                    radius_used, search_widened = 25000, True
    except httpx.HTTPStatusError as exc:
        return {"error": f"OpenStreetMap service returned HTTP {exc.response.status_code}. Please retry later."}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {"error": "Could not reach the free OpenStreetMap search services. Please retry in a moment."}

    for place in results:
        place.pop("service_tags", None)
        # Only actual returned OSM entities enter the session's selectable
        # resource registry; no fictional/demo providers are seeded.
        try:
            from app.booking_calendar import register_real_resource
            register_real_resource({
                "id": place["id"],
                "type": place["booking_type"],
                "name": place["name"],
                "location": place.get("address") or location_query,
                "price": None,
                "currency": None,
                "duration_minutes": 30,
                "capacity": 1,
                "provider_category": category,
                "provider": place,
            })
        except Exception:
            pass
    result = {
        "booking_type": _domain_for_category(requested_provider_type),
        "domain": _domain_for_category(requested_provider_type),
        "provider_type": requested_provider_type,
        "category": requested_provider_type, "search_area": location_query,
        "resolved_location": resolved_location,
        "search_center": {"latitude": lat, "longitude": lon},
        "data_source": "OpenStreetMap",
        "attribution": "© OpenStreetMap contributors",
        "fetched_at": overpass_fetched_at,
        "cache_hit": overpass_cache_hit,
        "retrieval_strategy": retrieval_strategy,
        "retrieval_latency_ms": round((time.perf_counter() - t_search_start) * 1000.0, 2),
        "count": len(results), "results": results,
        "radius_km": radius_used / 1000,
        "search_widened": search_widened,
        "location_approximate": geocode_fallback,
        "ratings_available": False,
        "important": (
            "These are named OpenStreetMap directory listings. OSM may be incomplete or outdated and does not verify licenses, "
            "specialty coverage, current opening status, prices, inventory or appointment slots. Ratings are not supplied by this source. "
            "If the requested treatment/service is not explicitly tagged, its availability is unverified. Any Riley calendar entry is simulated; "
            "no provider is contacted and no external booking is made."
        ),
    }
    _persist_search({"category": requested_provider_type, "location_query": location_query, "query": query,
                     "data_source": "OpenStreetMap", "result_count": len(results), "results": results})
    return result



def search_real_flights(origin: str, destination: str, departure_date: str,
                        adults: int = 1, currency: str = "INR", return_date: str = "",
                        cabin_class: str = "ECONOMY") -> dict:
    """Free mode: no open data source offers dependable live fares, schedules or seats.

    Riley never scrapes booking sites or invents flight offers. Instead it returns
    ordinary public search-page links so the user can see real, live fares themselves.
    """
    links = flight_search_links(origin, destination, departure_date, adults, return_date)
    return {
        "error": (
            "Live flight schedules and fares are not available in Riley's free open-source mode, and Riley will not invent "
            "any airline, time or price. Tell the user to open the search links shown on screen to see real live fares."
        ),
        "setup_required": False,
        "live_flight_search": False,
        "data_source": None,
        "paid_api_dependency": False,
        "origin_code": _airport_code(origin),
        "destination_code": _airport_code(destination),
        "departure_date": departure_date,
        "return_date": return_date or None,
        "search_links": links,
    }



def search_csv_hotels(postal_code: str, guest_count: int, rating_preference: float = 0.0, limit: int = 12) -> dict:
    """Search the user-supplied NCR hotel CSV. No hotel inventory is implied.

    The source CSV contains PIN codes but no property coordinates. Therefore this
    fast path returns hotels in the exact requested PIN only; it deliberately does
    not claim that a 10 km radius has been verified. A true radius requires
    geocoded coordinates for each property or PIN centroid.
    """
    import csv, hashlib, random
    from pathlib import Path
    pin = str(postal_code or '').strip()
    if not re.fullmatch(r'[1-9]\d{5}', pin):
        return {'error': 'Please provide a valid six-digit Indian PIN code.'}
    try:
        guests = int(guest_count)
    except (TypeError, ValueError):
        guests = 0
    if not 1 <= guests <= 20:
        return {'error': 'Please provide a guest count between 1 and 20.'}
    try:
        rating_min = float(rating_preference or 0)
    except (TypeError, ValueError):
        return {'error': 'Rating preference must be between 0 and 5.'}
    if not 0 <= rating_min <= 5:
        return {'error': 'Rating preference must be between 0 and 5.'}
    path = Path(__file__).resolve().parent.parent / 'data_hotels_ncr.csv'
    t_hotel_start = time.perf_counter()
    try:
        mtime = path.stat().st_mtime
        with _hotel_csv_lock:
            if _hotel_csv_cache.get('mtime') != mtime:
                by_pin: dict[str, list[dict[str, Any]]] = {}
                with path.open(encoding='utf-8-sig', newline='') as f:
                    for raw_row in csv.DictReader(f):
                        rpin = str(raw_row.get('pincode') or '').strip()
                        rname = str(raw_row.get('name') or '').strip()
                        if not rpin or not rname:
                            continue
                        try:
                            rrat = float(raw_row.get('rating') or 0)
                        except (TypeError, ValueError):
                            rrat = 0.0
                        by_pin.setdefault(rpin, []).append({'name': rname, 'pincode': rpin, 'rating': rrat})
                _hotel_csv_cache['mtime'] = mtime
                _hotel_csv_cache['by_pin'] = by_pin
            pin_rows = list(_hotel_csv_cache['by_pin'].get(pin, ()))
    except Exception as exc:
        return {'error': f'Hotel dataset could not be read ({type(exc).__name__}).'}
    matches = []
    for row in pin_rows:
        row_pin = row['pincode']
        name = row['name']
        rating = row['rating']
        if rating < rating_min:
            continue
        # Stable sample price per property and guest count, not a real quote.
        seed = int(hashlib.sha256((name + '|' + row_pin + '|' + str(guests)).encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)
        rooms = max(1, (guests + 1) // 2)
        room_type = 'Standard room' if guests <= 2 else ('Family room / 2 rooms recommended' if guests <= 4 else f'{rooms} rooms suggested')
        item = {
            'id': 'csvhotel:' + hashlib.sha256((name + '|' + row_pin).encode()).hexdigest()[:16],
            'type': 'hotel', 'booking_type': 'hotel', 'provider_type': 'hotel', 'name': name,
            'location': f'PIN {row_pin}', 'postal_code': row_pin, 'rating': rating,
            'distance_km': None, 'distance_label': 'Same PIN code; exact property distance is not in the CSV',
            'guest_count': guests, 'suggested_room': room_type, 'rooms_suggested': rooms,
            'price': rng.randint(1200, 6500) * rooms, 'currency': 'INR',
            'price_label': 'Sample estimate per night only; not a hotel quote',
            'data_source': 'User-supplied ncr_data_v2.csv', 'actual_availability_verified': False,
            'source_file': 'data_hotels_ncr.csv',
        }
        item.update(score_csv_provider(item, prior_mean=4.22))
        matches.append(item)
    matches.sort(key=lambda x: (-x['rating'], x['name'].casefold()))
    from app.booking_calendar import register_real_resource
    for item in matches:
        register_real_resource({**item, 'capacity': 1, 'duration_minutes': 1440, 'provider': item})
    shown = matches[:max(1, min(int(limit), 20))]
    return {
        'category': 'hotel', 'postal_code': pin, 'guest_count': guests, 'rating_minimum': rating_min,
        'radius_km': None, 'radius_verified': False,
        'radius_notice': 'The supplied CSV has PIN codes but no hotel coordinates or street addresses. These are exact-PIN matches; a 10 km distance cannot be verified from this file alone.',
        'data_source': 'User-supplied ncr_data_v2.csv', 'count': len(matches), 'options': shown,
        'retrieval_strategy': 'indexed_memory_csv',
        'retrieval_latency_ms': round((time.perf_counter() - t_hotel_start) * 1000.0, 2),
        'price_notice': 'Generated sample estimates only; not actual hotel pricing.',
        'availability_notice': 'Room inventory is not in the CSV and is not verified.',
    }
