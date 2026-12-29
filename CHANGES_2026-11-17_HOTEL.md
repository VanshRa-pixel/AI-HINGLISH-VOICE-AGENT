
## Hotel CSV pilot repair (2026-11-17)

- Bundled the supplied `ncr_data_v2.csv` as `data_hotels_ncr.csv` (1,610 rows).
- Exposed `search_csv_hotels` as a real Ollama tool and registered it in the allow-list.
- Added guided hotel intake: guest count → PIN → minimum rating.
- Hotel results are spoken from tool output by deterministic response formatting, preventing `[Display hotel options]` placeholders.
- Hotel cards now show name, CSV rating, sample estimate and suggested room fit; choose action sends the selected hotel name back to Riley.
- Selected search results and resource IDs are kept in session context for simulated calendar creation.
- Hotel entries remain simulated in Riley's calendar; no provider is contacted.

### CSV limitations
The supplied CSV has `category`, `name`, `pincode`, `rating`, and `price` only. It does not contain property coordinates, street addresses, room inventory, or verified per-night tariffs. The current reliable filter is exact PIN + minimum rating; a verified 10 km radius cannot be calculated from the available columns. Generated prices are sample estimates and availability is unverified.
