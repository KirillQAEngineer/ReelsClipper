"""Хранение шаблонов, схема v3 (фича 004, data-model.md › «Схема SQLite v3», R2, R6)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reelsclipper.models import IgAccount, PublicationTemplate
from reelsclipper.store import (
    SCHEMA_VERSION,
    BrokenTemplate,
    Store,
    TemplateConflict,
)

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _v2_db(path: Path) -> None:
    """База фичи 002: без колонок шаблона у задач, user_version = 2, аккаунт подключён."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE jobs (id TEXT PRIMARY KEY, url TEXT NOT NULL, source_key TEXT,
          job_dir TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
          current_stage TEXT, error TEXT, created_at TEXT NOT NULL, started_at TEXT,
          finished_at TEXT);
        INSERT INTO jobs VALUES ('20261130-065810-692a89', 'https://youtu.be/x', 'youtube:x',
          '/tmp/j', 'auto', 'done', NULL, NULL, '2026-11-30T06:58:10+00:00', NULL, NULL);
        CREATE TABLE ig_account (id INTEGER PRIMARY KEY CHECK (id = 1), ig_user_id TEXT NOT NULL,
          username TEXT NOT NULL, account_type TEXT NOT NULL, token_issued_at TEXT NOT NULL,
          token_expires_at TEXT NOT NULL, status TEXT NOT NULL, last_warned_at TEXT);
        INSERT INTO ig_account VALUES (1, '1784', 'kirill', 'MEDIA_CREATOR',
          '2026-11-30T00:00:00+00:00', '2027-01-29T00:00:00+00:00', 'active', NULL);
        PRAGMA user_version = 2;
        """
    )
    conn.commit()
    conn.close()


def test_migration_v2_to_v3(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    _v2_db(db)
    with Store(db) as s:
        job = s.list_jobs()[0]
        assert job.account_key == "ig:1784"
        assert job.template_id is None
        assert s.list_templates("ig:1784") == []  # «Стандартный» создаёт сервис лениво
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 10
    conn.close()
    Store(db).close()


def test_crud_and_single_default(store: Store) -> None:
    a = store.save_template(PublicationTemplate(name="A"))
    b = store.save_template(PublicationTemplate(name="B"))
    assert a.is_default and not b.is_default  # первый шаблон аккаунта основной
    store.set_default_template(b.id or 0)
    assert [t.name for t in store.list_templates("default") if t.is_default] == ["B"]
    c = store.save_template(PublicationTemplate(name="C", is_default=True))
    assert store.default_template("default") == c
    store.delete_template(c.id or 0)  # основной уходит, основным становится самый старый
    assert store.default_template("default") == store.get_template(a.id or 0)
    store.delete_template(a.id or 0)
    assert [t.name for t in store.list_templates("default") if t.is_default] == ["B"]
    with pytest.raises(TemplateConflict):  # единственный шаблон аккаунта
        store.delete_template(b.id or 0)


def test_version_grows_only_on_body_change(store: Store) -> None:
    t = store.save_template(PublicationTemplate(name="A"))
    assert store.save_template(t.model_copy(update={"name": "A2"})).version == 1
    t2 = store.save_template(t.model_copy(update={"caption_formula": "{text}"}))
    assert t2.version == 2 and t2.caption_formula == "{text}"


def test_name_unique_per_account(store: Store) -> None:
    store.save_template(PublicationTemplate(name="A"))
    with pytest.raises(TemplateConflict) as exc:
        store.save_template(PublicationTemplate(name="A"))
    assert exc.value.field == "name"
    store.save_template(PublicationTemplate(name="A", account_key="ig:2"))  # другой аккаунт


def test_job_template_and_delete_resets(store: Store, tmp_path: Path) -> None:
    t = store.save_template(PublicationTemplate(name="A"))
    t2 = store.save_template(PublicationTemplate(name="B"))
    job = store.create_job("https://youtu.be/x", tmp_path / "jobs", template_id=t2.id)
    assert store.get_job(job.id).template_id == t2.id
    assert store.template_job_counts() == {t2.id: 1}
    store.delete_template(t2.id or 0)
    assert store.get_job(job.id).template_id is None
    assert t.id is not None


def test_broken_body(store: Store) -> None:
    t = store.save_template(PublicationTemplate(name="A"))
    store._conn.execute("UPDATE templates SET body = '{oops' WHERE id = ?", (t.id,))
    with pytest.raises(BrokenTemplate):
        store.get_template(t.id or 0)


def test_move_default_to_account(store: Store, tmp_path: Path) -> None:
    store.save_template(PublicationTemplate(name="Мой"))
    job = store.create_job("https://youtu.be/x", tmp_path / "jobs")
    assert job.account_key == "default"
    store.upsert_account(
        IgAccount(
            ig_user_id="1784",
            username="k",
            account_type="MEDIA_CREATOR",
            token_issued_at=NOW,
            token_expires_at=NOW + timedelta(days=60),
        )
    )
    assert store.current_account_key() == "ig:1784"
    assert store.move_account_templates("default", "ig:1784") == 1
    assert store.get_job(job.id).account_key == "ig:1784"
    assert store.list_templates("default") == []
    # повторный вход того же аккаунта ничего не переносит
    store.save_template(PublicationTemplate(name="Ещё"))
    assert store.move_account_templates("default", "ig:1784") == 0


def test_two_accounts_have_own_defaults(store: Store) -> None:
    a = store.save_template(PublicationTemplate(name="A", account_key="ig:1"))
    b = store.save_template(PublicationTemplate(name="A", account_key="ig:2"))
    assert a.is_default and b.is_default
    assert store.default_template("ig:1") == a
    assert store.default_template("ig:2") == b
    assert store.account_keys() == ["ig:1", "ig:2"]
