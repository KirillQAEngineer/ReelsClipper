"""Схема v5 (#114): таблица статистики опубликованных Reels и миграция с v4."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from reelsclipper.store import SCHEMA_VERSION, Store

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def test_migration_v4_to_v5_adds_media_stats(tmp_path: Path) -> None:
    db = tmp_path / "rc.db"
    Store(db).close()
    conn = sqlite3.connect(db)
    conn.executescript("DROP TABLE media_stats; PRAGMA user_version = 4;")
    conn.close()

    with Store(db) as store:
        assert store.media_stats(["m1"]) == {}
        store.save_media_stats({"m1": {"likes": 5, "comments": 1, "views": None}}, NOW)
        later = NOW + timedelta(hours=1)
        store.save_media_stats({"m1": {"likes": 9, "comments": 2, "views": 300}}, later)
        assert store.media_stats(["m1", "m2"]) == {
            "m1": {"likes": 9, "comments": 2, "views": 300, "updated_at": later}
        }
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 14
