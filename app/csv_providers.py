"""User-supplied provider CSVs (dentists, ...) stored in Riley's database and searched by PIN + rating.

* ``import_csv`` loads a CSV into the ``csv_providers`` table (SQLite or Supabase, whichever
  STORAGE_BACKEND selects). It is idempotent: re-importing never creates duplicates.
* ``search_dentists`` reads from that table. If the table is missing/empty (for example Supabase
  migration not run yet) it falls back to the bundled CSV file, so search never breaks.

The CSV only has city, category, name, pincode and rating. There are no addresses, phone numbers,
coordinates or availability, so nothing here claims them.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
from pathlib import Path

logger = logging.getLogger("csv_providers")

ROOT = Path(__file__).resolve().parent.parent
DENTIST_CSV = ROOT / "data_dentists_hospitals.csv"
TABLE = "csv_providers"
DENTIST_CATEGORY = "Dentist"

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS csv_providers(
    id TEXT PRIMARY KEY, category TEXT NOT NULL, name TEXT NOT NULL, pincode TEXT NOT NULL,
    rating REAL, city TEXT, price_text TEXT, source_file TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_csv_providers_lookup ON csv_providers(category, pincode, rating);
"""


# --------------------------------------------------------------------------- reading
def _row_id(category: str, name: str, pincode: str) -> str:
    return hashlib.sha256(f"{category}|{name}|{pincode}".encode()).hexdigest()[:16]


def read_csv(path: Path | str, category: str | None = None) -> list[dict]:
    """Read and normalise a provider CSV. Bad rows (no name / invalid PIN) are skipped."""
    path = Path(path)
    out, seen = [], set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        for raw in csv.DictReader(f):
            row = {str(k).strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            name = row.get("name", "")
            pin = re.sub(r"\D", "", row.get("pincode", ""))
            cat = (category or row.get("category") or "").strip()
            if not name or not cat or not re.fullmatch(r"[1-9]\d{5}", pin):
                continue
            try:
                rating = float(row.get("rating") or 0)
            except ValueError:
                rating = 0.0
            rid = _row_id(cat, name, pin)
            if rid in seen:
                continue
            seen.add(rid)
            out.append({"id": rid, "category": cat, "name": name, "pincode": pin, "rating": rating,
                        "city": row.get("city") or None, "price_text": row.get("price") or None,
                        "source_file": path.name})
    return out


# --------------------------------------------------------------------------- backend
def _default_repo():
    from app.db import supabase_client  # lazy: importing it builds the configured repository
    return supabase_client.repo


def _kind(repo) -> str:
    if hasattr(repo, "client"):
        return "supabase"
    if hasattr(repo, "_connect"):
        return "sqlite"
    return "file"


def ensure_table(repo=None) -> None:
    repo = repo or _default_repo()
    if _kind(repo) == "sqlite":
        with repo._connect() as db:
            db.executescript(_SQLITE_DDL)
    # Supabase: table comes from supabase/schema.sql or the migration.


def import_csv(path: Path | str = DENTIST_CSV, repo=None, category: str | None = None) -> dict:
    """Load a CSV into the database. Returns {'total', 'backend'}. Safe to run repeatedly."""
    repo = repo or _default_repo()
    rows = read_csv(path, category)
    kind = _kind(repo)
    if kind == "sqlite":
        ensure_table(repo)
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        with repo._connect() as db:
            db.executemany(
                "INSERT OR REPLACE INTO csv_providers(id,category,name,pincode,rating,city,price_text,source_file,created_at) "
                "VALUES(:id,:category,:name,:pincode,:rating,:city,:price_text,:source_file,:created_at)",
                [{**r, "created_at": now} for r in rows])
    elif kind == "supabase":
        for i in range(0, len(rows), 200):
            repo.client.table(TABLE).upsert(rows[i:i + 200], on_conflict="id").execute()
    else:
        raise RuntimeError("No database repository available to import into.")
    return {"total": len(rows), "backend": kind, "source_file": Path(path).name}


# --------------------------------------------------------------------------- querying
def _db_rows(category: str, pin: str | None, rating_min: float, repo) -> list[dict] | None:
    """Rows from the database, or None when the table is missing/empty (caller then uses the file)."""
    kind = _kind(repo)
    try:
        if kind == "sqlite":
            ensure_table(repo)
            with repo._connect() as db:
                total = db.execute("SELECT COUNT(*) FROM csv_providers WHERE category=?", (category,)).fetchone()[0]
                if not total:
                    return None
                sql, params = "SELECT * FROM csv_providers WHERE category=? AND rating>=?", [category, rating_min]
                if pin:
                    sql += " AND pincode=?"; params.append(pin)
                return [dict(r) for r in db.execute(sql, params).fetchall()]
        if kind == "supabase":
            probe = repo.client.table(TABLE).select("id").eq("category", category).limit(1).execute().data
            if not probe:
                return None
            q = repo.client.table(TABLE).select("*").eq("category", category).gte("rating", rating_min)
            if pin:
                q = q.eq("pincode", pin)
            return q.limit(1000).execute().data or []
    except Exception as exc:
        if id(repo) not in _autoload_failed:
            logger.warning("csv_providers table not usable (%s); using bundled CSV file", type(exc).__name__)
        if kind == "supabase":
            # Avoid immediately hammering an unreachable or missing Supabase csv_providers endpoint.
            _autoload_failed.add(id(repo))
    return None


_file_csv_cache: dict[str, tuple[float, list[dict]]] = {}


def _file_rows(category: str, pin: str | None, rating_min: float, path: Path) -> list[dict]:
    key = f"{path.resolve()}|{category or ''}"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = -1.0
    cached = _file_csv_cache.get(key)
    if cached and cached[0] == mtime:
        all_rows = cached[1]
    else:
        all_rows = read_csv(path, category)
        _file_csv_cache[key] = (mtime, all_rows)
    return [r for r in all_rows
            if r["category"].lower() == category.lower() and r["rating"] >= rating_min and (not pin or r["pincode"] == pin)]


_autoload_failed: set = set()


def _rows(category: str, pin: str | None, rating_min: float, repo, path: Path) -> tuple[list[dict], str]:
    if id(repo) in _autoload_failed and _kind(repo) == "supabase":
        # Table already verified missing for this process; avoid repeated 404 REST round-trips.
        return _file_rows(category, pin, rating_min, path), "csv_file"
    rows = _db_rows(category, pin, rating_min, repo)
    if rows is None and _kind(repo) in ("sqlite", "supabase") and path == DENTIST_CSV and id(repo) not in _autoload_failed:
        # First use: the bundled dentist list is not in the database yet -> load it once, then query the database.
        try:
            import_csv(path, repo)
            rows = _db_rows(category, pin, rating_min, repo)
        except Exception as exc:
            logger.warning("Could not load dentist CSV into database (%s); using bundled CSV file", type(exc).__name__)
            _autoload_failed.add(id(repo))
    if rows is not None:
        return rows, "database"
    return _file_rows(category, pin, rating_min, path), "csv_file"


def has_pin(postal_code: str, category: str = DENTIST_CATEGORY, repo=None, path: Path | str = DENTIST_CSV) -> bool:
    """True if this PIN has at least one record in the data set (ignoring rating)."""
    pin = str(postal_code or "").strip()
    if not re.fullmatch(r"[1-9]\d{5}", pin):
        return False
    try:
        repo = repo or _default_repo()
    except Exception:
        repo = None
    rows, _ = _rows(category, pin, 0.0, repo, Path(path))
    return bool(rows)


def search_dentists(postal_code: str, rating_preference: float = 0.0, limit: int = 12,
                    repo=None, path: Path | str = DENTIST_CSV) -> dict:
    """Dentists in exactly this PIN with rating >= rating_preference, best rated first."""
    import time
    from app.ranking import score_csv_provider
    t0 = time.perf_counter()
    pin = str(postal_code or "").strip()
    if not re.fullmatch(r"[1-9]\d{5}", pin):
        return {"error": "Please provide a valid six-digit Indian PIN code."}
    try:
        rating_min = float(rating_preference or 0)
    except (TypeError, ValueError):
        return {"error": "Rating preference must be between 0 and 5."}
    if not 0 <= rating_min <= 5:
        return {"error": "Rating preference must be between 0 and 5."}
    try:
        repo = repo or _default_repo()
    except Exception:
        repo = None
    try:
        rows, source = _rows(DENTIST_CATEGORY, pin, rating_min, repo, Path(path))
    except Exception as exc:
        return {"error": f"Dentist dataset could not be read ({type(exc).__name__})."}
    rows.sort(key=lambda r: (-float(r.get("rating") or 0), str(r["name"]).casefold()))
    options = []
    for r in rows:
        item = {
            "id": "csvdentist:" + str(r["id"]), "type": "healthcare", "booking_type": "healthcare",
            "provider_type": "dentist", "provider_category": "dentist", "name": r["name"],
            "location": f"PIN {pin}" + (f", {r['city']}" if r.get("city") else ""),
            "postal_code": pin, "city": r.get("city"), "rating": float(r.get("rating") or 0),
            "data_source": "User-supplied dentist CSV (" + ("database" if source == "database" else "file") + ")",
            "actual_availability_verified": False, "duration_minutes": 30, "capacity": 1,
        }
        item.update(score_csv_provider(item, prior_mean=4.81))
        options.append(item)
    from app.booking_calendar import register_real_resource
    for item in options:
        register_real_resource({**item, "provider": item})
    shown = options[:max(1, min(int(limit), 20))]
    return {
        "category": "dentist", "postal_code": pin, "rating_minimum": rating_min,
        "count": len(options), "options": shown, "storage": source,
        "retrieval_strategy": "database_indexed" if source == "database" else "indexed_memory_csv",
        "retrieval_latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "data_source": "User-supplied dentist CSV",
        "radius_notice": "The dentist list has PIN codes and ratings only: exact-PIN matches, no addresses, phone numbers or distances.",
        "availability_notice": "Appointment slots are Riley's simulated calendar only; the clinic is not contacted.",
    }
