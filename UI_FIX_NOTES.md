# Riley UI fix – 15 Nov 2026

## What was wrong
- Talk to Riley page was a dark Stitch export with light-theme CSS patched on top; the other pages used a different font/layout.
- The voice page had NO text input or send button (the script looked for elements that did not exist) and its JavaScript sat after `</html>`.
- Most buttons (volume, menu, state pills, spatial toggle, etc.) had no handlers; the avatar never moved with speech.
- Voice replies only used the browser voice; the Piper server voice (`/api/speech`) was never used.
- Insights and Brain were empty placeholders. People/Bookings were bare lists with no actions.
- Old dark dashboard (`/legacy`, `/stitch/*`) was still reachable.

## What changed
- ONE shared theme: `web/assets/riley.css`; ONE shared header/helpers: `web/assets/riley.js`. All 5 pages use them.
- `web/stitch_pages/voice.html` + `web/assets/voice.js`: animated avatar (idle / listening / thinking / speaking, blinking, eyes follow cursor, mouth lip-syncs to Riley's audio), working chatbot, hands-free mic, interrupt button, mute, new chat.
- Voice output: tries Piper/Kokoro via `/api/speech`; automatically falls back to the browser voice (sentence-by-sentence, picks an en-IN voice if installed).
- Voice input: browser speech recognition; if unavailable/offline it switches to recording + local Whisper (`/api/transcribe`, needs `ffmpeg`).
- Bookings: filter, search, cancel. People: customers / calls / AI summaries with transcript drawer and "Generate summary". Insights: real stats + charts. Brain: edit knowledge-base JSON + live system status.
- Removed: old dark `web/index.html`, `web/stitch/*`, `/legacy` route. No backend API was changed.

## Run
    ollama serve            # in one terminal
    uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
Open http://127.0.0.1:8000 in Chrome or Edge. Allow the microphone when asked.

## Notes
- Piper voice file (`models/tts/en_US-lessac-medium.onnx`) is not in the zip. Without it Riley uses the browser voice – that is expected and works.
- For the local-Whisper fallback on Mac: `brew install ffmpeg`.
- Tested in a headless browser against a mock of the API (all pages, buttons, voice loop). Not tested against your real Ollama/Supabase/microphone.
