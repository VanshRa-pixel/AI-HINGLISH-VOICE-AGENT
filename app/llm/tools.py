"""
Tool definitions (JSON schema, OpenAI/Ollama-compatible "tools" format)
and their Python implementations. The LLM engine calls `execute_tool`
after the model emits a tool_call; results are fed back into the
conversation and logged to Supabase by the session manager.
"""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo
from typing import Any

from app.db.supabase_client import repo
from app.kb.knowledge_loader import kb
from app.booking_calendar import calendar_service

SLOT_STEP_MINUTES = 15


# =========================================================
# Tool schemas (passed to the LLM as `tools=[...]`)
# =========================================================
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": (
                "Check available appointment slots for a given service on a given date. "
                "Returns a list of open time slots for eligible staff members."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {
                        "type": "string",
                        "description": "Name of the service, e.g. 'Dental Cleaning'",
                    },
                    "date": {
                        "type": "string",
                        "description": "Date in YYYY-MM-DD format",
                    },
                    "preferred_staff_name": {
                        "type": "string",
                        "description": "Optional preferred staff/doctor name",
                    },
                },
                "required": ["service_name", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Book a new appointment for the current customer.",
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {"type": "string"},
                    "staff_id": {"type": "string", "description": "Staff id chosen from availability results"},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                    "time": {"type": "string", "description": "HH:MM 24h format"},
                    "customer_full_name": {"type": "string", "description": "Customer's full name, if not on file"},
                },
                "required": ["service_name", "staff_id", "date", "time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_appointment",
            "description": "Cancel an existing appointment for the current customer.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Approximate date of the appointment, YYYY-MM-DD"},
                    "appointment_id": {"type": "string", "description": "Exact appointment id, if already known"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_appointment",
            "description": "Move an existing appointment to a new date/time.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Original approximate date, YYYY-MM-DD"},
                    "appointment_id": {"type": "string"},
                    "new_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "new_time": {"type": "string", "description": "HH:MM 24h"},
                },
                "required": ["new_date", "new_time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_policy_or_faq",
            "description": "Answer a question about clinic policies, hours, location, or FAQ using the knowledge base.",
            "parameters": {
                "type": "object",
                "properties": {"topic": {"type": "string", "description": "What the customer is asking about"}},
                "required": ["topic"],
            },
        },
    },

    {
        "type": "function",
        "function": {
            "name": "search_booking_options",
            "description": "Legacy local demo catalog only. Do not use for real-world discovery; use search_real_local_providers or search_real_flights instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_type": {"type": "string", "enum": ["healthcare", "legal", "hotel", "service", "flight"]},
                    "query": {"type": "string", "description": "Specialty, provider name, airline, hotel or room type; optional"},
                    "location": {"type": "string", "description": "City/origin; optional"},
                    "destination": {"type": "string", "description": "Flight destination; optional"},
                    "guest_count": {"type": "integer", "minimum": 1, "description": "Number of guests for hotel room matching; optional. Filters out rooms too small for the group."}
                },
                "required": ["booking_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "check_calendar_availability",
            "description": "Check Riley's SIMULATED calendar availability for an exact resource ID returned by a real search. Doctors and dentists share the healthcare domain; lawyers use legal; hotels use hotel. This never reflects provider inventory. Healthcare/legal appointments need date; hotels need check-in and check-out.",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_type": {"type": "string", "enum": ["healthcare", "legal", "hotel", "service", "flight"]},
                    "resource_id": {"type": "string", "description": "Exact id returned by search_real_local_providers or search_real_flights"},
                    "date": {"type": "string", "description": "YYYY-MM-DD; appointment date, flight date or room check-in"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD checkout date for rooms; otherwise empty"}
                },
                "required": ["booking_type", "resource_id", "date"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_calendar_booking",
            "description": "Create a SIMULATED calendar entry in Riley's own calendar only for an exact resource ID from a real search, after checking simulated availability and receiving explicit user confirmation. Doctors and dentists both use booking_type healthcare; lawyers use legal; hotels use hotel. NEVER books with a real provider, reserves inventory, issues tickets or charges money.",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_type": {"type": "string", "enum": ["healthcare", "legal", "hotel", "service", "flight"]},
                    "resource_id": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                    "time": {"type": "string", "description": "HH:MM for appointments; empty for flights/rooms"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD checkout date for rooms"},
                    "details": {"type": "string", "description": "Optional traveller count, guest count, or notes"}
                },
                "required": ["booking_type", "resource_id", "date"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_real_local_providers",
            "description": "Find REAL nearby businesses and service providers from OpenStreetMap. Riley has three primary booking domains: healthcare (doctors, dentists, hospitals, clinics and source-tagged specialists), legal (lawyers and law firms), and hotel (hotels and hostels). Doctors and dentists remain distinct provider_type values but share one healthcare booking workflow, calendar type and database category. Also supports other local services. Medicines and pharmacies are out of scope. Ask for a PIN/postal code and confirmed locality first. This returns real directory listings, NOT independently verified licences, specialty coverage or provider appointment availability.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "A provider type to discover, such as doctor, dentist, hospital, clinic, cardiologist, dermatologist, orthopaedic, lawyer, hotel, hostel, salon, mechanic, gym, tutor, plumber, electrician, restaurant or cafe. Doctors and dentists both belong to the healthcare booking domain. Specialist results are returned only when OSM source tags explicitly support that specialty. Do not search medicines or pharmacies."},
                    "postal_code": {"type": "string", "description": "User PIN/postal code. For Indian addresses this is the 6-digit PIN."},
                    "locality": {"type": "string", "description": "The neighbourhood/locality the user confirms after giving the PIN/postal code. Required for nearby doctor/dentist/clinic searches."},
                    "query": {"type": "string", "description": "Optional specialty, service, treatment or preference. If not present in source tags, do not claim it is offered."}
                },
                "required": ["category", "postal_code", "locality"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_csv_hotels",
            "description": "Search the user's supplied NCR hotel CSV. Ask guest count first, then PIN, then minimum rating. Returns actual names and CSV ratings for matching PIN records, with sample-only prices. The CSV has no coordinates, so do not claim a verified 10 km radius or actual room availability.",
            "parameters": {"type":"object", "properties": {
                "postal_code":{"type":"string","description":"Six-digit Indian PIN code"},
                "guest_count":{"type":"integer","minimum":1,"maximum":20},
                "rating_preference":{"type":"number","minimum":0,"maximum":5}
            }, "required":["postal_code","guest_count","rating_preference"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_csv_dentists",
            "description": "Search the user's supplied Delhi dentist list (stored in Riley's database). Ask PIN first, then minimum rating. Returns real clinic names and ratings for that exact PIN; booking_type for these results is healthcare, provider_type dentist. The list has no addresses, phone numbers or availability, so never claim them. Use this BEFORE search_real_local_providers for dentists; only if it returns zero options fall back to search_real_local_providers.",
            "parameters": {"type":"object", "properties": {
                "postal_code":{"type":"string","description":"Six-digit Indian PIN code"},
                "rating_preference":{"type":"number","minimum":0,"maximum":5}
            }, "required":["postal_code","rating_preference"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_real_flights",
            "description": "Free mode has no live flight data (no dependable free source exists). This tool returns public search-page links (Google Flights, Skyscanner, Kayak) for the route and date so the user can see real live fares. Never invent flight schedules, airlines, fares or availability; tell the user to open the links shown on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "Origin city or airport, e.g. Delhi or DEL"},
                    "destination": {"type": "string", "description": "Destination city or airport, e.g. Mumbai or BOM"},
                    "departure_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "adults": {"type": "integer", "minimum": 1, "maximum": 9},
                    "return_date": {"type": "string", "description": "Optional return date YYYY-MM-DD for round trips"},
                    "cabin_class": {"type": "string", "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"]}
                },
                "required": ["origin", "destination", "departure_date"]
            }
        }
    }
]


# Keep old appointment functions callable for migration/tests, but do not expose
# the dummy catalog/legacy appointment tools to Riley's model. New sessions use
# real provider discovery plus the explicitly simulated calendar.
TOOL_SCHEMAS = [
    item for item in TOOL_SCHEMAS
    if item.get("function", {}).get("name") not in {
        "check_availability", "book_appointment", "cancel_appointment",
        "reschedule_appointment", "search_booking_options", "lookup_policy_or_faq",
    }
]


# =========================================================
# Implementations
# =========================================================
def _timezone() -> ZoneInfo:
    try:
        return ZoneInfo(settings.default_timezone)
    except Exception:
        return ZoneInfo("Asia/Kolkata")


def _parse_dt(date_str: str, time_str: str, tz=None) -> dt.datetime:
    """Parse a local clinic date/time into an aware datetime."""
    parsed_date = dt.date.fromisoformat(date_str)
    parsed_time = dt.time.fromisoformat(time_str)
    if parsed_time.second or parsed_time.microsecond:
        raise ValueError("Time must use HH:MM format")
    return dt.datetime.combine(parsed_date, parsed_time, tzinfo=tz or _timezone())


def _day_bounds(date_str: str) -> tuple[str, str]:
    day = dt.date.fromisoformat(date_str)
    tz = _timezone()
    start = dt.datetime.combine(day, dt.time.min, tzinfo=tz).astimezone(dt.timezone.utc)
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=tz).astimezone(dt.timezone.utc)
    return start.isoformat(), end.isoformat()


def _as_aware(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


def _validate_date_not_past(date_str: str) -> None:
    date_value = dt.date.fromisoformat(date_str)
    if date_value < dt.datetime.now(_timezone()).date():
        raise ValueError("Please choose today or a future date.")


def _generate_slots(staff: dict, date_str: str, duration_min: int, booked: list[dict]) -> list[str]:
    weekday = dt.date.fromisoformat(date_str).strftime("%A").lower()
    hours = staff.get("working_hours", {}).get(weekday)
    if not hours or hours.lower() == "closed":
        return []
    start_str, end_str = hours.split("-")
    day_start = _parse_dt(date_str, start_str)
    day_end = _parse_dt(date_str, end_str)
    booked_ranges = [(_as_aware(b["start_time"]), _as_aware(b["end_time"])) for b in booked]
    slots = []
    cur = day_start
    step = dt.timedelta(minutes=SLOT_STEP_MINUTES)
    duration = dt.timedelta(minutes=duration_min)
    now_local = dt.datetime.now(_timezone())
    while cur + duration <= day_end:
        end = cur + duration
        overlap = any(cur < b_end.astimezone(_timezone()) and end > b_start.astimezone(_timezone()) for b_start, b_end in booked_ranges)
        if not overlap and cur >= now_local:
            slots.append(cur.strftime("%H:%M"))
        cur += step
    return slots

def check_availability(service_name: str, date: str, preferred_staff_name: str | None = None) -> dict:
    try:
        _validate_date_not_past(date)
    except (ValueError, TypeError):
        return {"error": "Invalid date. Use YYYY-MM-DD and choose today or a future date."}
    service = kb.find_service_by_name(service_name)
    if not service:
        return {"error": f"Unknown service '{service_name}'. Ask the caller to choose a listed service."}

    eligible_staff = kb.staff_for_service(service["id"])
    if preferred_staff_name:
        name_lower = preferred_staff_name.strip().lower()
        eligible_staff = [s for s in eligible_staff if name_lower in s["name"].lower()]
        if not eligible_staff:
            return {"service": service["name"], "date": date, "available": False,
                    "message": f"No staff member matching '{preferred_staff_name}' can provide this service."}

    results = []
    day_start, day_end = _day_bounds(date)
    for staff in eligible_staff:
        booked = repo.get_booked_appointments(staff["id"], day_start, day_end)
        slots = _generate_slots(staff, date, service["duration_minutes"], booked)
        if slots:
            results.append({"staff_id": staff["id"], "staff_name": staff["name"], "available_slots": slots})

    if not results:
        return {"service": service["name"], "date": date, "available": False, "message": "No open slots found for that date."}
    return {"service": service["name"], "date": date, "available": True, "timezone": kb.company_info.get("timezone", "UTC"), "options": results}

def book_appointment(
    service_name: str,
    staff_id: str,
    date: str,
    time: str,
    customer_full_name: str | None = None,
    *,
    customer_id: str,
    call_id: str,
) -> dict:
    service = kb.find_service_by_name(service_name)
    if not service:
        return {"error": f"Unknown service '{service_name}'"}
    staff = kb.get_staff(staff_id)
    if not staff:
        return {"error": f"Unknown staff id '{staff_id}'"}
    if service["id"] not in staff.get("services", []):
        return {"error": f"{staff['name']} is not qualified for {service['name']}. Check availability again."}

    try:
        _validate_date_not_past(date)
        start = _parse_dt(date, time)
    except (ValueError, TypeError):
        return {"error": "Invalid date or time. Use a future date in YYYY-MM-DD and time in HH:MM format."}
    if start.minute % SLOT_STEP_MINUTES != 0:
        return {"error": f"Appointment times must be in {SLOT_STEP_MINUTES}-minute increments."}

    weekday = start.strftime("%A").lower()
    hours = staff.get("working_hours", {}).get(weekday)
    if not hours or hours.lower() == "closed":
        return {"error": f"{staff['name']} does not work on that day."}
    opening_str, closing_str = hours.split("-")
    opening, closing = _parse_dt(date, opening_str), _parse_dt(date, closing_str)
    end = start + dt.timedelta(minutes=service["duration_minutes"])
    if start < opening or end > closing:
        return {"error": f"That appointment falls outside {staff['name']}'s working hours. Check availability for a valid slot."}
    if start < dt.datetime.now(_timezone()):
        return {"error": "That time is in the past. Please choose a future slot."}

    day_start, day_end = _day_bounds(date)
    booked = repo.get_booked_appointments(staff_id, day_start, day_end)
    for b in booked:
        b_start, b_end = _as_aware(b["start_time"]).astimezone(_timezone()), _as_aware(b["end_time"]).astimezone(_timezone())
        if start < b_end and end > b_start:
            return {"error": "That slot was just taken. Please choose another time."}

    if customer_full_name:
        repo.update_customer_name(customer_id, customer_full_name.strip())
    try:
        appt = repo.create_appointment(
            customer_id=customer_id, call_id=call_id, service_id=service["id"],
            staff_id=staff_id, location_id=staff["location_id"],
            start_time=start.astimezone(dt.timezone.utc).isoformat(),
            end_time=end.astimezone(dt.timezone.utc).isoformat(),
        )
    except Exception as exc:
        # The database remains the final guard against simultaneous booking attempts.
        return {"error": str(exc) if "slot" in str(exc).lower() else "Booking could not be saved. Please check availability and try again."}
    return {
        "status": "booked", "appointment_id": appt["id"], "service": service["name"],
        "staff": staff["name"], "start_time": start.isoformat(),
        "timezone": kb.company_info.get("timezone", "UTC"),
    }

def _resolve_target_appointment(customer_id: str, date: str | None, appointment_id: str | None) -> dict | list[dict]:
    if appointment_id:
        matches = repo.find_appointment_by_time_hint(customer_id, "1970-01-01T00:00:00", "2999-01-01T00:00:00")
        found = next((a for a in matches if a["id"] == appointment_id), None)
        return found or {"error": "Appointment not found."}

    if date:
        try:
            day_start, day_end = _day_bounds(date)
        except (ValueError, TypeError):
            return {"error": "Invalid appointment date. Use YYYY-MM-DD."}
        matches = repo.find_appointment_by_time_hint(customer_id, day_start, day_end)
    else:
        matches = repo.get_customer_appointments(customer_id, upcoming_only=True)

    if not matches:
        return {"error": "No matching appointment found."}
    if len(matches) > 1:
        return matches  # let the LLM ask the user to disambiguate
    return matches[0]


def cancel_appointment(date: str | None = None, appointment_id: str | None = None, *, customer_id: str) -> dict:
    target = _resolve_target_appointment(customer_id, date, appointment_id)
    if isinstance(target, list):
        return {"disambiguation_needed": True, "options": target}
    if "error" in target:
        return target

    cancelled = repo.cancel_appointment(target["id"])
    return {"status": "cancelled", "appointment_id": target["id"],
            "start_time": _as_aware(target["start_time"]).astimezone(_timezone()).isoformat(),
            "timezone": kb.company_info.get("timezone", "UTC")}


def reschedule_appointment(
    new_date: str,
    new_time: str,
    date: str | None = None,
    appointment_id: str | None = None,
    *,
    customer_id: str,
) -> dict:
    target = _resolve_target_appointment(customer_id, date, appointment_id)
    if isinstance(target, list):
        return {"disambiguation_needed": True, "options": target}
    if "error" in target:
        return target

    service = kb.get_service(target["service_id"])
    staff = kb.get_staff(target["staff_id"])
    if not service or not staff:
        return {"error": "The existing appointment references an unknown service or staff member. Please contact the clinic."}
    try:
        _validate_date_not_past(new_date)
        new_start = _parse_dt(new_date, new_time)
    except (ValueError, TypeError):
        return {"error": "Invalid new date/time. Choose a future date and HH:MM time."}
    if new_start.minute % SLOT_STEP_MINUTES != 0:
        return {"error": f"Appointment times must be in {SLOT_STEP_MINUTES}-minute increments."}
    weekday = new_start.strftime("%A").lower()
    hours = staff.get("working_hours", {}).get(weekday) if staff else None
    if not hours or hours.lower() == "closed":
        return {"error": "The selected staff member does not work on that day."}
    opening_str, closing_str = hours.split("-")
    opening, closing = _parse_dt(new_date, opening_str), _parse_dt(new_date, closing_str)
    new_end = new_start + dt.timedelta(minutes=service["duration_minutes"])
    if new_start < opening or new_end > closing or new_start < dt.datetime.now(_timezone()):
        return {"error": "That new time is outside working hours or in the past. Check availability and choose another slot."}

    day_start, day_end = _day_bounds(new_date)
    booked = repo.get_booked_appointments(target["staff_id"], day_start, day_end)
    for b in booked:
        if b.get("id") == target.get("id"):
            continue
        b_start = _as_aware(b["start_time"]).astimezone(_timezone())
        b_end = _as_aware(b["end_time"]).astimezone(_timezone())
        if new_start < b_end and new_end > b_start:
            return {"error": "That new slot is unavailable. Please choose another time."}

    new_appt = repo.reschedule_appointment(target["id"], new_start.astimezone(dt.timezone.utc).isoformat(), new_end.astimezone(dt.timezone.utc).isoformat())
    return {
        "status": "rescheduled",
        "old_appointment_id": target["id"],
        "new_appointment_id": new_appt["id"],
        "new_start_time": new_start.isoformat(),
        "timezone": kb.company_info.get("timezone", "UTC"),
    }


def lookup_policy_or_faq(topic: str) -> dict:
    data = kb.policies_faq
    topic_lower = topic.lower()
    for item in data.get("faq", []):
        if any(word in item["question"].lower() for word in topic_lower.split()):
            return {"answer": item["answer"]}
    for key, val in data.get("policies", {}).items():
        if any(word in key.lower() for word in topic_lower.split()):
            return {"answer": val}
    return {"answer": None, "message": "No direct match found in policy/FAQ knowledge base."}


def search_booking_options(booking_type: str, query: str = "", location: str = "", destination: str = "", guest_count: int = 0) -> dict:
    options = calendar_service.catalog(booking_type, query, location, destination, guest_count)
    return {"booking_type": booking_type, "demo_data": True, "options": options, "message": "These are local dummy options, not live provider inventory." if options else "No matching options found. Try another specialty, city, route or room type."}


def check_calendar_availability(booking_type: str, resource_id: str, date: str, end_date: str = "") -> dict:
    return calendar_service.availability(booking_type, resource_id, date, end_date)


def search_real_local_providers(category: str, postal_code: str, query: str = "", locality: str = "") -> dict:
    from app.provider_search import search_real_places
    return search_real_places(category, postal_code, query, radius_m=10000, locality=locality, lenient=True)


def search_csv_hotels(postal_code: str, guest_count: int, rating_preference: float = 0.0) -> dict:
    from app.provider_search import search_csv_hotels as _search
    return _search(postal_code, guest_count, rating_preference)


def search_csv_dentists(postal_code: str, rating_preference: float = 0.0) -> dict:
    from app.csv_providers import search_dentists
    return search_dentists(postal_code, rating_preference)


def search_real_flights(origin: str, destination: str, departure_date: str, adults: int = 1,
                        return_date: str = "", cabin_class: str = "ECONOMY") -> dict:
    from app.provider_search import search_real_flights as _search
    return _search(origin, destination, departure_date, adults, return_date=return_date,
                   cabin_class=cabin_class)


def create_calendar_booking(booking_type: str, resource_id: str, date: str, time: str = "", end_date: str = "", details: str = "", *, customer_id: str, call_id: str) -> dict:
    customer = repo.get_customer_by_id(customer_id)
    phone = str((customer or {}).get("phone_number") or "")
    if not customer or not customer.get("full_name") or not re.fullmatch(r"[6-9]\d{9}", phone):
        return {"error": "Before saving a simulated booking, collect the customer's full name and confirm an exact 10-digit Indian mobile number."}
    return calendar_service.create(booking_type, resource_id, date, time, end_date, details, customer_id, call_id)


# Registry mapping tool name -> callable. Tools needing customer_id/call_id
# are wrapped by the LLM engine with functools.partial at dispatch time.
TOOL_IMPLEMENTATIONS = {
    "check_availability": check_availability,
    "book_appointment": book_appointment,
    "cancel_appointment": cancel_appointment,
    "reschedule_appointment": reschedule_appointment,
    "lookup_policy_or_faq": lookup_policy_or_faq,
    "search_booking_options": search_booking_options,
    "check_calendar_availability": check_calendar_availability,
    "create_calendar_booking": create_calendar_booking,
    "search_real_local_providers": search_real_local_providers,
    "search_csv_hotels": search_csv_hotels,
    "search_csv_dentists": search_csv_dentists,
    "search_real_flights": search_real_flights,
}

# Tools that require session context injected (customer_id, call_id)
CONTEXT_AWARE_TOOLS = {"book_appointment", "cancel_appointment", "reschedule_appointment", "create_calendar_booking"}
