# Riley — Stitch Multi-page Integration

This package keeps the existing Riley FastAPI/backend project and adds the latest Stitch pages.

## Pages
- `/` — Riley voice assistant (new Stitch voice screen)
- `/people` — People & conversations
- `/bookings` — Service bookings
- `/insights` — Performance insights
- `/brain` — Knowledge hub
- `/legacy` — previous Riley dashboard
- `/docs` — FastAPI API documentation
- `/health` — process health

The new Stitch pages are exported HTML. Their navigation is wired, and the voice page text chat uses the existing `/api/session` and `/api/chat` endpoints. Browser speech recognition is used as an optional microphone input when supported (Chrome/Chromium, microphone permission, secure localhost context); browser speech synthesis reads replies. The mic is not the local faster-whisper pipeline.

## Mac setup

```bash
unzip Riley_Final_Integrated.zip
cd Riley_Final_Integrated
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-mic.txt
cp .env.example .env
```

### Supabase primary mode (default)
Set these in `.env`:
```env
STORAGE_BACKEND=supabase
SUPABASE_URL=https://YOUR_PROJECT.supabase.co
SUPABASE_SERVICE_ROLE_KEY=YOUR_SERVICE_ROLE_KEY
```
Run the SQL in `supabase/schema.sql` in the Supabase SQL editor. Keep the service-role key private; never commit `.env`.

### Explicit local-only test mode
If you do not want to configure Supabase yet, select SQLite explicitly in `.env`:
```env
STORAGE_BACKEND=sqlite
SQLITE_PATH=./data/voice_agent.sqlite3
```
This is a local test mode, not the default cloud database.

### Start
```bash
ollama pull qwen2.5:3b
ollama serve
```
In another terminal:
```bash
source .venv/bin/activate
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
Open `http://127.0.0.1:8000/`.

## Important honesty notes
- The Stitch People, Bookings, Insights and Brain pages are visual exports with sample content from the design. The banner marks that content as preview-only; these pages are not yet fully populated from live backend records.
- Voice page text chat is connected to Riley's backend. Browser microphone speech recognition is a browser fallback, not faster-whisper streaming or genuine full-duplex VAD/barge-in.
- Bookings remain simulated; no external hotel, airline, healthcare or legal appointment is actually made.
- A rigged GLB humanoid avatar with genuine facial lip-sync is not included in these HTML exports.
