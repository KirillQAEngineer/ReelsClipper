"""Схема версии 4 (фича 005): несколько аккаунтов, баннеры, публикации и вид задачи."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from reelsclipper.models import IgAccount, IgAccountStatus, IgAccountType, JobKind
from reelsclipper.store import SCHEMA_VERSION, Store

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _v3_db(path: Path) -> None:
    """База фичи 004: один аккаунт в ``ig_account``, задача по шаблону, публикация."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE jobs (id TEXT PRIMARY KEY, url TEXT NOT NULL, source_key TEXT,
          job_dir TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
          current_stage TEXT, error TEXT, created_at TEXT NOT NULL, started_at TEXT,
          finished_at TEXT, account_key TEXT NOT NULL DEFAULT 'default', template_id INTEGER,
          content_type TEXT NOT NULL DEFAULT 'other');
        INSERT INTO jobs VALUES ('20261130-065810-692a89', 'https://youtu.be/x', 'youtube:x',
          '/tmp/j', 'auto', 'done', NULL, NULL, '2026-11-30T06:58:10+00:00', NULL, NULL,
          'ig:42', 1, 'film');
        CREATE TABLE ig_account (id INTEGER PRIMARY KEY CHECK (id = 1), ig_user_id TEXT NOT NULL,
          username TEXT NOT NULL, account_type TEXT NOT NULL, token_issued_at TEXT NOT NULL,
          token_expires_at TEXT NOT NULL, status TEXT NOT NULL, last_warned_at TEXT);
        INSERT INTO ig_account VALUES (1, '1784', 'kirill', 'MEDIA_CREATOR',
          '2026-11-30T00:00:00+00:00', '2027-01-29T00:00:00+00:00', 'active', NULL);
        PRAGMA user_version = 3;
        """
    )
    conn.commit()
    conn.close()


def _account(uid: str, name: str) -> IgAccount:
    return IgAccount(
        ig_user_id=uid,
        username=name,
        account_type=IgAccountType.BUSINESS,
        token_issued_at=NOW,
        token_expires_at=NOW + timedelta(days=60),
    )


def test_migration_v3_to_v4(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    _v3_db(db)
    with Store(db) as s:
        acc = s.get_account()
        assert acc is not None and acc.is_default and acc.username == "kirill"
        assert [a.ig_user_id for a in s.list_accounts()] == ["1784"]
        job = s.list_jobs()[0]
        # Аккаунт задачи из 004 не перетирается основным аккаунтом.
        assert job.account_key == "ig:42" and job.kind == JobKind.LINK
        assert s.current_account_key() == "ig:1784"
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 13
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"ig_accounts", "banners"} <= tables and "ig_account" not in tables
    cols = {r[1] for r in conn.execute("PRAGMA table_info(publications)")}
    assert {"account_id", "fixed"} <= cols
    conn.close()
    with Store(db) as s:  # повторное открытие ничего не меняет
        assert len(s.list_accounts()) == 1


def test_several_accounts_and_default(store: Store) -> None:
    first = store.upsert_account(_account("1", "first"))
    second = store.upsert_account(_account("2", "second"))
    assert first.is_default and not second.is_default
    # Повторный вход обновляет, а не дублирует, и не снимает основной.
    again = store.upsert_account(_account("1", "first_renamed"))
    assert again.id == first.id and again.is_default
    assert len(store.list_accounts()) == 2
    assert store.find_account("@second") == second
    assert store.find_account(str(second.id)) == second
    assert second.id is not None
    store.set_default_account(second.id)
    assert store.get_account() == store.get_account(second.id)
    assert store.current_account_key() == "ig:2"
    store.set_account_status(IgAccountStatus.EXPIRED, first.id)
    assert store.get_account(first.id).status == IgAccountStatus.EXPIRED  # type: ignore[union-attr]
    store.delete_account(second.id)
    left = store.get_account()
    assert left is not None and left.id == first.id and left.is_default
    store.delete_account()
    assert store.get_account() is None and store.list_accounts() == []
