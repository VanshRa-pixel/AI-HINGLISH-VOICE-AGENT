# Riley integration and verification report

## Included
- Existing Riley backend and real-world OpenStreetMap discovery adapter retained.
- Latest Stitch exports installed as the dedicated pages: voice, people, bookings, insights, brain.
- Main page `/` is the voice page; `/people`, `/bookings`, `/insights`, `/brain` are served by FastAPI.
- Existing legacy dashboard remains available at `/legacy`.
- Existing database selection remains explicit: Supabase is primary by default; SQLite only when STORAGE_BACKEND=sqlite is deliberately selected.

## Real-data policy
- Doctors, dentists, clinics, hospitals, lawyers and hotels are discovered dynamically through Nominatim/Overpass OpenStreetMap listings. Names are taken only from source tags (`name`, `brand`, `operator`); unnamed entries are excluded by the discovery adapter. Ratings are not inferred.
- Data can be incomplete/stale and is not independent professional verification. Source URL, OSM identifiers, attribution and retrieval timestamp are retained.
- Flights: this zero-paid build does not provide live commercial flight inventory, live schedules, fares or seat availability. It must not fabricate these. Airport/airline/route reference data can be shown only where a source is integrated and identified.
- Booking confirmation is always SIMULATED and persisted only after explicit user confirmation. No external hotel, clinic, lawyer or airline booking is made.
- Pharmacies/medicine search are excluded.

## Verification performed for this build
- `pytest -q` with explicit `STORAGE_BACKEND=sqlite`: 69 passed.
- Python compilation and frontend page file checks: passed.
- These are local automated tests only. Live Supabase CRUD, public OSM service requests, live Ollama model, and physical microphone/speaker tests were not executed in this environment.

## Known incomplete items — do not represent as finished
- The Stitch HTML exports contain static presentation content and some sample dashboard rows. The page layouts are served, but not every page control is connected to live API data. Do not treat any sample row as a real customer, booking or provider.
- The `api/web.py` dashboard helpers contain direct SQLite access in places; Supabase end-to-end dashboard persistence requires a repository-based refactor before claiming complete cloud integration.
- Browser voice uses Web Speech APIs where supported. True full-duplex VAD/barge-in against the local TTS audio pipeline has not been verified on the target Mac; physical interruption test is pending.
- No rigged 3D humanoid avatar or verified speech-synchronized facial blendshape asset is included.

## Run
Follow README.md. For cloud mode, apply `supabase/schema.sql` and configure Supabase URL/service-role key in `.env`. For local testing only, explicitly set `STORAGE_BACKEND=sqlite`.
