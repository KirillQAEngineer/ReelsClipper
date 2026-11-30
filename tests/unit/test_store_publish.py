"""Хранилище фичи 002: миграция, аккаунт, публикации (data-model.md фичи 002)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reelsclipper.models import (
    IgAccount,
    IgAccountStatus,
    JobStatus,
    PublicationStatus,
    Stage,
    StageStatus,
)
from reelsclipper.store import SCHEMA_VERSION, Store, StoreError

T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


def _old_db(path: Path) -> None:
    """База фичи 001: этапы без prepare, user_version = 0."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE jobs (id TEXT PRIMARY KEY, url TEXT NOT NULL, source_key TEXT,
          job_dir TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
          current_stage TEXT, error TEXT, created_at TEXT NOT NULL, started_at TEXT,
          finished_at TEXT);
        CREATE TABLE stages (job_id TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
          started_at TEXT, finished_at TEXT, outputs TEXT NOT NULL DEFAULT '[]', error TEXT,
          PRIMARY KEY (job_id, stage));
        """
    )
    conn.execute(
        "INSERT INTO jobs VALUES ('20261130-065810-692a89', 'https://youtu.be/x', 'youtube:x',"
        " '/tmp/j', 'auto', 'done', NULL, NULL, '2026-11-30T06:58:10+00:00', NULL, NULL)"
    )
    for st in ("download", "analyze", "select", "render", "metadata", "report"):
        conn.execute(
            "INSERT INTO stages (job_id, stage, status) VALUES (?, ?, 'done')",
            ("20261130-065810-692a89", st),
        )
    conn.commit()
    conn.close()


def test_migration_adds_prepare_stage(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    _old_db(db)
    with Store(db) as store:
        job = store.get_job("20261130-065810-692a89")
        assert job.status == JobStatus.DONE
        assert store.get_stage(job.id, Stage.PREPARE).status == StageStatus.PENDING
        assert store.get_stage(job.id, Stage.REPORT).status == StageStatus.DONE
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    conn.close()
    Store(db).close()  # повторное открытие не ломается


def _account(**kw: object) -> IgAccount:
    data: dict[str, object] = {
        "ig_user_id": "1784",
        "username": "kirill",
        "account_type": "MEDIA_CREATOR",
        "token_issued_at": T0,
        "token_expires_at": T0 + timedelta(days=60),
    }
    return IgAccount.model_validate(data | kw)


def test_account_single_row(store: Store) -> None:
    assert store.get_account() is None
    store.upsert_account(_account())
    store.upsert_account(_account(username="kirill2"))
    acc = store.get_account()
    assert acc is not None and acc.username == "kirill2"
    assert store.set_account_status(IgAccountStatus.EXPIRED).status == IgAccountStatus.EXPIRED
    store.delete_account()
    assert store.get_account() is None
    with pytest.raises(StoreError):
        store.update_account(status=IgAccountStatus.ACTIVE)


def test_publications_unique_per_clip(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("https://youtu.be/a", jobs_dir)
    added = store.add_publications(job.id, [(1, T0), (2, T0 + timedelta(days=1))])
    assert [p.clip_index for p in added] == [1, 2]
    again = store.add_publications(job.id, [(1, T0 + timedelta(days=5)), (3, T0)])
    assert [p.clip_index for p in again] == [3]
    assert store.get_publication(added[0].id).slot_at == T0
    assert [p.clip_index for p in store.job_publications(job.id)] == [1, 2, 3]


def test_due_and_inflight(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("https://youtu.be/b", jobs_dir)
    p1, p2, p3 = store.add_publications(
        job.id, [(1, T0), (2, T0 + timedelta(hours=1)), (3, T0 - timedelta(hours=1))]
    )
    assert [p.id for p in store.due_publications(T0)] == [p3.id, p1.id]
    store.update_publication(p3.id, next_attempt_at=T0 + timedelta(minutes=5))
    assert [p.id for p in store.due_publications(T0)] == [p1.id]
    store.update_publication(p1.id, status=PublicationStatus.UPLOADING, container_id="c1")
    assert [p.id for p in store.inflight_publications()] == [p1.id]
    assert [p.id for p in store.list_publications((PublicationStatus.QUEUED,))] == [p3.id, p2.id]
    assert len(store.list_publications()) == 3


def test_update_publication_validates(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("https://youtu.be/c", jobs_dir)
    (p,) = store.add_publications(job.id, [(1, T0)])
    with pytest.raises(StoreError):
        store.update_publication(p.id, job_id="other")
    with pytest.raises(ValueError):
        store.update_publication(p.id, status=PublicationStatus.PUBLISHED)
    done = store.update_publication(
        p.id,
        status=PublicationStatus.PUBLISHED,
        media_id="179",
        permalink="https://www.instagram.com/reel/abc/",
        published_at=T0,
        caught_up=True,
    )
    again = store.get_publication(p.id)
    assert again.status == PublicationStatus.PUBLISHED
    assert again.caught_up is True
    assert again.updated_at >= done.queued_at
