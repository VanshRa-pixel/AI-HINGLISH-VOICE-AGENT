# Hotel CSV integration fix

- Bundled `data_hotels_ncr.csv` copied from the user's `ncr_data_v2.csv` (1,610 rows).
- Added and exposed `search_csv_hotels` as a model tool.
- Hotel intake now asks guest count, PIN, then minimum rating.
- Hotel search returns actual names from CSV and filters by exact PIN + minimum rating.
- Hotel search results are spoken deterministically (no `[Display hotel options]` placeholder).
- Sample prices are generated and explicitly labelled as estimates. Room fit is only a suggestion.
- Results register resource IDs for Riley's simulated calendar workflow.

## Important source limitation
The supplied CSV has only category, name, pincode, rating and price. It has no coordinates, addresses, room inventory or verified rates. Therefore exact 10 km radius and real availability cannot be calculated or verified from this file. This build does not falsely claim otherwise; it returns exact-PIN matches.

Calendar entries remain Riley-only simulated entries; no hotel is contacted and no external reservation is made.
