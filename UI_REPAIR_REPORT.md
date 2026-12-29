# Riley UI repair — 15 November 2026

- Replaced People and Bookings pages with database-driven lists and explicit empty states; no prefilled sample customer/provider/booking records are rendered.
- Replaced Insights and Brain demo surfaces with honest empty/configuration states rather than fabricated counts or names.
- Unified the workspace pages on a light lavender/white/purple theme and text-based Riley wordmark.
- Fixed Talk to Riley header navigation destinations. Legacy `/stitch/*.html` demo exports now redirect to the canonical database-driven pages so stale sample records cannot be opened through those old URLs.
- Voice page navigation links now point to the correct destinations and its header uses the inline Riley wordmark.

## Verification
- Python compileall passed.
- `STORAGE_BACKEND=sqlite SQLITE_PATH=/tmp/riley_final_verify.sqlite3 pytest -q`: 69 passed.
- These checks do not establish that the user's Mac microphone, local Ollama model, Supabase credentials, or physical full-duplex barge-in are working. Those require running the app in the user's environment.
