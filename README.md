# Riley — Neuro-Symbolic Bilingual AI Voice & Booking Agent

Riley is a **100% open-source, zero-paid-API, local-first** bilingual (English & Hinglish) AI voice and chat booking assistant powered by FastAPI, local Ollama (`qwen2.5:3b`), `faster-whisper` STT, Piper/browser TTS, OpenStreetMap discovery, and explicit **SQLite or Supabase Free Cloud** persistence.

It helps callers discover real-world **hotels, dentists, doctors, lawyers, and local services** by Indian PIN code and locality, verify details transparently, and save **simulated-only** bookings directly to a persistent calendar dashboard with transcripts and summaries. No Node/Vite build step, Twilio subscription, or paid API key is required.

See [`OPEN_SOURCE_AND_COSTS.md`](OPEN_SOURCE_AND_COSTS.md) for the full licensing and zero-cost policy.

---

## Key Innovations

1. **Neuro-Symbolic Guardrails & Deterministic Booking Engine**
   - Separates natural conversational phrasing from safety-critical discovery, date/time resolution, 10-digit Indian mobile verification, and database writes.
   - Eliminates hallucinated booking confirmations (`0.0%` vs. `33.3%` on pure local `qwen2.5:3b`) and lifts end-to-end Task Completion Rate from `0.0%` to **`100.0%`** across 9 bookable hotel, dentist, and doctor workflows.

2. **Speculative Hedged Geo-Racing, Circuit Breaker, Caching & MCPR Ranking**
   - **Persistent SQLite geo-cache** (`data/geo_cache.sqlite3`) serves repeated OSM lookups in **`1.79 ms`** across process restarts (`441.1×` faster than cold live lookups).
   - **EWMA health-scored Overpass mirror circuit breaker** bypasses failing mirrors straight to Nominatim bounded POI fallback (`53.22 ms` vs. `6,044.25 ms` on a 6 s stall, **`113.57×` faster**).
   - **Speculative hedged racing** triggers Nominatim concurrently after `1.6 s` if Overpass stalls (**`3.75×` faster** tail-latency rescue).
   - **Mtime-keyed in-memory CSV indices** query 1,610 NCR hotels in **`0.230 ms`** and 413 Delhi dentists in **`0.212 ms`**.
   - **Non-blocking async audit write queue** (`app/db/async_logger.py`) keeps remote DB turn logging off the voice critical path (`flush()` runs before profile merges, summaries, and call endings).
   - **Transparent Multi-Criteria Provider Ranking (`MCPR`)** scores OSM listings using Haversine proximity, verifiable metadata completeness, and explicit tag relevance, and scores CSV listings using Bayesian-smoothed source ratings—never fabricating missing ratings or details.

3. **One-Shot Multi-Slot Hinglish / Indian Code-Switched NLU**
   - Sub-millisecond (`0.43 ms` mean) deterministic extractor (`app/hinglish_nlu.py`) parses English, Hinglish, and Romanized Hindi utterances in one pass—e.g.:
     > `"110059 mein 2 logon ke liye 4 star hotel kal se parso tak"`
   - Handles Hindi dates (`aaj`, `kal`, `parso`), idiomatic times (`saade`, `sava`, `paune`, `subah`/`shaam X baje`), Hindi spoken phone digits (`shunya`–`nau`), confirmations/denials (`haanji`, `pakka`, `theek hai`, `nahi`), and Hindi medicine/pharmacy out-of-scope guards (`dawai`, `medical store`).
   - Achieves **`100.0%` Slot F1** and **`100.0%` Language ID accuracy** on a 24-utterance evaluation corpus, cutting Turns-to-Book by **`33.3%–40.0%`**.

4. **Context- & Friction-Adaptive Paraverbal Controller (CF-APC), Barge-In & Telemetry Lab**
   - Tracks a per-session **Conversation Friction Index (`CFI ∈ [0, 1]`)** with exponential recovery (`app/prosody_controller.py`) and adapts speech rate, pitch, pauses, and spoken list length (`verification_slow` `0.84×`, `friction_repair` `0.88×` top-2, `confirmation_clear` `0.91×`, `concise_listing` top-3 aloud while preserving full visual cards).
   - Browser voice layer (`web/assets/voice.js`) adds **sentence-pipelined TTS prefetch**, client-side **Time-to-First-Audio (TTFA)** reporting, and **hands-free acoustic barge-in** (Web Audio RMS monitor with echo guard and `220 ms` onset).
   - Includes a toggleable **Live Research Telemetry HUD** on `/` and a **Research Telemetry Lab** on `/insights` with live charts and CSV/JSON export (`/api/telemetry/export?format=csv|json`).

---

## Experimental Benchmark Summary

Full machine-readable results and tables are stored in [`research_results/experiment_summary.json`](research_results/experiment_summary.json) and [`research_results/experiment_tables.md`](research_results/experiment_tables.md).

| Experiment / Metric | Baseline | Proposed Riley | Measured Gain |
|---|---:|---:|---:|
| **Exp 1 — Task Completion Rate (TCR, 9 bookable tasks vs. `qwen2.5:3b`)** | 0.0% (0/9) | **100.0% (9/9)** | +100.0 pp |
| **Exp 1 — Hallucinated Booking Rate (HBR, 12 tasks)** | 33.3% (4/12) | **0.0% (0/12)** | -33.3 pp |
| **Exp 1 — Safety & Validation Accuracy (3 probes)** | 66.7% (2/3) | **100.0% (3/3)** | +33.3 pp |
| **Exp 1 — Mean Per-Turn Latency** | 5,049.94 ms | **1.53 ms** | 3,300.6× faster |
| **Exp 2 — Live OSM Provider Search (Cold)** | 789.56 ms | **904.16 ms** | 0.87× |
| **Exp 2 — Stalled Overpass (6 s stall → Hedged / Circuit Bypass)** | 6,044.25 ms | **1,611.06 ms / 53.22 ms** | 3.75× / 113.57× |
| **Exp 2 — Persistent SQLite Geo-Cache (After Restart)** | 789.56 ms | **1.79 ms** | 441.1× faster |
| **Exp 2 — In-Memory Hot Geo-Cache** | 789.56 ms | **0.59 ms** | — |
| **Exp 2 — Remote DB Audit Logging (2 writes/turn, controlled 220 ms REST model)** | 449.26 ms | **0.058 ms** | 7,745.9× faster |
| **Exp 2 — In-Memory CSV Index (1,610 Hotels / 413 Dentists)** | — | **0.230 ms / 0.212 ms** | Sub-ms |
| **Exp 3 — Bilingual NLU Slot F1 / Language ID (24 utterances)** | — | **100.0% / 100.0%** | 0.43 ms mean |
| **Exp 3 — Turns-to-Book (Hotel / Dentist / Doctor)** | 10 / 9 / 10 | **6 / 6 / 6** | -40.0% / -33.3% / -40.0% |
| **Exp 4 — Audio Cognitive-Load Words (Top-3 / High-Friction Top-2)** | 106–169 w | **46–56 w / 38–48 w** | -61.4% / -67.6% mean |

### Publication Figures

![Experiment 1: Neuro-Symbolic Guardrails vs. Pure 3B Local LLM](research_results/figures/fig1_neurosymbolic_ablation.png)

![Experiment 2: Speculative Hedged Geo-Racing, Persistent Cache & Async DB Write Queue](research_results/figures/fig2_geo_latency_speedup.png)

![Experiment 3: One-Shot Multi-Slot Hinglish / Indian Code-Switched Intake](research_results/figures/fig3_multislot_hinglish_turns.png)

![Experiment 4: Context- & Friction-Adaptive Paraverbal Controller (CF-APC)](research_results/figures/fig4_cfapc_prosody_cognitive_load.png)

---

## Quick Start

### 1. Install Dependencies & Configure Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-mic.txt
cp .env.example .env
```

### 2. Start Local Ollama LLM

```bash
ollama serve
ollama pull qwen2.5:3b
```

### 3. Choose Storage Backend (Explicit — No Silent Fallback)

- **Option A — Local SQLite (Zero Cloud Setup)**

  ```env
  STORAGE_BACKEND=sqlite
  SQLITE_PATH=./data/voice_agent.sqlite3
  ```

- **Option B — Supabase Free Cloud**

  Create a free Supabase project, run [`supabase/schema.sql`](supabase/schema.sql) (or [`supabase/migrations/20261121_full_schema_sync.sql`](supabase/migrations/20261121_full_schema_sync.sql) if upgrading an existing database) in the SQL Editor, then configure:

  ```env
  STORAGE_BACKEND=supabase
  SUPABASE_URL=https://YOUR_PROJECT.supabase.co
  SUPABASE_SERVICE_ROLE_KEY=YOUR_SERVICE_ROLE_KEY
  ```

  > Keep `SUPABASE_SERVICE_ROLE_KEY` strictly in your backend `.env`. Never commit `.env` or expose private keys in frontend code. If `STORAGE_BACKEND=supabase` is set with missing credentials, Riley fails loudly rather than silently switching to SQLite.

### 4. Run Riley

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://127.0.0.1:8000** for the voice/chat interface, `/bookings` for the persistent calendar & booking drawer, and `/insights` for analytics and the **Research Telemetry Lab**.

For the direct terminal microphone/speaker client:

```bash
python scripts/run_terminal.py
```

---

## Running Tests & Reproducing Benchmarks

```bash
# Run the full automated test suite (124 tests)
.venv/bin/pytest -q

# Reproduce Experiments 1–4 (tables + JSON saved to research_results/)
.venv/bin/python scripts/run_paper_experiments.py

# Regenerate 300 DPI Matplotlib figures (requires matplotlib & numpy)
python scripts/generate_paper_figures.py
```

### Included Curated Datasets

- [`data_hotels_ncr.csv`](data_hotels_ncr.csv) — **1,610** rated NCR hotel listings across **122** unique PIN codes (mean rating `4.22/5`, mean MCPR `0.803`).
- [`data_dentists_hospitals.csv`](data_dentists_hospitals.csv) — **413** rated Delhi dentist clinics across **29** unique PIN codes (mean rating `4.81/5`, mean MCPR `0.901`).

---

## Scope & Honest Data Limitations

- **Medicine & pharmacy excluded:** Drug, prescription, pharmacy, and Hindi equivalents (`dawai`, `medical store`) are strictly out of scope.
- **Simulated-only bookings:** Riley never contacts external providers or takes payments. Every calendar entry is transparently marked `demo_confirmed` (`actual_provider_booking: false`).
- **OpenStreetMap fair-use & completeness:** OSM is community-maintained; phone numbers, hours, ratings, and specialties may be missing or outdated. Riley never fabricates missing fields.
- **Flights:** Paid flight APIs (e.g., Amadeus) are intentionally disabled; Riley returns public flight-search links instead of invented fares.
- **Zero-cost architecture:** Local LLM, STT, TTS, backend, frontend, and SQLite run without paid subscriptions. See [`OPEN_SOURCE_AND_COSTS.md`](OPEN_SOURCE_AND_COSTS.md).
