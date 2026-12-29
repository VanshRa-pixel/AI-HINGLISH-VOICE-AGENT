from unittest.mock import patch

import pytest

from app import db as db_package
import app.db.supabase_client as storage


def test_local_sqlite_mode_does_not_need_supabase_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.settings, "storage_backend", "sqlite")
    monkeypatch.setattr(storage.settings, "sqlite_path", str(tmp_path / "riley.sqlite3"))
    monkeypatch.setattr(storage.settings, "supabase_url", "")
    monkeypatch.setattr(storage.settings, "supabase_service_role_key", "")
    repo = storage.build_repository()
    assert isinstance(repo, storage.SQLiteRepo)


def test_supabase_mode_requires_credentials_without_sqlite_fallback(monkeypatch):
    monkeypatch.setattr(storage.settings, "storage_backend", "supabase")
    monkeypatch.setattr(storage.settings, "supabase_url", "")
    monkeypatch.setattr(storage.settings, "supabase_service_role_key", "")
    with pytest.raises(RuntimeError, match="No local fallback"):
        storage.build_repository()


def test_supabase_mode_uses_supabase_repository(monkeypatch):
    class FakeSupabaseRepo:
        client = object()
    monkeypatch.setattr(storage.settings, "storage_backend", "supabase")
    monkeypatch.setattr(storage.settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(storage.settings, "supabase_service_role_key", "test-only-secret")
    with patch.object(storage, "SupabaseRepo", FakeSupabaseRepo):
        repo = storage.build_repository()
    assert isinstance(repo, FakeSupabaseRepo)


def test_invalid_storage_backend_is_rejected(monkeypatch):
    monkeypatch.setattr(storage.settings, "storage_backend", "mystery")
    with pytest.raises(RuntimeError, match="STORAGE_BACKEND"):
        storage.build_repository()


def test_explicit_sqlite_mode_wins_even_if_supabase_credentials_exist(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.settings, "storage_backend", "sqlite")
    monkeypatch.setattr(storage.settings, "sqlite_path", str(tmp_path / "local.sqlite3"))
    monkeypatch.setattr(storage.settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(storage.settings, "supabase_service_role_key", "test-only-secret")
    repo = storage.build_repository()
    assert isinstance(repo, storage.SQLiteRepo)
