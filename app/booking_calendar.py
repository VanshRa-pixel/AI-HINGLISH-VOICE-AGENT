"""Session registry for real search results + simulated calendar bookings.
Calendar storage follows the explicitly selected SQLite or Supabase repository.
"""
from __future__ import annotations
import datetime as dt
import json
import logging
import sqlite3
import uuid
from zoneinfo import ZoneInfo
from pathlib import Path
from app.config import settings

logger = logging.getLogger("booking_calendar")

# Only real search results are registered here. No fictional providers, hotels or flights
# are seeded into Riley's selectable catalogue.
CATALOG: list[dict] = []

LEGACY_BOOKING_TYPES = {
    "doctor": "healthcare", "dentist": "healthcare", "medical": "healthcare",
    "appointment": "healthcare", "appointments": "healthcare",
    "lawyer": "legal", "law": "legal",
    "room": "hotel", "accommodation": "hotel", "hotel": "hotel",
}


def canonical_booking_type(value: str) -> str:
    """Map legacy provider labels onto Riley's three primary domains."""
    key = str(value or "").strip().lower()
    return LEGACY_BOOKING_TYPES.get(key, key)


def _booking_type_aliases(value: str) -> list[str]:
    canonical = canonical_booking_type(value)
    aliases = {
        "healthcare": ["healthcare", "doctor", "dentist"],
        "legal": ["legal", "lawyer"],
        "hotel": ["hotel", "room"],
    }
    return aliases.get(canonical, [canonical])


def _legacy_db_booking_type(booking_type: str, provider_type: str = "") -> str:
    """Map canonical domain to legacy check-constraint value if an older Supabase DB hasn't been migrated yet."""
    canonical = canonical_booking_type(booking_type)
    if canonical == "healthcare":
        return "dentist" if "dent" in str(provider_type or "").lower() else "doctor"
    if canonical == "legal":
        return "lawyer"
    if canonical == "hotel":
        return "room"
    return canonical


def _normalize_hhmm(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parts = text.split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return text


def _resource_for(resource_id: str, booking_type: str) -> dict | None:
    canonical = canonical_booking_type(booking_type)
    return next((row for row in CATALOG
                 if row.get("id") == resource_id
                 and canonical_booking_type(row.get("type")) == canonical), None)


def register_real_resource(item: dict) -> None:
    """Register a resource returned by a real provider search for simulated calendar use."""
    required = {"id", "type", "name"}
    if not required.issubset(item) or not item.get("id") or not item.get("name"):
        return
    safe = dict(item)
    safe["type"] = canonical_booking_type(safe["type"])
    safe.setdefault("provider_type", safe.get("provider_category") or safe["type"])
    safe.setdefault("duration_minutes", 30)
    safe.setdefault("capacity", 1)  # Riley-only simulation capacity, never provider inventory.
    existing = next((i for i, row in enumerate(CATALOG)
                     if row.get("id") == safe["id"] and row.get("type") == safe["type"]), None)
    if existing is None:
        CATALOG.append(safe)
    else:
        CATALOG[existing] = safe


class LocalCalendarService:
    def __init__(self):
        self.path = Path(getattr(self, "path", settings.sqlite_path))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Reuse the selected repository so calendar writes and dashboard reads
        # always target the same database. Backend selection is explicit.
        backend = (settings.storage_backend or "sqlite").strip().lower()
        if backend == "sqlite":
            self.supabase = None
        else:
            from app.db.supabase_client import repo
            self.supabase = getattr(repo, "client", None)
            if backend == "supabase" and self.supabase is None:
                raise RuntimeError("Supabase storage was selected but its shared client is unavailable.")
        if self.supabase is None:
            with self._connect() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS calendar_bookings (
                    id TEXT PRIMARY KEY, booking_type TEXT NOT NULL, resource_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL, call_id TEXT NOT NULL, start_at TEXT NOT NULL,
                    end_at TEXT NOT NULL, details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'demo_confirmed',
                    created_at TEXT NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS idx_calendar_resource_dates ON calendar_bookings(resource_id,start_at,end_at,status)")
                # Migrate older naive local timestamps to the configured timezone
                # without deleting or rewriting booking details/status.
                zone = self._timezone()
                rows = db.execute("SELECT id,start_at,end_at FROM calendar_bookings").fetchall()
                for row in rows:
                    try:
                        start_dt = dt.datetime.fromisoformat(str(row["start_at"]).replace("Z", "+00:00"))
                        end_dt = dt.datetime.fromisoformat(str(row["end_at"]).replace("Z", "+00:00"))
                        changed = False
                        if start_dt.tzinfo is None:
                            start_dt = start_dt.replace(tzinfo=zone); changed = True
                        if end_dt.tzinfo is None:
                            end_dt = end_dt.replace(tzinfo=zone); changed = True
                        if changed:
                            db.execute("UPDATE calendar_bookings SET start_at=?,end_at=? WHERE id=?",
                                       (start_dt.isoformat(), end_dt.isoformat(), row["id"]))
                    except (TypeError, ValueError):
                        continue

    def _timezone(self):
        try:
            return ZoneInfo(settings.default_timezone)
        except Exception:
            return ZoneInfo("Asia/Kolkata")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def catalog(self, booking_type: str, query: str = "", location: str = "", destination: str = "", guest_count: int = 0) -> list[dict]:
        kind = canonical_booking_type(booking_type)
        if kind not in {"healthcare", "legal", "service", "flight", "hotel"}:
            return []
        q, loc, dest = query.lower().strip(), location.lower().strip(), destination.lower().strip()
        results = []
        for item in CATALOG:
            if item["type"] != kind: continue
            haystack = json.dumps(item).lower()
            if q and q not in haystack: continue
            if loc and loc not in str(item.get("location", item.get("origin", ""))).lower() and loc not in str(item.get("route", "")).lower(): continue
            if dest and dest not in str(item.get("destination", item.get("route", ""))).lower(): continue
            if guest_count and kind == "hotel" and int(item.get("max_guests", 1)) < int(guest_count): continue
            results.append(dict(item))
        return results

    def get_booking(self, booking_id: str) -> dict | None:
        if self.supabase is not None:
            rows = self.supabase.table("calendar_bookings").select("*").eq("id", booking_id).limit(1).execute().data or []
            return rows[0] if rows else None
        with self._connect() as db:
            row = db.execute("SELECT * FROM calendar_bookings WHERE id=?", (booking_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            try:
                item["details"] = json.loads(item.get("details") or "{}")
            except (TypeError, ValueError):
                item["details"] = {}
            return item

    def list_bookings(self, *, customer_id: str = "", booking_type: str = "",
                      status: str = "", start_at: str = "", end_at: str = "",
                      limit: int = 200) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        if self.supabase is not None:
            query = self.supabase.table("calendar_bookings").select("*")
            if customer_id: query = query.eq("customer_id", customer_id)
            if booking_type: query = query.in_("booking_type", _booking_type_aliases(booking_type))
            if status: query = query.eq("status", status)
            if start_at: query = query.gte("start_at", start_at)
            if end_at: query = query.lt("start_at", end_at)
            return query.order("start_at", desc=True).limit(limit).execute().data or []
        clauses, params = [], []
        if customer_id:
            clauses.append("customer_id=?"); params.append(customer_id)
        if booking_type:
            aliases = _booking_type_aliases(booking_type)
            clauses.append(f"booking_type IN ({','.join('?' for _ in aliases)})")
            params.extend(aliases)
        if status:
            clauses.append("status=?"); params.append(status)
        if start_at: clauses.append("start_at>=?"); params.append(start_at)
        if end_at: clauses.append("start_at<?"); params.append(end_at)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as db:
            rows = db.execute(f"SELECT * FROM calendar_bookings{where} ORDER BY start_at DESC LIMIT ?", (*params, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try: item["details"] = json.loads(item.get("details") or "{}")
            except (TypeError, ValueError): item["details"] = {}
            result.append(item)
        return result

    def cancel_booking(self, booking_id: str) -> dict:
        if self.supabase is not None:
            rows = (self.supabase.table("calendar_bookings").update({"status": "cancelled"})
                    .eq("id", booking_id).eq("status", "demo_confirmed").execute().data or [])
            return rows[0] if rows else (self.get_booking(booking_id) or {})
        with self._connect() as db:
            db.execute("UPDATE calendar_bookings SET status='cancelled' WHERE id=? AND status='demo_confirmed'", (booking_id,))
        return self.get_booking(booking_id) or {}

    def set_booking_status(self, booking_id: str, status: str) -> dict:
        """Update a simulated booking status ('demo_confirmed' or 'cancelled')."""
        target = str(status or "").strip().lower()
        if target not in {"demo_confirmed", "cancelled"}:
            return {"error": "Status must be 'demo_confirmed' or 'cancelled'."}
        record = self.get_booking(booking_id)
        if not record:
            return {"error": "Simulated booking was not found."}
        if record.get("status") == target:
            return record
        if target == "cancelled":
            return self.cancel_booking(booking_id)
        # Re-confirming a cancelled booking: ensure the slot is still free.
        kind = canonical_booking_type(record["booking_type"])
        conflict = self._overlap_count(
            kind, record["resource_id"], str(record["start_at"]), str(record["end_at"]),
            exclude_booking_id=booking_id,
        )
        if conflict:
            return {"error": "That simulated slot is now taken by another booking. Reschedule instead."}
        if self.supabase is not None:
            rows = (self.supabase.table("calendar_bookings").update({"status": target})
                    .eq("id", booking_id).execute().data or [])
            return rows[0] if rows else (self.get_booking(booking_id) or {"error": "Could not verify status update."})
        with self._connect() as db:
            db.execute("UPDATE calendar_bookings SET status=? WHERE id=?", (target, booking_id))
        return self.get_booking(booking_id) or {"error": "Could not verify status update."}

    def update_booking(self, booking_id: str, *, date: str, time: str = "", end_date: str = "") -> dict:
        """Reschedule a simulated calendar entry without contacting the provider."""
        record = self.get_booking(booking_id)
        if not record:
            return {"error": "Simulated booking was not found."}
        if record.get("status") != "demo_confirmed":
            return {"error": "Only active simulated bookings can be updated."}
        kind = canonical_booking_type(record["booking_type"])
        if kind == "flight":
            return {"error": "Flight schedules come from the selected search offer and cannot be rescheduled in Riley's simulated calendar. Search a new flight offer instead."}
        try:
            day = dt.date.fromisoformat(date)
            old_start = dt.datetime.fromisoformat(str(record["start_at"]).replace("Z", "+00:00"))
            old_end = dt.datetime.fromisoformat(str(record["end_at"]).replace("Z", "+00:00"))
            if old_start.tzinfo is None: old_start = old_start.replace(tzinfo=self._timezone())
            if old_end.tzinfo is None: old_end = old_end.replace(tzinfo=self._timezone())
            if kind in {"healthcare", "legal", "service"}:
                norm_time = _normalize_hhmm(time)
                if not norm_time: return {"error": "A new HH:MM time is required for this appointment."}
                start_dt = dt.datetime.combine(day, dt.time.fromisoformat(norm_time), tzinfo=old_start.tzinfo)
                end_dt = start_dt + (old_end - old_start)
                if start_dt <= dt.datetime.now(self._timezone()):
                    return {"error": "Please choose a future date and time."}
            elif kind == "hotel":
                checkout = dt.date.fromisoformat(end_date)
                if checkout <= day: return {"error": "Check-out must be after check-in."}
                start_dt = dt.datetime.combine(day, dt.time.min, tzinfo=old_start.tzinfo)
                end_dt = dt.datetime.combine(checkout, dt.time.min, tzinfo=old_end.tzinfo)
            else:
                start_dt = dt.datetime.combine(day, old_start.timetz())
                end_dt = start_dt + (old_end - old_start)
            if day < dt.datetime.now(self._timezone()).date(): return {"error": "Please choose today or a future date."}
        except (ValueError, TypeError):
            return {"error": "Invalid date or time. Use YYYY-MM-DD and HH:MM."}
        conflict = self._overlap_count(kind, record["resource_id"], start_dt.isoformat(), end_dt.isoformat(), exclude_booking_id=booking_id)
        if conflict:
            return {"error": "That simulated time conflicts with another calendar entry. Choose another time."}
        patch = {"start_at": start_dt.isoformat(), "end_at": end_dt.isoformat()}
        if self.supabase is not None:
            rows = self.supabase.table("calendar_bookings").update(patch).eq("id", booking_id).eq("status", "demo_confirmed").execute().data or []
            if rows: return rows[0]
            return {"error": "Riley could not verify the updated simulated booking."}
        with self._connect() as db:
            db.execute("UPDATE calendar_bookings SET start_at=?,end_at=? WHERE id=? AND status='demo_confirmed'",
                       (patch["start_at"], patch["end_at"], booking_id))
        return self.get_booking(booking_id) or {"error": "Riley could not verify the updated simulated booking."}

    def availability(self, booking_type: str, resource_id: str, date: str, end_date: str = "") -> dict:
        booking_type = canonical_booking_type(booking_type)
        item = _resource_for(resource_id, booking_type)
        if not item:
            return {"error":"I could not find that real search result in Riley's session. Search providers again."}
        try:
            day = dt.date.fromisoformat(date)
            end_day = dt.date.fromisoformat(end_date) if end_date else day
        except ValueError:
            return {"error":"Please use dates in YYYY-MM-DD format."}
        if day < dt.datetime.now(self._timezone()).date() or end_day <= day and booking_type == "hotel":
            return {"error":"Choose a future date and, for a room, check-out must be after check-in."}
        if booking_type in {"healthcare", "legal", "service"}:
            slots = []
            zone = self._timezone()
            now_local = dt.datetime.now(zone)
            for hour in range(9, 20):
                candidate = f"{hour:02d}:00"
                start_dt = dt.datetime.combine(day, dt.time(hour, 0), tzinfo=zone)
                end_dt = start_dt + dt.timedelta(minutes=item["duration_minutes"])
                start, end = start_dt.isoformat(), end_dt.isoformat()
                if self._overlap_count(booking_type=booking_type, resource_id=resource_id, start=start, end=end) == 0:
                    if day > now_local.date() or now_local < start_dt:
                        slots.append(candidate)
            return {"available":bool(slots), "resource":item["name"], "date":date, "slots":slots,
                    "duration_minutes":item["duration_minutes"], "availability_is_simulated":True,
                    "provider_inventory_checked":False,
                    "message":"These are Riley calendar demo slots only; the provider has not confirmed availability."}
        if booking_type == "flight":
            zone = self._timezone()
            try:
                start_dt = dt.datetime.fromisoformat(str(item.get("departure_at") or "").replace("Z", "+00:00"))
                end_dt = dt.datetime.fromisoformat(str(item.get("arrival_at") or "").replace("Z", "+00:00"))
                if start_dt.tzinfo is None: start_dt = start_dt.replace(tzinfo=zone)
                if end_dt.tzinfo is None: end_dt = end_dt.replace(tzinfo=zone)
            except ValueError:
                start_dt = dt.datetime.combine(day, dt.time.fromisoformat(item["departure_time"]), tzinfo=zone)
                end_dt = start_dt + dt.timedelta(hours=2)
            if start_dt.date() != day:
                return {"error": "The selected flight search record is for a different departure date. Search for the requested date again."}
            start, end = start_dt.isoformat(), end_dt.isoformat()
            booked = self._overlap_count(booking_type, resource_id, start, end)
            seats_left = max(0, int(item["capacity"]) - booked)
            return {"available":seats_left > 0, "resource":item["name"], "date":date,
                    "departure_time":item["departure_time"], "simulated_capacity_remaining":seats_left,
                    "price":item.get("price"), "currency":item.get("currency"),
                    "availability_is_simulated":True, "provider_inventory_checked":False,
                    "message":"Flight offer details came from the search provider; seat availability is not held or verified."}
        zone = self._timezone()
        start = dt.datetime.combine(day, dt.time.min, tzinfo=zone).isoformat()
        end = dt.datetime.combine(end_day, dt.time.min, tzinfo=zone).isoformat()
        booked = self._overlap_count(booking_type, resource_id, start, end)
        rooms_left = max(0, int(item["capacity"]) - booked)
        return {"available":rooms_left > 0, "resource":item["name"], "check_in":date, "check_out":end_date,
                "simulated_calendar_capacity_remaining":rooms_left,
                "price_per_night":item.get("price"), "currency":item.get("currency"),
                "availability_is_simulated":True, "provider_inventory_checked":False,
                "message":"This is only Riley's simulated calendar capacity. Hotel room availability and price have not been checked with the property."}

    def _overlap_count(self, booking_type: str, resource_id: str, start: str, end: str, exclude_booking_id: str = "") -> int:
        if self.supabase is not None:
            query = (self.supabase.table("calendar_bookings").select("id")
                     .in_("booking_type", _booking_type_aliases(booking_type)).eq("resource_id", resource_id)
                     .in_("status", ["demo_confirmed", "confirmed"])
                     .lt("start_at", end).gt("end_at", start))
            if exclude_booking_id: query = query.neq("id", exclude_booking_id)
            rows = query.execute().data
            return len(rows or [])
        with self._connect() as db:
            aliases = _booking_type_aliases(booking_type)
            placeholders = ",".join("?" for _ in aliases)
            sql = f"SELECT COUNT(*) AS n FROM calendar_bookings WHERE booking_type IN ({placeholders}) AND resource_id=? AND status IN ('confirmed','demo_confirmed') AND start_at < ? AND end_at > ?"
            params = [*aliases, resource_id, end, start]
            if exclude_booking_id:
                sql += " AND id<>?"; params.append(exclude_booking_id)
            row = db.execute(sql, params).fetchone()
            return int(row["n"])

    def create(self, booking_type: str, resource_id: str, date: str, time: str, end_date: str,
               details: str, customer_id: str, call_id: str) -> dict:
        booking_type = canonical_booking_type(booking_type)
        item = _resource_for(resource_id, booking_type)
        if not item: return {"error":"Unknown option. Search real providers before creating a simulated entry."}
        checked = self.availability(booking_type, resource_id, date, end_date)
        if checked.get("error"): return checked
        if not checked.get("available"): return {"error":"That option/time is not available anymore. Please search for another slot."}
        try:
            day = dt.date.fromisoformat(date)
            zone = self._timezone()
            if booking_type in {"healthcare", "legal", "service"}:
                norm_time = _normalize_hhmm(time)
                if not norm_time: return {"error":"A time is required for an appointment."}
                parsed_time = dt.time.fromisoformat(norm_time)
                start_dt = dt.datetime.combine(day, parsed_time, tzinfo=zone)
                end_dt = start_dt + dt.timedelta(minutes=item["duration_minutes"])
                if start_dt <= dt.datetime.now(zone):
                    return {"error": "That appointment time is in the past. Please choose a future time."}
                valid_half_hour = (9 <= parsed_time.hour <= 19 and parsed_time.minute in (0, 30) and parsed_time.second == 0)
                if norm_time not in checked.get("slots", []):
                    if not valid_half_hour or self._overlap_count(booking_type, resource_id, start_dt.isoformat(), end_dt.isoformat()) > 0:
                        return {"error":"That appointment time is not in the available slots. Check availability again."}
            elif booking_type == "flight":
                start_dt = dt.datetime.fromisoformat(str(item.get("departure_at") or "").replace("Z", "+00:00"))
                end_dt = dt.datetime.fromisoformat(str(item.get("arrival_at") or "").replace("Z", "+00:00"))
                if start_dt.tzinfo is None: start_dt = start_dt.replace(tzinfo=zone)
                if end_dt.tzinfo is None: end_dt = end_dt.replace(tzinfo=zone)
                if start_dt.date() != day:
                    return {"error": "The selected flight offer does not match the requested departure date. Search flights again."}
            else:
                out_day = dt.date.fromisoformat(end_date)
                start_dt = dt.datetime.combine(day, dt.time.min, tzinfo=zone)
                end_dt = dt.datetime.combine(out_day, dt.time.min, tzinfo=zone)
        except (ValueError, TypeError):
            return {"error":"Invalid date or time. Use YYYY-MM-DD and HH:MM."}
        booking_id = str(uuid.uuid4())
        provider_type = item.get("provider_type") or item.get("provider_category") or booking_type
        record = {
            "id": booking_id, "booking_type": booking_type, "resource_id": resource_id,
            "customer_id": customer_id, "call_id": call_id,
            "start_at": start_dt.isoformat(), "end_at": end_dt.isoformat(),
            "details": {
                "resource_name": item["name"],
                "canonical_domain": booking_type,
                "provider_type": provider_type,
                "specialty": (item.get("provider") or {}).get("specialty"),
                "address": item.get("location") or (item.get("provider") or {}).get("address"),
                "distance_km": (item.get("provider") or {}).get("distance_km"),
                "phone": (item.get("provider") or {}).get("phone"),
                "website": (item.get("provider") or {}).get("website"),
                "source_url": (item.get("provider") or {}).get("source_url"),
                "price": item.get("price"), "currency": item.get("currency"),
                "user_details": details,
                "data_source": (item.get("provider") or {}).get("data_source", "unknown"),
                "provider_category": item.get("provider_category", provider_type),
                "actual_provider_booking": False, "simulation_only": True,
            },
            "status": "demo_confirmed", "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        # The local SQLite path checks and writes under one immediate transaction,
        # preventing concurrent demo sessions from taking the same simulated slot.
        if self.supabase is not None:
            legacy_type = _legacy_db_booking_type(booking_type, provider_type)
            use_legacy_first = bool(getattr(self, "_legacy_constraint_detected", False)) and legacy_type != booking_type
            rpc_payload = {
                "p_id": booking_id, "p_booking_type": legacy_type if use_legacy_first else booking_type,
                "p_resource_id": resource_id, "p_customer_id": customer_id,
                "p_call_id": call_id, "p_start_at": start_dt.isoformat(),
                "p_end_at": end_dt.isoformat(), "p_details": record["details"],
                "p_capacity": int(item.get("capacity", 1)),
            }
            try:
                response = self.supabase.rpc("create_demo_calendar_booking", rpc_payload).execute()
            except Exception as exc:
                err_text = str(exc)
                if ("calendar_bookings_booking_type_check" in err_text or "23514" in err_text) and legacy_type != booking_type and not use_legacy_first:
                    self._legacy_constraint_detected = True
                    logger.warning(
                        "Supabase calendar_bookings still has legacy booking_type check constraint; "
                        "retrying with '%s' while preserving canonical_domain='%s'. "
                        "Run supabase/migrations/20261121_full_schema_sync.sql in Supabase SQL Editor.",
                        legacy_type, booking_type,
                    )
                    try:
                        response = self.supabase.rpc(
                            "create_demo_calendar_booking",
                            {**rpc_payload, "p_booking_type": legacy_type},
                        ).execute()
                    except Exception as retry_exc:
                        retry_text = str(retry_exc)
                        logger.exception("Supabase booking retry failed")
                        if "slot was just taken" in retry_text.lower() or "no simulated capacity" in retry_text.lower():
                            return {"error": retry_text}
                        return {"error": f"Calendar save failed: {retry_text[:240]}"}
                elif "slot was just taken" in err_text.lower() or "no simulated capacity" in err_text.lower():
                    return {"error": "That simulated slot or room capacity was just taken. Please choose another time."}
                else:
                    logger.exception("Supabase booking save failed")
                    return {"error": f"Calendar save failed ({type(exc).__name__}): {err_text[:240]}"}
            try:
                saved_rows = getattr(response, "data", None) or []
                # Some PostgREST versions return an empty RPC body despite a
                # successful write; verify the row by primary key before success.
                if not saved_rows:
                    saved_rows = (self.supabase.table("calendar_bookings").select("id,status")
                                  .eq("id", booking_id).limit(1).execute().data or [])
                if not saved_rows:
                    return {"error": "Riley could not verify that the simulated booking was saved. No confirmation was issued."}
            except Exception as verify_exc:
                logger.exception("Supabase booking verification failed")
                return {"error": f"Calendar verification failed ({type(verify_exc).__name__}): {str(verify_exc)[:200]}"}
        else:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                aliases = _booking_type_aliases(booking_type)
                placeholders = ",".join("?" for _ in aliases)
                conflict = db.execute(
                    f"SELECT COUNT(*) AS n FROM calendar_bookings WHERE booking_type IN ({placeholders}) AND resource_id=? "
                    "AND status IN ('confirmed','demo_confirmed') AND start_at < ? AND end_at > ?",
                    (*aliases, resource_id, end_dt.isoformat(), start_dt.isoformat()),
                ).fetchone()["n"]
                if booking_type in {"healthcare", "legal", "service"} and conflict:
                    return {"error":"That simulated slot was just taken. Please choose another time."}
                if booking_type in {"flight", "hotel"} and int(conflict) >= int(item.get("capacity", 1)):
                    return {"error":"No simulated capacity remains for that option and date range."}
                db.execute("INSERT INTO calendar_bookings VALUES(?,?,?,?,?,?,?,?,?,?)", (
                    record["id"], record["booking_type"], record["resource_id"], record["customer_id"],
                    record["call_id"], record["start_at"], record["end_at"], json.dumps(record["details"]),
                    record["status"], record["created_at"]))
        return {"status":"demo_confirmed", "actual_provider_booking": False,
                "domain": booking_type,
                "message":"Saved to Riley's simulated calendar only. The real-world listing was not contacted and no real appointment, room or flight was booked.",
                "booking_id":booking_id, "booking_type":booking_type, "provider_type": item.get("provider_type") or item.get("provider_category"),
                "resource":item["name"],
                "start_at":start_dt.isoformat(), "end_at":end_dt.isoformat(),
                "price":item.get("price"), "currency":item.get("currency"), "details":details}

calendar_service = LocalCalendarService()
