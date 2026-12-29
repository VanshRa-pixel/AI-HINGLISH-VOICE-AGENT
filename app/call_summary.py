"""Call transcript summaries and the booking record saved right after a booking.

* ``build_booking_summary`` - deterministic text built only from the saved booking (no LLM, no guessing).
* ``summarize_call``        - Ollama summary of the whole transcript; falls back to an extractive one.
* ``save_booking_record``   - stores the summary on the call and on the calendar booking itself, so the
                              .ics file, the dashboard and the database all carry it.
Works with both storage backends (SQLite / Supabase).
"""
from __future__ import annotations

import datetime as dt
import json
import logging

logger = logging.getLogger("call_summary")


class CallNotFound(Exception):
    pass


class NoTranscript(Exception):
    pass


def _repo(repo=None):
    if repo is not None:
        return repo
    from app.db import supabase_client
    return supabase_client.repo


def _is_supabase(repo) -> bool:
    return hasattr(repo, "client")


# --------------------------------------------------------------------------- deterministic summary
def _fmt_when(start_iso: str | None, end_iso: str | None, booking_type: str) -> str:
    def parse(v):
        try:
            return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    s, e = parse(start_iso), parse(end_iso)
    if not s:
        return "date not recorded"
    if booking_type == "hotel" and e:
        return f"check-in {s:%a %d %b %Y}, check-out {e:%a %d %b %Y}"
    text = f"{s:%a %d %b %Y}" + ("" if booking_type == "flight" and s.hour == 0 else f", {s:%H:%M}")
    if e and booking_type in {"healthcare", "legal", "service"}:
        text += f"-{e:%H:%M}"
    return text


def build_booking_summary(*, customer_name: str | None, booking: dict, request: str = "") -> str:
    """One short paragraph about the booking just saved. Uses only fields the tool returned."""
    btype = str(booking.get("booking_type") or booking.get("domain") or "booking")
    ptype = str(booking.get("provider_type") or "").strip()
    kind = btype if not ptype or ptype == btype else f"{btype} ({ptype})"
    who = customer_name or "the caller"
    parts = [f"Simulated {kind} booking saved for {who}: {booking.get('resource') or 'selected provider'}, "
             f"{_fmt_when(booking.get('start_at'), booking.get('end_at'), btype)}."]
    if request:
        parts.append("Caller's request: " + " ".join(str(request).split())[:200] + ".")
    if booking.get("details"):
        parts.append("Notes: " + " ".join(str(booking["details"]).split())[:200] + ".")
    parts.append("Saved to Riley's calendar only; the provider was not contacted. Booking ID " + str(booking.get("booking_id")) + ".")
    return " ".join(parts)


# --------------------------------------------------------------------------- reading the call
def _load(call_id: str, repo) -> tuple[dict, list[dict]]:
    if _is_supabase(repo):
        calls = repo.client.table("calls").select("*").eq("id", call_id).execute().data or []
        if not calls:
            raise CallNotFound(call_id)
        rows = (repo.client.table("chat_history").select("role,content,tool_name,tool_result")
                .eq("call_id", call_id).order("created_at").execute().data or [])
        return calls[0], rows
    with repo._connect() as db:
        call = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        if not call:
            raise CallNotFound(call_id)
        rows = [dict(r) for r in db.execute(
            "SELECT role, content, tool_name, tool_result FROM chat_history WHERE call_id=? ORDER BY created_at",
            (call_id,)).fetchall()]
        return dict(call), rows


def _save_call_summary(call_id: str, summary: str, repo) -> None:
    if _is_supabase(repo):
        repo.client.table("calls").update({"summary": summary}).eq("id", call_id).execute()
    else:
        with repo._connect() as db:
            db.execute("UPDATE calls SET summary=? WHERE id=?", (summary, call_id))


def _extractive(rows: list[dict]) -> str:
    users = [r["content"] for r in rows if r.get("role") == "user" and r.get("content")]
    agents = [r["content"] for r in rows if r.get("role") == "assistant" and r.get("content")]
    tools = [str(r["tool_result"]) for r in rows if r.get("tool_name") and r.get("tool_result")]
    return ("LOCAL EXTRACTIVE SUMMARY (Ollama unavailable)\n"
            "Customer intent: " + (" ".join(users[-3:]) or "Not stated") + "\n"
            "Agent outcome: " + (" ".join(agents[-2:]) or "No assistant response recorded") + "\n"
            "Booking/tool records: " + ("; ".join(tools[-3:]) or "No booking tool result recorded"))


async def summarize_call(call_id: str, *, force: bool = False, repo=None) -> dict:
    """Summarise a call. force=True re-summarises (used after a booking and at the end of a call).

    If the LLM is offline and a summary already exists, the existing (better) one is kept.
    """
    repo = _repo(repo)
    call, rows = _load(call_id, repo)
    existing = (call.get("summary") or "").strip()
    if existing and not force:
        return {"call_id": call_id, "summary": existing, "generated_by": "saved"}
    transcript = "\n".join(
        f"{r['role']}: {r['content']}" + (f" [tool={r['tool_name']}; result={r['tool_result']}]" if r.get("tool_name") else "")
        for r in rows)
    if not transcript.strip():
        raise NoTranscript(call_id)
    summary = None
    try:
        import httpx
        from app.config import settings
        prompt = ("Summarize this simulated booking-agent call in concise JSON with keys: customer_intent, "
                  "booking_type, provider_name, requested_details, booking_outcome, confirmed_date_time, follow_up. "
                  "Do not claim a real booking was made. Do not invent missing facts; use null or 'Not stated'. "
                  "Transcript:\n" + transcript[-12000:])
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                settings.ollama_base_url.rstrip("/") + "/api/generate",
                json={"model": settings.llm_model, "prompt": prompt, "stream": False,
                      "options": {"temperature": 0.1, "num_predict": 260}})
            response.raise_for_status()
            raw_summary = (response.json().get("response") or "").strip()
            if raw_summary:
                # Strip markdown code fences (```json ... ```) that small local models often emit.
                cleaned = raw_summary
                if cleaned.startswith("```"):
                    lines = cleaned.splitlines()
                    if lines and lines[0].startswith("```"):
                        lines = lines[1:]
                    if lines and lines[-1].strip() == "```":
                        lines = lines[:-1]
                    cleaned = "\n".join(lines).strip()
                try:
                    parsed = json.loads(cleaned)
                    if isinstance(parsed, dict):
                        summary = json.dumps(parsed, ensure_ascii=False)
                    else:
                        summary = cleaned
                except (ValueError, TypeError):
                    summary = cleaned or raw_summary
    except Exception:
        summary = None
    if summary:
        generated_by = "ollama"
    elif existing:
        return {"call_id": call_id, "summary": existing, "generated_by": "kept"}
    else:
        summary, generated_by = _extractive(rows), "extractive-fallback"
    _save_call_summary(call_id, summary, repo)
    return {"call_id": call_id, "summary": summary, "generated_by": generated_by}


# --------------------------------------------------------------------------- booking record
def save_booking_record(call_id: str, booking_id: str, summary: str, repo=None) -> None:
    """Store the summary on the call and inside the calendar booking's details (so .ics carries it)."""
    repo = _repo(repo)
    _save_call_summary(call_id, summary, repo)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    if _is_supabase(repo):
        rows = repo.client.table("calendar_bookings").select("details").eq("id", booking_id).limit(1).execute().data or []
        details = dict(rows[0].get("details") or {}) if rows else {}
        details.update({"call_summary": summary, "summary_saved_at": stamp, "transcript_call_id": call_id})
        repo.client.table("calendar_bookings").update({"details": details}).eq("id", booking_id).execute()
        return
    with repo._connect() as db:
        row = db.execute("SELECT details FROM calendar_bookings WHERE id=?", (booking_id,)).fetchone()
        if not row:
            return
        try:
            details = json.loads(row["details"] or "{}")
        except (TypeError, ValueError):
            details = {}
        details.update({"call_summary": summary, "summary_saved_at": stamp, "transcript_call_id": call_id})
        db.execute("UPDATE calendar_bookings SET details=? WHERE id=?", (json.dumps(details), booking_id))


def get_call_summary(call_id: str, repo=None) -> str | None:
    try:
        call, _ = _load(call_id, _repo(repo))
    except CallNotFound:
        return None
    return call.get("summary")
