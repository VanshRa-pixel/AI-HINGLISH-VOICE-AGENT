"""Turn agent tool results into small structured 'cards' the web UI can show next to the chat reply.

Only data the tools actually returned is used - nothing is invented here.
"""
from __future__ import annotations

from typing import Any

PROVIDER_LIMIT = 6


def _provider_item(p: dict) -> dict:
    return {k: p.get(k) for k in (
        "name", "address", "phone", "website", "opening_hours", "distance_km", "specialty",
        "google_maps_url", "directions_url", "maps_url", "id", "provider_type", "ranking_score") if p.get(k) not in (None, "")}


def build_cards(tool_name: str, args: dict | None, result: Any) -> list[dict]:
    args, cards = args or {}, []
    if not isinstance(result, dict):
        return cards
    if tool_name == "search_real_local_providers":
        items = [_provider_item(p) for p in (result.get("results") or [])[:PROVIDER_LIMIT]]
        if items:
            note = "Real listings from OpenStreetMap (free, community-maintained) – phone numbers and hours may be missing or outdated."
            if result.get("search_widened"):
                note += f" Nothing was found within 10 km, so I searched up to {int(result.get('radius_km') or 25)} km."
            if result.get("location_approximate"):
                note += " The exact locality could not be found, so the centre of the PIN code area was used."
            cards.append({
                "type": "providers",
                "title": f"{str(result.get('provider_type') or args.get('category') or 'Places').replace('_', ' ').title()} near {result.get('search_area') or 'you'}",
                "items": items, "total": result.get("count", len(items)), "source": result.get("data_source"),
                "retrieval_strategy": result.get("retrieval_strategy"),
                "retrieval_latency_ms": result.get("retrieval_latency_ms"),
                "note": note})
        elif result.get("count") == 0:
            cards.append({"type": "empty", "title": "No listings found",
                          "note": "OpenStreetMap has no matching named listings here. It is community-maintained, so coverage varies by area – "
                                  "try a nearby locality or PIN."})
    elif tool_name == "search_csv_hotels":
        options = result.get("options") or []
        if options:
            cards.append({
                "type": "providers", "title": f"Hotels in PIN {result.get('postal_code', args.get('postal_code', ''))}",
                "items": [{"name": x.get("name"), "rating": x.get("rating"),
                           "location": x.get("location"), "price": x.get("price"),
                           "currency": x.get("currency", "INR"),
                           "price_label": x.get("price_label"),
                           "suggested_room": x.get("suggested_room"),
                           "ranking_score": x.get("ranking_score"),
                           "resource_id": x.get("id")} for x in options],
                "total": result.get("count", len(options)), "source": result.get("data_source"),
                "retrieval_strategy": result.get("retrieval_strategy"),
                "retrieval_latency_ms": result.get("retrieval_latency_ms"),
                "note": result.get("radius_notice", "Exact-PIN matches only") + " " + result.get("price_notice", "")})
        elif not result.get("error"):
            cards.append({"type":"empty", "title":"No hotels match this PIN and rating",
                          "note":"Try a lower minimum rating or another PIN code."})
    elif tool_name == "search_csv_dentists":
        options = result.get("options") or []
        if options:
            cards.append({
                "type": "providers", "title": f"Dentists in PIN {result.get('postal_code', args.get('postal_code', ''))}",
                "items": [{"name": x.get("name"), "rating": x.get("rating"), "location": x.get("location"),
                           "ranking_score": x.get("ranking_score"),
                           "resource_id": x.get("id")} for x in options],
                "total": result.get("count", len(options)), "source": result.get("data_source"),
                "retrieval_strategy": result.get("retrieval_strategy"),
                "retrieval_latency_ms": result.get("retrieval_latency_ms"),
                "note": result.get("radius_notice", "Exact-PIN matches only")})
        elif not result.get("error"):
            cards.append({"type": "empty", "title": "No dentists match this PIN and rating",
                          "note": "Try a lower minimum rating or another PIN code."})
    elif tool_name == "search_real_flights":
        links = result.get("search_links") or []
        if links:
            route = f"{result.get('origin_code') or args.get('origin', '')} → {result.get('destination_code') or args.get('destination', '')}"
            cards.append({"type": "flights", "title": f"Flights {route} · {args.get('departure_date', '')}".strip(" ·"),
                          "links": links,
                          "note": "Riley can't see live fares for free. These open public flight-search pages with your route and date filled in."})
    elif tool_name == "create_calendar_booking" and result.get("status") == "demo_confirmed" and result.get("booking_id"):
        cards.append({"type": "booking", "title": result.get("resource") or "Booking saved",
                      "start_at": result.get("start_at"), "end_at": result.get("end_at"),
                      "booking_id": result["booking_id"], "booking_type": result.get("booking_type"),
                      "ics_url": f"/api/bookings/{result['booking_id']}/ics",
                      "calendar_saved": True,
                      "note": "Saved to Riley's calendar (simulated) – the provider was not contacted."})
    return cards
