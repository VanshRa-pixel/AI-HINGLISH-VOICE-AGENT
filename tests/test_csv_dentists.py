"""Dentist CSV -> database -> PIN/rating search -> simulated calendar booking."""
import datetime as dt
from pathlib import Path

from app.csv_providers import DENTIST_CSV, has_pin, import_csv, read_csv, search_dentists


def _repo(tmp_path):
    from app.db.supabase_client import SQLiteRepo
    return SQLiteRepo(str(Path(tmp_path) / "riley.sqlite3"))


def _count(repo):
    with repo._connect() as db:
        return db.execute("SELECT COUNT(*) FROM csv_providers WHERE category='Dentist'").fetchone()[0]


def test_import_is_idempotent_and_search_reads_the_database(tmp_path):
    repo = _repo(tmp_path)
    total = len(read_csv(DENTIST_CSV))
    assert total > 300
    assert import_csv(DENTIST_CSV, repo)["total"] == total
    assert import_csv(DENTIST_CSV, repo)["total"] == total      # run twice: no duplicates
    assert _count(repo) == total
    result = search_dentists("110001", 4.8, repo=repo)
    assert result["storage"] == "database" and result["count"] > 0
    assert all(o["postal_code"] == "110001" and o["rating"] >= 4.8 for o in result["options"])
    ratings = [o["rating"] for o in result["options"]]
    assert ratings == sorted(ratings, reverse=True)
    assert all(o["booking_type"] == "healthcare" and o["provider_type"] == "dentist" for o in result["options"])


def test_search_falls_back_to_the_csv_file_when_no_database_table():
    class NoDb:        # neither SQLite nor Supabase
        pass
    result = search_dentists("110001", 0, repo=NoDb())
    assert result["storage"] == "csv_file" and result["count"] > 0


def test_bad_input_and_unknown_pin(tmp_path):
    repo = _repo(tmp_path)
    assert "error" in search_dentists("123", 0, repo=repo)
    assert "error" in search_dentists("110001", 9, repo=repo)
    assert search_dentists("999999", 0, repo=repo)["count"] == 0
    assert has_pin("110001", repo=repo) and not has_pin("999999", repo=repo)


def test_dentist_result_can_be_booked_in_the_simulated_calendar(tmp_path, monkeypatch):
    from app.booking_calendar import CATALOG, calendar_service
    from app.config import settings
    CATALOG.clear()
    monkeypatch.setattr(settings, "storage_backend", "sqlite")
    monkeypatch.setattr(calendar_service, "path", Path(tmp_path) / "calendar.sqlite3")
    calendar_service.__init__()
    pick = search_dentists("110001", 4.5, repo=_repo(tmp_path))["options"][0]
    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    slots = calendar_service.availability("healthcare", pick["id"], day)["slots"]
    saved = calendar_service.create("healthcare", pick["id"], day, slots[0], "", "check-up", "cust", "call")
    assert saved["status"] == "demo_confirmed" and saved["resource"] == pick["name"]
    CATALOG.clear()


def test_first_search_loads_the_bundled_list_into_the_database_automatically(tmp_path):
    repo = _repo(tmp_path)
    assert search_dentists("110059", 0, repo=repo)["storage"] == "database"
    assert _count(repo) == len(read_csv(DENTIST_CSV))
