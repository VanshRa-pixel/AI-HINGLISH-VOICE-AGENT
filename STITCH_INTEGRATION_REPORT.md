# Stitch Integration Report

## Source inspection
- Existing backend base: corrected Riley project archive.
- New Stitch export: People, Bookings, Insights, Brain.
- Earlier Stitch export: primary voice assistant screen.
- All five pages have been added under `web/stitch_pages/`.

## Changes
- `/` now serves the voice assistant screen.
- Added `/people`, `/bookings`, `/insights`, `/brain`.
- Preserved old dashboard at `/legacy`.
- Added consistent global navigation and preview-data disclaimer.
- Connected voice page text input to `/api/session` and `/api/chat`.
- Added browser SpeechRecognition input fallback and SpeechSynthesis reply playback.
- Removed demo state controls that falsely implied live voice intelligence and removed fake instant booking confirmation behavior.
- Preserved existing backend modules, Supabase-first config, discovery and simulated booking logic.

## Tests actually run
- Python compileall: PASS.
- pytest with `STORAGE_BACKEND=sqlite` explicitly selected: 69 passed.
- FastAPI TestClient route smoke tests: `/`, `/people`, `/bookings`, `/insights`, `/brain`, `/legacy`, `/health`, `/api/health`: all HTTP 200.

## Not tested / remaining work
- Live Supabase credentials and remote schema: NOT TESTED.
- Ollama model availability and generated LLM response: NOT TESTED.
- Real microphone hardware and browser permissions: NOT TESTED.
- STT/TTS hardware-level streaming, VAD barge-in: NOT TESTED.
- Live records on People/Bookings/Insights/Brain pages: NOT CONNECTED; these Stitch exports contain sample design content and are explicitly marked preview-only.
- Real 3D rigged avatar/lip-sync: NOT INCLUDED.
- Live external booking integrations: NOT INCLUDED; bookings remain simulated.

The 69 passing tests are not evidence that live Supabase or hardware voice works.
