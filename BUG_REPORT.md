# Riley architecture and bug report — unified real-world domains

Baseline: `Riley_LocalAI_SupabaseFree_ZeroPaid_2026-11-15.zip`.

| Area | Finding | Change |
|---|---|---|
| Booking taxonomy | Doctor and dentist were represented as separate booking types despite belonging to one healthcare workflow. | Added canonical `healthcare` domain; `provider_type` preserves doctor/dentist/specialty. Both share one calendar and database category. |
| Legal and hotel taxonomy | Lawyer and room/hotel naming was inconsistent across discovery and simulated calendar. | Added canonical `legal` and `hotel` domains. Legacy values remain accepted/readable. |
| Real provider provenance | Search results did not consistently preserve a source URL, OSM identity and retrieval timestamp in the booking record. | Added OSM source URL, element type/ID, attribution, retrieval timestamp, and preserved available provider details in simulated booking metadata. |
| Specialist accuracy | A general doctor could appear in a specialist search without a source-supported specialty. | Specialist searches now require a matching OSM specialty tag. |
| Public geocoding use | Repeated identical Nominatim requests could unnecessarily hit the public service. | Added 24-hour in-process geocoding cache and serialized cache misses at one request per second. |
| Public directory load | Identical Overpass requests could repeat during a short period. | Added 15-minute in-process query cache and OSM element deduplication. |
| Dashboard taxonomy | Dashboard counts and booking rows understood legacy values but not the new canonical domains. | Updated counts and added canonical `domain` metadata to calendar booking responses. |
| Supabase schema | Existing database constraint did not allow canonical domain values. | Added additive migration; legacy rows are retained. |
| Frontend | User plans to supply a replacement frontend separately. | Existing frontend files intentionally left unchanged; backend/API domain contract is ready for later integration. |

No paid provider API was added. OSM is public community-maintained data and does not independently verify licences, contact validity, current availability or service quality. Bookings remain Riley-only simulations.
