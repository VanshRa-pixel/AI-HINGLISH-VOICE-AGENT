# 2026-11-21: dentist CSV in database + auto calendar/summary after booking

## 1. Dentist list (`data_dentists_hospitals.csv`, 413 Delhi dentists) now lives in the database
- New table `csv_providers` (SQLite is created automatically; Supabase: run
  `supabase/migrations/20261121_csv_providers_and_booking_summary.sql`, also appended to `schema.sql`).
- `app/csv_providers.py`: import + search by exact PIN and minimum rating. The first search loads the CSV into the
  table automatically; `python scripts/import_csv_to_db.py` does it by hand (idempotent, no duplicates).
  If the table is unavailable the bundled CSV file is used, so search never breaks.
- New tool `search_csv_dentists` (booking_type `healthcare`, provider_type `dentist`).
- Web flow for dentists: PIN -> minimum rating -> list -> choose -> date/time -> name/phone -> confirm -> simulated booking.
  A PIN that is not in the list falls back to the old OpenStreetMap flow (PIN -> locality).
- The list has only name, PIN, rating: no address/phone/availability, and Riley says so.

## 2. After a booking is saved (automatic)
- Calendar entry is saved in the DB (as before) **and** now carries a call summary + transcript link
  (`details.call_summary`, `details.transcript_call_id`); the `.ics` file / Google Calendar link include that summary.
- The booking card shows "Saved to Riley's calendar", the summary, and Download .ics / + Google Calendar / Transcript + summary.
- `calls.summary` is filled right away, then replaced by a fuller Ollama summary in the background (if Ollama is offline the
  existing booking summary is kept, never downgraded). The summary is also refreshed when the caller says goodbye
  (the old placeholder "User ended the local voice session." is gone).
- New `GET /api/bookings/{id}/record`: booking + summaries + full transcript + calendar links.
  `POST /api/calls/{id}/summary?force=true` re-creates a summary.

## Tests
`tests/test_csv_dentists.py`, `tests/test_booking_finalize.py`, dentist flow tests in `tests/test_hotel_flow_no_loop.py`.
`tests/test_web_intake.py`: its fake LLM now accepts `disabled_tools` (it was already failing before this change) and the test pins the
OpenStreetMap path by treating the PIN as "not in the supplied list".
