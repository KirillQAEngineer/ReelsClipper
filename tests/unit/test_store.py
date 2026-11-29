from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from reelsclipper.models import STAGES, JobMode, JobStatus, Stage, StageStatus
from reelsclipper.store import InvalidTransition, JobNotFound, Store, new_job_id


def test_new_job_id_format() -> None:
    assert re.match(r"^\d{8}-\d{6}-[0-9a-f]{6}$", new_job_id())


def test_create_job_with_six_pending_stages(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("https://youtu.be/abc", jobs_dir, JobMode.PICK)
    assert job.status == JobStatus.CREATED
    assert job.job_dir == jobs_dir / job.id
    assert "abc" not in job.id
    stages = store.get_stages(job.id)
    assert [s.stage for s in stages] == list(STAGES)
    assert all(s.status == StageStatus.PENDING for s in stages)
    assert store.get_job(job.id) == job


def test_wal_mode(store: Store) -> None:
    conn = sqlite3.connect(store.db_path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_get_unknown_job(store: Store) -> None:
    with pytest.raises(JobNotFound):
        store.get_job("20200101-000000-000000")


def test_find_by_source_key(store: Store, jobs_dir: Path) -> None:
    assert store.find_by_source_key("youtube:abc") is None
    first = store.create_job("https://youtu.be/abc", jobs_dir, source_key="youtube:abc")
    store.create_job("https://youtu.be/other", jobs_dir, source_key="youtube:other")
    found = store.find_by_source_key("youtube:abc")
    assert found is not None and found.id == first.id
    second = store.create_job("https://www.youtube.com/watch?v=abc", jobs_dir)
    store.update_job(second.id, source_key="youtube:abc")
    latest = store.find_by_source_key("youtube:abc")
    assert latest is not None and latest.id == second.id


def test_status_transitions(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    with pytest.raises(InvalidTransition):
        store.update_job(job.id, status=JobStatus.DONE)
    job = store.update_job(job.id, status=JobStatus.RUNNING, current_stage=Stage.SELECT)
    job = store.update_job(job.id, status=JobStatus.WAITING_SELECTION)
    with pytest.raises(InvalidTransition):
        store.update_job(job.id, status=JobStatus.DONE)
    job = store.update_job(job.id, status=JobStatus.RUNNING)
    job = store.update_job(job.id, status=JobStatus.FAILED, error="Прервано")
    assert store.get_job(job.id).error == "Прервано"
    job = store.update_job(job.id, status=JobStatus.RUNNING, error=None)
    job = store.update_job(job.id, status=JobStatus.DONE)
    assert store.get_job(job.id).status == JobStatus.DONE
    with pytest.raises(InvalidTransition):
        store.update_job(job.id, status=JobStatus.FAILED)


def test_stage_done_requires_outputs(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    store.set_stage(job.id, Stage.DOWNLOAD, StageStatus.RUNNING)
    assert store.get_stage(job.id, Stage.DOWNLOAD).started_at is not None
    outputs = ["source/video.mp4", "source/info.json"]
    store.set_stage(job.id, Stage.DOWNLOAD, StageStatus.DONE, outputs=outputs)
    run = store.get_stage(job.id, Stage.DOWNLOAD)
    assert run.outputs == outputs and run.finished_at is not None
    assert not store.stage_is_done(job, Stage.DOWNLOAD)  # файлов нет
    assert store.first_unfinished_stage(job) == Stage.DOWNLOAD

    (job.job_dir / "source").mkdir(parents=True)
    (job.job_dir / "source/video.mp4").write_bytes(b"v")
    assert not store.stage_is_done(job, Stage.DOWNLOAD)  # одного файла нет
    (job.job_dir / "source/info.json").write_text("{}")
    assert store.stage_is_done(job, Stage.DOWNLOAD)
    assert store.first_unfinished_stage(job) == Stage.ANALYZE


def test_stage_done_without_outputs_is_not_done(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    store.set_stage(job.id, Stage.DOWNLOAD, StageStatus.DONE, outputs=[])
    assert not store.stage_is_done(job, Stage.DOWNLOAD)


def test_failed_stage_and_reset(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    job.job_dir.mkdir(parents=True)
    (job.job_dir / "x").write_text("1")
    for s in STAGES:
        store.set_stage(job.id, s, StageStatus.DONE, outputs=["x"])
    assert store.first_unfinished_stage(job) is None
    store.set_stage(job.id, Stage.RENDER, StageStatus.FAILED, error="Ошибка кодирования")
    assert store.get_stage(job.id, Stage.RENDER).error == "Ошибка кодирования"
    store.reset_stages_from(job.id, Stage.RENDER)
    statuses = {r.stage: r.status for r in store.get_stages(job.id)}
    assert statuses[Stage.SELECT] == StageStatus.DONE
    assert all(
        statuses[s] == StageStatus.PENDING for s in (Stage.RENDER, Stage.METADATA, Stage.REPORT)
    )
    assert store.first_unfinished_stage(job) == Stage.RENDER


def test_list_jobs_limit_and_last(store: Store, jobs_dir: Path) -> None:
    assert store.last_job() is None
    ids = [store.create_job(f"u{i}", jobs_dir).id for i in range(5)]
    listed = store.list_jobs(limit=3)
    assert len(listed) == 3
    assert set(j.id for j in store.list_jobs()) == set(ids)
    last = store.last_job()
    assert last is not None and last.id == listed[0].id


def test_find_by_dir_and_persistence(settings_db: Path, jobs_dir: Path) -> None:
    with Store(settings_db) as s1:
        job = s1.create_job("u", jobs_dir)
    with Store(settings_db) as s2:
        assert s2.get_job(job.id) == job
        found = s2.find_by_dir(job.job_dir)
        assert found is not None and found.id == job.id
        assert s2.find_by_dir(jobs_dir / "nope") is None


@pytest.fixture
def settings_db(tmp_path: Path) -> Path:
    return tmp_path / "db" / "reelsclipper.db"
