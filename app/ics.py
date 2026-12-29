"""Free calendar service: standard .ics (iCalendar, RFC 5545) files and Google Calendar links.

No API key, account or paid service: any calendar app (Apple Calendar, Google Calendar,
Outlook, Thunderbird) can import an .ics file. Everything Riley saves is a SIMULATED
booking, and the event text says so.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any
from urllib.parse import quote

NOTE = "Simulated booking saved in Riley's calendar. The provider has NOT been contacted or confirmed."


def _details(row: dict) -> dict:
    d = row.get("details")
    if isinstance(d, str):
        try:
            d = json.loads(d)
        except (TypeError, ValueError):
            d = {}
    return d if isinstance(d, dict) else {}


def _parse(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))  # Riley's default: IST
    return parsed.astimezone(dt.timezone.utc)


def _stamp(value: dt.datetime) -> str:
    return value.strftime("%Y%m%dT%H%M%SZ")


def event_fields(row: dict) -> dict | None:
    """Normalise a /api/bookings row into the fields a calendar event needs."""
    d = _details(row)
    start = _parse(row.get("start_at") or row.get("start_time"))
    if start is None:
        return None
    end = _parse(row.get("end_at") or row.get("end_time")) or (start + dt.timedelta(minutes=30))
    if end <= start:
        end = start + dt.timedelta(minutes=30)
    title = d.get("resource_name") or row.get("resource_name") or row.get("title") or "Riley booking"
    kind = str(row.get("domain") or row.get("booking_type") or "").replace("_", " ").strip()
    lines = [NOTE]
    if row.get("customer_name"):
        lines.append("Customer: " + str(row["customer_name"]) + (f" ({row['customer_phone']})" if row.get("customer_phone") else ""))
    if d.get("phone"):
        lines.append("Provider phone: " + str(d["phone"]))
    if d.get("website"):
        lines.append("Website: " + str(d["website"]))
    if d.get("call_summary"):
        lines.append("Call summary: " + " ".join(str(d["call_summary"]).split())[:700])
    return {
        "id": str(row.get("id") or ""), "title": ("[Riley] " + title) if kind == "" else f"[Riley] {title} ({kind})",
        "start": start, "end": end, "location": d.get("address") or "",
        "description": "\n".join(lines), "cancelled": str(row.get("status") or "").lower() == "cancelled",
    }


def google_calendar_url(row: dict) -> str | None:
    """A link that opens Google Calendar's 'new event' screen already filled in."""
    e = event_fields(row)
    if not e:
        return None
    return ("https://calendar.google.com/calendar/render?action=TEMPLATE"
            f"&text={quote(e['title'])}&dates={_stamp(e['start'])}/{_stamp(e['end'])}"
            f"&details={quote(e['description'])}&location={quote(e['location'])}")


def _esc(text: str) -> str:
    return (str(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def _fold(line: str) -> str:
    """RFC 5545: lines are folded at 75 octets (continuation lines start with one space)."""
    raw, out, cur, size = line, [], "", 0
    for ch in raw:
        n = len(ch.encode("utf-8"))
        if size + n > 75:
            out.append(cur); cur, size = " " + ch, 1 + n
        else:
            cur += ch; size += n
    out.append(cur)
    return "\r\n".join(out)


def build_ics(rows: list[dict], name: str = "Riley bookings", now: dt.datetime | None = None) -> str:
    stamp = _stamp(now or dt.datetime.now(dt.timezone.utc))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Riley//Local Voice Agent//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{_esc(name)}"]
    for row in rows:
        e = event_fields(row)
        if not e or not e["id"]:
            continue
        lines += ["BEGIN:VEVENT", f"UID:{e['id']}@riley.local", f"DTSTAMP:{stamp}",
                  f"DTSTART:{_stamp(e['start'])}", f"DTEND:{_stamp(e['end'])}",
                  f"SUMMARY:{_esc(e['title'])}", f"DESCRIPTION:{_esc(e['description'])}"]
        if e["location"]:
            lines.append(f"LOCATION:{_esc(e['location'])}")
        lines += ["STATUS:" + ("CANCELLED" if e["cancelled"] else "CONFIRMED"), "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"
