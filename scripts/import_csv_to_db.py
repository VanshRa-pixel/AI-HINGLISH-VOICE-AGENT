"""Load provider CSVs into the database (SQLite or Supabase, per STORAGE_BACKEND in .env).

    python scripts/import_csv_to_db.py                       # dentists (bundled file)
    python scripts/import_csv_to_db.py my_other_file.csv ... # any CSV with category,name,pincode,rating

Safe to run many times: rows are keyed by category+name+PIN, so nothing is duplicated.
For Supabase, run supabase/migrations/20261121_csv_providers_and_booking_summary.sql first.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.csv_providers import DENTIST_CSV, import_csv  # noqa: E402


def main(paths: list[str]) -> None:
    for p in (paths or [str(DENTIST_CSV)]):
        result = import_csv(p)
        print(f"{result['source_file']}: {result['total']} rows -> {result['backend']} table csv_providers")


if __name__ == "__main__":
    main(sys.argv[1:])
