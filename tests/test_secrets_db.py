"""Encrypted secrets, preferences and additive migrations."""

from __future__ import annotations

import sqlite3

from sqlalchemy import text

from core import config, database, secret_storage
from core.database import Secret, get_pref, get_secret, set_pref, set_secret


def test_encrypt_round_trip(env) -> None:
    sealed = secret_storage.encrypt("my-api-key-123")
    assert sealed.startswith("enc:") and "my-api-key" not in sealed
    assert secret_storage.decrypt(sealed) == "my-api-key-123"
    assert secret_storage.encrypt(sealed) == sealed
    assert secret_storage.encrypt("") == ""
    assert secret_storage.decrypt("plain") == "plain"
    assert secret_storage.is_encrypted(sealed)


def test_key_file_is_made_on_first_use_only(env) -> None:
    key = config.settings.app_key_path
    assert not key.exists()
    secret_storage.encrypt("x")
    assert key.exists()


def test_a_wrong_key_reads_as_empty(env) -> None:
    sealed = secret_storage.encrypt("value")
    config.settings.app_key_path.write_bytes(b"A" * 43 + b"=")
    secret_storage.reset_for_tests()
    assert secret_storage.decrypt(sealed) == ""


def test_hint() -> None:
    assert secret_storage.hint("abcdefgh1234") == "1234"
    assert secret_storage.hint("short") == "••••"


def test_secret_column_holds_ciphertext(db) -> None:
    set_secret(db, "model.apiKey", "test-key-abcdef")
    db.commit()
    assert get_secret(db, "model.apiKey") == "test-key-abcdef"
    raw = sqlite3.connect(config.settings.db_path).execute("select value, hint from secrets").fetchone()
    assert raw[0].startswith("enc:") and "test-key" not in raw[0]
    assert raw[1] == "cdef"
    set_secret(db, "model.apiKey", "second-key-9999")
    db.commit()
    assert db.query(Secret).count() == 1 and get_secret(db, "model.apiKey") == "second-key-9999"


def test_prefs(db) -> None:
    assert get_pref(db, "missing", "fallback") == "fallback"
    set_pref(db, "theme", "dark")
    set_pref(db, "allowedHosts", ["a.example.com"])
    db.commit()
    assert get_pref(db, "theme") == "dark"
    assert get_pref(db, "allowedHosts") == ["a.example.com"]


def test_missing_columns_are_added(env) -> None:
    database.dispose()
    path = config.settings.db_path
    path.unlink()
    conn = sqlite3.connect(path)
    conn.execute("create table egress_events (id integer primary key, at integer, host varchar(255))")
    conn.commit()
    conn.close()
    database.init_db()
    with database.engine().connect() as connection:
        columns = {row[1] for row in connection.execute(text("pragma table_info(egress_events)"))}
    assert {"result", "reason", "purpose", "bytes_out"} <= columns
    assert database._add_missing_columns(database.engine()) == []


def test_wal_mode(env) -> None:
    with database.engine().connect() as connection:
        assert connection.execute(text("pragma journal_mode")).scalar() == "wal"
