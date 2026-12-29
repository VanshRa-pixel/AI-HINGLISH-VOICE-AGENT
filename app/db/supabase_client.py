"""Repository abstraction with explicitly selected Supabase or local SQLite storage.

Set STORAGE_BACKEND=supabase plus credentials for Supabase Free Cloud, or
STORAGE_BACKEND=sqlite for local persistence. Selection never silently falls back.
"""
from __future__ import annotations
import datetime as dt
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Optional

from app.config import settings


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


class SQLiteRepo:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, phone_number TEXT UNIQUE, session_key TEXT UNIQUE, full_name TEXT, email TEXT, notes TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, customer_id TEXT, call_sid TEXT UNIQUE, direction TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, duration_seconds INTEGER, end_reason TEXT, summary TEXT);
                CREATE TABLE IF NOT EXISTS chat_history(id TEXT PRIMARY KEY, call_id TEXT, customer_id TEXT, role TEXT NOT NULL, content TEXT NOT NULL, tool_name TEXT, tool_args TEXT, tool_result TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS appointments(id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, call_id TEXT, service_id TEXT NOT NULL, staff_id TEXT NOT NULL, location_id TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL, status TEXT NOT NULL, previous_appointment_id TEXT, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_local_appt_staff_time ON appointments(staff_id, start_time, end_time, status);
                CREATE TABLE IF NOT EXISTS status_events(id TEXT PRIMARY KEY, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, old_status TEXT, new_status TEXT NOT NULL, changed_by TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS provider_searches(id TEXT PRIMARY KEY, category TEXT NOT NULL, location_query TEXT, query TEXT, data_source TEXT NOT NULL, result_count INTEGER NOT NULL, results TEXT NOT NULL, created_at TEXT NOT NULL);
            """)
            # Additive migrations preserve existing local customer records.
            cols = {row["name"] for row in db.execute("PRAGMA table_info(customers)")}
            if "first_name" not in cols:
                db.execute("ALTER TABLE customers ADD COLUMN first_name TEXT")
            if "last_name" not in cols:
                db.execute("ALTER TABLE customers ADD COLUMN last_name TEXT")
            if "session_key" not in cols:
                db.execute("ALTER TABLE customers ADD COLUMN session_key TEXT")
            phone_info = next((row for row in db.execute("PRAGMA table_info(customers)") if row["name"] == "phone_number"), None)
            if phone_info and phone_info["notnull"]:
                # Rebuild only the customers table to make phone optional for
                # local voice sessions; preserve every existing customer row.
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("ALTER TABLE customers RENAME TO customers_legacy_migration")
                db.execute("""CREATE TABLE customers(
                    id TEXT PRIMARY KEY, phone_number TEXT UNIQUE, session_key TEXT UNIQUE,
                    full_name TEXT, email TEXT, notes TEXT, created_at TEXT NOT NULL,
                    first_name TEXT, last_name TEXT)""")
                old_cols = {row["name"] for row in db.execute("PRAGMA table_info(customers_legacy_migration)")}
                keep = [name for name in ("id", "phone_number", "session_key", "full_name", "email", "notes", "created_at", "first_name", "last_name") if name in old_cols]
                cols_sql = ",".join(keep)
                db.execute(f"INSERT INTO customers({cols_sql}) SELECT {cols_sql} FROM customers_legacy_migration")
                db.execute("DROP TABLE customers_legacy_migration")
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_customers_session_key ON customers(session_key)")
                db.execute("PRAGMA foreign_keys=ON")
            call_cols = {row["name"] for row in db.execute("PRAGMA table_info(calls)")}
            if "summary" not in call_cols:
                db.execute("ALTER TABLE calls ADD COLUMN summary TEXT")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _dict(row):
        return dict(row) if row else None

    def get_or_create_customer(self, identifier: str, full_name: Optional[str] = None) -> dict:
        import re
        value = (identifier or "").strip()
        digits = re.sub(r"\D", "", value)
        is_phone = bool(re.fullmatch(r"\+?[\d\s().-]{7,25}", value) and 7 <= len(digits) <= 15)
        lookup_column = "phone_number" if is_phone else "session_key"
        with self._lock, self._connect() as db:
            row = db.execute(f"SELECT * FROM customers WHERE {lookup_column}=?", (value,)).fetchone()
            if row:
                return dict(row)
            customer = {
                "id": str(uuid.uuid4()), "phone_number": value if is_phone else None,
                "session_key": None if is_phone else value, "full_name": full_name,
                "email": None, "notes": None, "created_at": _now(),
            }
            db.execute("INSERT INTO customers(id,phone_number,session_key,full_name,email,notes,created_at) VALUES(:id,:phone_number,:session_key,:full_name,:email,:notes,:created_at)", customer)
            return customer

    def get_customer_by_id(self, customer_id: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
            return dict(row) if row else None

    def get_customer_by_phone(self, phone_number: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM customers WHERE phone_number=?", (phone_number,)).fetchone()
            return dict(row) if row else None

    def update_customer_name(self, customer_id: str, full_name: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE customers SET full_name=? WHERE id=?", (full_name, customer_id))

    def update_customer_profile(self, customer_id: str, first_name: str, last_name: str, phone_number: str) -> str:
        full_name = f"{first_name} {last_name}".strip()
        with self._lock, self._connect() as db:
            existing = db.execute("SELECT id FROM customers WHERE phone_number=? AND id<>?", (phone_number, customer_id)).fetchone()
            target_id = existing["id"] if existing else customer_id
            if existing:
                tables = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                db.execute("UPDATE calls SET customer_id=? WHERE customer_id=?", (target_id, customer_id))
                db.execute("UPDATE chat_history SET customer_id=? WHERE customer_id=?", (target_id, customer_id))
                if "appointments" in tables:
                    db.execute("UPDATE appointments SET customer_id=? WHERE customer_id=?", (target_id, customer_id))
                if "calendar_bookings" in tables:
                    db.execute("UPDATE calendar_bookings SET customer_id=? WHERE customer_id=?", (target_id, customer_id))
                db.execute("DELETE FROM customers WHERE id=?", (customer_id,))
            db.execute("UPDATE customers SET first_name=?, last_name=?, full_name=?, phone_number=?, session_key=NULL WHERE id=?",
                       (first_name, last_name, full_name, phone_number, target_id))
        return target_id

    def update_customer_phone(self, customer_id: str, phone_number: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE customers SET phone_number=?, session_key=NULL WHERE id=?", (phone_number, customer_id))

    def start_call(self, customer_id: str, call_sid: str, direction: str = "local_voice") -> dict:
        row = {"id": str(uuid.uuid4()), "customer_id": customer_id, "call_sid": call_sid, "direction": direction, "status": "in_progress", "started_at": _now()}
        with self._connect() as db:
            db.execute("INSERT INTO calls(id,customer_id,call_sid,direction,status,started_at) VALUES(:id,:customer_id,:call_sid,:direction,:status,:started_at)", row)
        return row

    def end_call(self, call_id: str, status: str = "completed", end_reason: str = "", summary: str | None = None) -> None:
        with self._connect() as db:
            row = db.execute("SELECT started_at FROM calls WHERE id=?", (call_id,)).fetchone()
            duration = None
            if row:
                started = dt.datetime.fromisoformat(row["started_at"])
                duration = int((dt.datetime.now(dt.timezone.utc) - started).total_seconds())
            db.execute("UPDATE calls SET status=?,ended_at=?,duration_seconds=?,end_reason=?,summary=COALESCE(?,summary) WHERE id=?", (status, _now(), duration, end_reason, summary, call_id))
        self._log_status_event("call", call_id, status)

    def log_chat_turn(self, call_id: str, customer_id: str, role: str, content: str, tool_name=None, tool_args=None, tool_result=None) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO chat_history VALUES(?,?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), call_id, customer_id, role, content, tool_name, json.dumps(tool_args) if tool_args is not None else None, json.dumps(tool_result) if tool_result is not None else None, _now()))

    def get_booked_appointments(self, staff_id: str, day_start: str, day_end: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM appointments WHERE staff_id=? AND status='booked' AND start_time < ? AND end_time > ?", (staff_id, day_end, day_start)).fetchall()
            return [dict(r) for r in rows]

    def create_appointment(self, customer_id: str, call_id: str, service_id: str, staff_id: str, location_id: str, start_time: str, end_time: str) -> dict:
        # Re-check overlap inside a write transaction to reduce race-condition double bookings.
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            conflict = db.execute("SELECT id FROM appointments WHERE staff_id=? AND status='booked' AND start_time < ? AND end_time > ?", (staff_id, end_time, start_time)).fetchone()
            if conflict:
                raise ValueError("That slot was just taken. Please choose another time.")
            row = {"id": str(uuid.uuid4()), "customer_id": customer_id, "call_id": call_id, "service_id": service_id, "staff_id": staff_id, "location_id": location_id, "start_time": start_time, "end_time": end_time, "status": "booked", "previous_appointment_id": None, "created_at": _now()}
            db.execute("INSERT INTO appointments VALUES(:id,:customer_id,:call_id,:service_id,:staff_id,:location_id,:start_time,:end_time,:status,:previous_appointment_id,:created_at)", row)
        self._log_status_event("appointment", row["id"], "booked")
        return row

    def get_customer_appointments(self, customer_id: str, upcoming_only: bool = True) -> list[dict]:
        query = "SELECT * FROM appointments WHERE customer_id=? AND status='booked'"
        params: list = [customer_id]
        if upcoming_only:
            query += " AND start_time>=?"
            params.append(_now())
        query += " ORDER BY start_time"
        with self._connect() as db:
            return [dict(r) for r in db.execute(query, params).fetchall()]

    def cancel_appointment(self, appointment_id: str) -> dict:
        with self._connect() as db:
            db.execute("UPDATE appointments SET status='cancelled' WHERE id=? AND status='booked'", (appointment_id,))
            row = db.execute("SELECT * FROM appointments WHERE id=?", (appointment_id,)).fetchone()
        if row:
            self._log_status_event("appointment", appointment_id, "cancelled")
        return dict(row) if row else {}

    def reschedule_appointment(self, appointment_id: str, new_start: str, new_end: str) -> dict:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM appointments WHERE id=? AND status='booked'", (appointment_id,)).fetchone()
            if not old:
                raise ValueError("Appointment not found or no longer active")
            old = dict(old)
            conflict = db.execute("SELECT id FROM appointments WHERE staff_id=? AND status='booked' AND start_time < ? AND end_time > ?", (old["staff_id"], new_end, new_start)).fetchone()
            if conflict:
                raise ValueError("That new slot is unavailable. Please choose another time.")
            db.execute("UPDATE appointments SET status='rescheduled' WHERE id=?", (appointment_id,))
            new = {**old, "id": str(uuid.uuid4()), "start_time": new_start, "end_time": new_end, "status": "booked", "previous_appointment_id": appointment_id, "created_at": _now()}
            db.execute("INSERT INTO appointments VALUES(:id,:customer_id,:call_id,:service_id,:staff_id,:location_id,:start_time,:end_time,:status,:previous_appointment_id,:created_at)", new)
        self._log_status_event("appointment", appointment_id, "rescheduled")
        self._log_status_event("appointment", new["id"], "booked")
        return new

    def find_appointment_by_time_hint(self, customer_id: str, day_start: str, day_end: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM appointments WHERE customer_id=? AND status='booked' AND start_time>=? AND start_time<=? ORDER BY start_time", (customer_id, day_start, day_end)).fetchall()
            return [dict(r) for r in rows]

    def _log_status_event(self, entity_type: str, entity_id: str, new_status: str) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO status_events VALUES(?,?,?,?,?,?,?)", (str(uuid.uuid4()), entity_type, entity_id, None, new_status, "agent", _now()))

    def save_provider_search(self, payload: dict) -> dict:
        row = {
            "id": str(uuid.uuid4()), "category": payload.get("category", "unknown"),
            "location_query": payload.get("location_query"), "query": payload.get("query"),
            "data_source": payload.get("data_source", "unknown"),
            "result_count": int(payload.get("result_count", 0)),
            "results": json.dumps(payload.get("results", [])), "created_at": _now(),
        }
        with self._connect() as db:
            db.execute("INSERT INTO provider_searches VALUES(?,?,?,?,?,?,?,?)", tuple(row.values()))
        return row


class SupabaseRepo:
    def __init__(self) -> None:
        from supabase import create_client
        self.client = create_client(settings.supabase_url, settings.supabase_service_role_key)

    def get_or_create_customer(self, identifier: str, full_name: Optional[str] = None) -> dict:
        import re
        value = (identifier or "").strip()
        digits = re.sub(r"\D", "", value)
        is_phone = bool(re.fullmatch(r"\+?[\d\s().-]{7,25}", value) and 7 <= len(digits) <= 15)
        key = "phone_number" if is_phone else "session_key"
        res = self.client.table("customers").select("*").eq(key, value).execute()
        if res.data:
            return res.data[0]
        row = {"phone_number": value} if is_phone else {"session_key": value}
        if full_name: row["full_name"] = full_name
        return self.client.table("customers").insert(row).execute().data[0]
    def get_customer_by_id(self, customer_id: str) -> dict | None:
        rows = self.client.table("customers").select("*").eq("id", customer_id).limit(1).execute().data or []
        return rows[0] if rows else None
    def get_customer_by_phone(self, phone_number: str) -> dict | None:
        rows = self.client.table("customers").select("*").eq("phone_number", phone_number).limit(1).execute().data or []
        return rows[0] if rows else None
    def update_customer_name(self, customer_id: str, full_name: str) -> None:
        self.client.table("customers").update({"full_name": full_name}).eq("id", customer_id).execute()
    def update_customer_profile(self, customer_id: str, first_name: str, last_name: str, phone_number: str) -> str:
        full_name = f"{first_name} {last_name}".strip()
        existing = (self.client.table("customers").select("id").eq("phone_number", phone_number)
                    .neq("id", customer_id).execute().data or [])
        target_id = existing[0]["id"] if existing else customer_id
        if existing:
            # Reassign all child records BEFORE deleting the temporary customer row,
            # because calendar_bookings.customer_id has ON DELETE CASCADE.
            self.client.table("calendar_bookings").update({"customer_id": target_id}).eq("customer_id", customer_id).execute()
            self.client.table("appointments").update({"customer_id": target_id}).eq("customer_id", customer_id).execute()
            self.client.table("calls").update({"customer_id": target_id}).eq("customer_id", customer_id).execute()
            self.client.table("chat_history").update({"customer_id": target_id}).eq("customer_id", customer_id).execute()
            self.client.table("customers").delete().eq("id", customer_id).execute()
        self.client.table("customers").update({
            "first_name": first_name, "last_name": last_name,
            "full_name": full_name, "phone_number": phone_number, "session_key": None,
        }).eq("id", target_id).execute()
        return target_id
    def update_customer_phone(self, customer_id: str, phone_number: str) -> None:
        self.client.table("customers").update({"phone_number": phone_number, "session_key": None}).eq("id", customer_id).execute()
    def start_call(self, customer_id: str, call_sid: str, direction: str = "local_voice") -> dict:
        return self.client.table("calls").insert({"customer_id": customer_id, "call_sid": call_sid, "direction": direction, "status": "in_progress"}).execute().data[0]
    def end_call(self, call_id: str, status: str = "completed", end_reason: str = "", summary: str | None = None) -> None:
        started = self.client.table("calls").select("started_at").eq("id", call_id).execute()
        duration = None
        if started.data:
            duration = int((dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(started.data[0]["started_at"])).total_seconds())
        self.client.table("calls").update({"status": status, "ended_at": _now(), "duration_seconds": duration, "end_reason": end_reason, **({"summary": summary} if summary else {})}).eq("id", call_id).execute()
        self._log_status_event("call", call_id, status)
    def log_chat_turn(self, call_id: str, customer_id: str, role: str, content: str, tool_name=None, tool_args=None, tool_result=None) -> None:
        self.client.table("chat_history").insert({"call_id": call_id, "customer_id": customer_id, "role": role, "content": content, "tool_name": tool_name, "tool_args": tool_args, "tool_result": tool_result}).execute()
    def get_booked_appointments(self, staff_id: str, day_start: str, day_end: str) -> list[dict]:
        return self.client.table("appointments").select("*").eq("staff_id", staff_id).eq("status", "booked").lt("start_time", day_end).gt("end_time", day_start).execute().data
    def create_appointment(self, customer_id: str, call_id: str, service_id: str, staff_id: str, location_id: str, start_time: str, end_time: str) -> dict:
        row = {"customer_id": customer_id, "call_id": call_id, "service_id": service_id, "staff_id": staff_id, "location_id": location_id, "start_time": start_time, "end_time": end_time, "status": "booked"}
        appt = self.client.table("appointments").insert(row).execute().data[0]
        self._log_status_event("appointment", appt["id"], "booked")
        return appt
    def get_customer_appointments(self, customer_id: str, upcoming_only: bool = True) -> list[dict]:
        q = self.client.table("appointments").select("*").eq("customer_id", customer_id).eq("status", "booked")
        if upcoming_only: q = q.gte("start_time", _now())
        return q.order("start_time").execute().data
    def cancel_appointment(self, appointment_id: str) -> dict:
        result = self.client.table("appointments").update({"status": "cancelled"}).eq("id", appointment_id).eq("status", "booked").execute()
        if result.data: self._log_status_event("appointment", appointment_id, "cancelled")
        return result.data[0] if result.data else {}
    def reschedule_appointment(self, appointment_id: str, new_start: str, new_end: str) -> dict:
        old = self.client.table("appointments").select("*").eq("id", appointment_id).eq("status", "booked").execute()
        if not old.data: raise ValueError("Appointment not found or no longer active")
        old_row = old.data[0]
        self.client.table("appointments").update({"status": "rescheduled"}).eq("id", appointment_id).eq("status", "booked").execute()
        self._log_status_event("appointment", appointment_id, "rescheduled")
        row = {k: old_row[k] for k in ("customer_id", "call_id", "service_id", "staff_id", "location_id")}
        row.update({"start_time": new_start, "end_time": new_end, "status": "booked", "previous_appointment_id": appointment_id})
        appt = self.client.table("appointments").insert(row).execute().data[0]
        self._log_status_event("appointment", appt["id"], "booked")
        return appt
    def find_appointment_by_time_hint(self, customer_id: str, day_start: str, day_end: str) -> list[dict]:
        return self.client.table("appointments").select("*").eq("customer_id", customer_id).eq("status", "booked").gte("start_time", day_start).lte("start_time", day_end).order("start_time").execute().data
    def save_provider_search(self, payload: dict) -> dict:
        row = {
            "category": payload.get("category", "unknown"),
            "location_query": payload.get("location_query"),
            "query": payload.get("query"),
            "data_source": payload.get("data_source", "unknown"),
            "result_count": int(payload.get("result_count", 0)),
            "results": payload.get("results", []),
        }
        response = self.client.table("provider_searches").insert(row).execute()
        return response.data[0] if response.data else row

    def _log_status_event(self, entity_type: str, entity_id: str, new_status: str) -> None:
        self.client.table("status_events").insert({"entity_type": entity_type, "entity_id": entity_id, "new_status": new_status}).execute()


def build_repository():
    """Build the explicitly selected storage backend; never silently fall back."""
    backend = (settings.storage_backend or "sqlite").strip().lower()
    if backend == "sqlite":
        return SQLiteRepo(settings.sqlite_path)
    if backend == "supabase":
        if not settings.supabase_url or not settings.supabase_service_role_key:
            raise RuntimeError(
                "STORAGE_BACKEND=supabase requires SUPABASE_URL and "
                "SUPABASE_SERVICE_ROLE_KEY. No local fallback was attempted."
            )
        return SupabaseRepo()
    raise RuntimeError("STORAGE_BACKEND must be either 'sqlite' or 'supabase'.")

repo = build_repository()
