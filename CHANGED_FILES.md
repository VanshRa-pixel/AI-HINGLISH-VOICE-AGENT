# Riley — open-source and zero-paid-subscription policy

Riley is designed for a college project with **no required paid API subscriptions**.
The application source is released under the MIT License (see `LICENSE`).

## Local-first AI and voice

| Component | Role | Operating model |
|---|---|---|
| Ollama + Qwen 2.5 | LLM | Runs locally on the user's Mac |
| faster-whisper | Speech-to-text | Runs locally; model downloaded once |
| Piper / Kokoro | Text-to-speech | Runs locally; model/package downloaded once |
| WebRTC VAD / Silero VAD | Speech activity detection | Runs locally |
| FastAPI | Backend | Runs locally |
| Vanilla HTML/CSS/JavaScript | Dashboard | Served locally; no paid frontend hosting |
| SQLite | Local persistence | Local file, no account |
| Supabase | Optional cloud PostgreSQL | Free hosted tier or self-hosted open-source stack |

The first model/package download requires internet and disk space. After assets are downloaded, local inference does not require a paid inference API. Hardware performance depends on the Mac and selected model.

## Database modes

Set exactly one mode in `.env`:

- `STORAGE_BACKEND=sqlite`: all app records stay in the local SQLite database.
- `STORAGE_BACKEND=supabase`: app records go to the configured Supabase project. The Supabase Free plan has provider-controlled quotas and limits.

The app never silently switches from Supabase to SQLite. Switching modes does not copy records or provide dual-write synchronization.

## Free public data

- OpenStreetMap / Nominatim / Overpass: public community map data, no API key. Follow attribution, fair-use policies, and rate limits. Results may be incomplete or stale.
- No public OSM result proves professional registration, service quality, current opening status, or booking availability.

## Flights

Live schedules, current fares, and seat inventory are disabled in this zero-cost edition. The project does not require Amadeus or another paid flight API. Do not treat airport/route reference datasets as live flight offers. Riley must return an honest unavailable message rather than inventing flight details.

## No payment credentials required

The default `.env.example` contains no paid API credentials. No OpenAI, Gemini, Twilio, Amadeus, paid maps, paid hotel directory, or paid doctor/lawyer directory subscription is required.

## Licensing note

The Riley application code is MIT-licensed. Third-party Python packages, downloaded model weights, voice files, and public datasets retain their own licences and terms. Before redistributing bundled model weights or voice assets, review the exact model/voice licence and attribution requirements. Riley downloads model assets at setup rather than bundling third-party weights in the source ZIP.


## Responsible public-data access and provenance

Riley caches identical Nominatim geocoding lookups for 24 hours and serializes uncached lookups to at most one request per second. OpenStreetMap result records are deduplicated by OSM element ID and retain `source_url`, OSM ID/type, attribution and retrieval time. This helps trace each name to the public source. It does not independently certify provider identity, professional registration, current phone validity or inventory.


## Unified booking-domain pass (15 Nov 2026)

### Added
- `supabase/migrations/20261115_unified_booking_domains.sql`

### Modified
- `app/provider_search.py`
- `app/booking_calendar.py`
- `app/llm/tools.py`
- `app/llm/prompts.py`
- `api/web.py`
- `supabase/schema.sql`
- `tests/test_real_provider_search.py`
- `tests/test_calendar_bookings.py`
- `tests/test_supabase_dashboard.py`
- `README.md`
- `INTEGRATIONS.md`
- `OPEN_SOURCE_AND_COSTS.md`
- `CHANGED_FILES.md`
- `TEST_REPORT.md`

### Behaviour
- Doctors and dentists share canonical `healthcare` booking domain and database category; `provider_type` preserves doctor/dentist distinction.
- Lawyers use canonical `legal`; hotels/hostels use canonical `hotel`.
- Legacy values remain supported for existing records.
- Real listing provenance includes OSM ID, source URL, attribution and retrieval timestamp.
- Specialist discovery returns only listings with matching source-provided specialty tags.
- Nominatim geocoding requests are cached for 24 hours and serialized at one request per second.
- Existing frontend assets are intentionally unchanged pending the user's separate frontend upload.
