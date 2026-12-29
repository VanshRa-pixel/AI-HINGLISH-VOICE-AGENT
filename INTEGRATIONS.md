# Riley integrations and operating boundaries

Riley is a standalone local voice assistant. It does not use Twilio, SIP, telephony webhooks, phone-call providers, or a phone number to run the voice interface.

## Voice pipeline

- Browser voice: browser SpeechRecognition captures speech; `/api/chat` handles the turn; `/api/speech` returns local TTS audio. Recognition remains active during playback so new speech can interrupt current audio. The terminal runner also watches the mic with VAD during playback and aborts the speaker output when user speech begins.
- macOS terminal voice: `scripts/run_terminal.py` captures microphone audio with `sounddevice`, Silero VAD segments speech, faster-whisper transcribes, Ollama generates the response and Piper/Kokoro produces audio.
- LLM: Ollama, configured with `OLLAMA_BASE_URL` and `LLM_MODEL`.
- STT: faster-whisper, configured with `STT_MODEL_SIZE`, `STT_DEVICE`, and `STT_COMPUTE_TYPE`.
- TTS: Piper by default; Kokoro is optional. Set `TTS_ENGINE` and configure its local model/voice.

The browser voice route is the recommended hands-free interaction. Actual microphone permission, acoustic echo behaviour, and speaker interruption should be checked on the target Mac/browser; automated tests cannot emulate physical audio hardware.

## Supabase

The selected architecture is local AI + Supabase Free Cloud (`STORAGE_BACKEND=supabase` in `.env.example`). Storage remains explicitly selectable with `STORAGE_BACKEND=sqlite` or `STORAGE_BACKEND=supabase`. Local SQLite mode requires no account or credentials. Supabase mode uses the Supabase Free Cloud tier (subject to its current quotas) and requires `SUPABASE_URL` plus `SUPABASE_SERVICE_ROLE_KEY` in the backend `.env`; run `supabase/schema.sql` first. If Supabase is selected but credentials are missing, startup fails closed. There is no silent fallback. Switching modes does not synchronize or migrate records automatically.

Canonical simulated booking records are in `calendar_bookings`. The same configured Supabase client is shared by booking writes and dashboard reads. Booking creation calls `create_demo_calendar_booking`, then verifies the row before returning success. Calendar records are explicitly simulated and never contact a provider.

## Local provider discovery

Doctor, dentist, hospital, clinic, physiotherapist, lawyer, hotel, and other supported local business listings are discovered from OpenStreetMap via Nominatim and Overpass. No API key is required. For Indian healthcare searches, Riley requires a six-digit PIN and a separately supplied locality. It uses a fixed 10 km radius and a second Haversine distance filter. Only named, coordinate-bearing source records inside the radius are returned.

OSM is community-maintained and may be incomplete or stale. It does not guarantee professional licensing, treatment/specialty coverage, ratings, phone validity, opening status, or booking availability. Pharmacies and medicine-selling services are excluded.

## Flights — zero-cost boundary

No paid flight API is called or required. Riley's live flight inventory/fare search is disabled because no dependable unrestricted free/open source is available for current schedules, prices and seat inventory. The tool returns a clear limitation instead of fake offers. A future free/open-data adapter may add airport and route reference data, but reference data must not be represented as live flight availability.


## Simulated calendar API

- `GET /api/bookings` — dashboard booking list.
- `PUT /api/bookings/{booking_id}` — update the date/time of an active simulated booking.
- `POST /api/bookings/{booking_id}/cancel` — cancel an active simulated booking.

The service layer also exposes get/list/create/update/cancel methods. Updates and cancellations only change Riley's own simulated calendar. They do not change any real provider's records.

## Credentials summary

| Capability | Credentials |
|---|---|
| Local Ollama | None; install Ollama and pull the configured model |
| Whisper STT | None; model downloads on first use |
| Piper/Kokoro TTS | None; local voice model/package required |
| OpenStreetMap discovery | No API key; respect public service usage policies |
| Supabase Free Cloud persistence | Supabase URL + service-role key |
| Live flight offers | Disabled; no paid credentials required |


## Three-domain provider and booking model

The discovery taxonomy is intentionally separate from the booking taxonomy:

- `healthcare`: doctor, dentist, hospital, clinic, physiotherapist and specialists only when the OSM source tags explicitly identify that specialty. `provider_type` retains the specific subtype, e.g. `doctor` or `dentist`.
- `legal`: lawyers and law offices.
- `hotel`: hotels and hostels.
- Other mapped businesses use `service` where supported.

Doctor and dentist results therefore use one healthcare booking workflow and one canonical `calendar_bookings.booking_type='healthcare'`. The selected subtype, name, OSM source URL/ID, address, phone, website, source-tagged specialty and distance are preserved in the simulated booking details when the source provides them. Legacy `doctor`, `dentist`, `lawyer` and `room` rows remain readable.

The Nominatim adapter caches identical geocoding requests for 24 hours and serializes cache misses to respect the public endpoint's one-request-per-second usage limit. OSM elements are deduplicated by stable OSM type/ID. Every result carries source attribution, a source URL and retrieval timestamp. This is provenance, not independent professional verification.

### Existing Supabase projects

After applying the original `supabase/schema.sql`, existing projects must also apply:
`supabase/migrations/20261115_unified_booking_domains.sql`

The migration is additive and retains legacy booking rows. The dashboard API now includes a canonical `domain` field on calendar rows. The frontend is intentionally not redesigned or modified in this pass; the separately supplied frontend will be integrated later.
