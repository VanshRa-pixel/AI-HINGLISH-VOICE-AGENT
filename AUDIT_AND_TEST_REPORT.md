# Riley test report — unified real-world domains, zero-paid architecture

Baseline: `Riley_LocalAI_SupabaseFree_ZeroPaid_2026-11-15.zip`.
Frontend note: the existing frontend assets were intentionally not redesigned or modified; the user will provide the replacement frontend for a later integration pass.

## Automated checks run for this update

| Check | Result |
|---|---:|
| Full pytest suite | **69 passed, 0 failed** |
| Python compileall (`app`, `api`, `scripts`, `tests`) | Passed |
| Existing dashboard JavaScript syntax (`node --check web/assets/app.js`) | Passed |
| FastAPI smoke endpoints | **9/9 returned HTTP 200** |
| ZIP integrity | Verified after final packaging |
| Supabase live CRUD/RPC | Not run; no user project credentials supplied |
| Live Nominatim/Overpass requests | Not run; network adapters are tested with mocked responses |
| Physical microphone / speaker / echo cancellation | Not run; requires the target Mac/browser |
| Live flight search | Intentionally disabled; no paid API is called |

## New domain architecture

Riley now has three canonical booking domains:

- `healthcare`: doctors, dentists, clinics, hospitals, physiotherapists and source-tagged specialists.
- `legal`: lawyers and law firms.
- `hotel`: hotels and hostels.

Doctor and dentist are still distinct `provider_type` values, but both write to the same `healthcare` calendar/database booking type and use the same simulated appointment workflow. Existing legacy values (`doctor`, `dentist`, `lawyer`, `room`) remain accepted/readable.

## New real-data and booking coverage

- OSM doctor/dentist listings map to the same healthcare booking domain.
- Lawyer listings map to legal; hotel listings map to hotel.
- Real provider source URL, OSM element type/ID, attribution and retrieval timestamp are retained.
- Specialist searches only return records whose OSM specialty tags explicitly match the requested specialty.
- Identical Nominatim lookups are cached in-process for 24 hours; uncached requests are serialized at no more than one request per second.
- Identical Overpass query results are cached in-process for 15 minutes.
- Duplicate OSM entities are removed by stable OSM ID.
- A doctor and dentist can be booked through one canonical healthcare calendar.
- Legal and hotel simulated bookings retain their separate domains.
- Simulated booking details preserve the real selected listing's name and available source fields; no external provider is contacted.
- Dashboard counts and booking rows understand the canonical domains.
- Supabase additive migration preserves legacy booking records.

## FastAPI smoke endpoints

`/health`, `/api/health`, `/api/dashboard`, `/api/bookings`, `/api/customers`, `/api/calls`, `/api/analytics`, `/api/system`, and `/` returned HTTP 200 in the local test environment.

## External dependencies / limitations

- Supabase Free Cloud requires the user to create a project, apply `supabase/schema.sql` (or the additive migration for an existing project), and supply URL plus service-role key. Live cloud CRUD has not been verified without those credentials.
- OSM/Nominatim/Overpass data can be incomplete or stale; public services impose attribution and fair-use rules. Source provenance is not independent professional verification.
- Live flight schedules, fares and seat inventory are disabled in this zero-cost edition.
- Physical microphone, speaker output, acoustic echo and device-specific barge-in require manual testing on the target Mac.
- Local LLM/STT/TTS models and voice assets must be downloaded; their licences are separate from the MIT-licensed Riley application code.

No external doctor appointment, lawyer consultation, hotel room or flight is booked. Riley only saves explicitly simulated calendar records.
