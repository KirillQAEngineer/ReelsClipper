"""Состояние для возобновления (data-model.md › Job, переходы статуса; T057)."""

from __future__ import annotations

from pathlib import Path

from reelsclipper.models import STAGES, JobStatus, Stage, StageStatus
from reelsclipper.store import Store


def _done(store: Store, job_id: str, job_dir: Path, *stages: Stage) -> None:
    job_dir.mkdir(parents=True, exist_ok=True)
    for s in stages:
        (job_dir / f"{s.value}.out").write_text("ok")
        store.set_stage(job_id, s, StageStatus.DONE, outputs=[f"{s.value}.out"])


def test_first_not_done_stage(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    assert store.first_unfinished_stage(job) == Stage.DOWNLOAD
    _done(store, job.id, job.job_dir, Stage.DOWNLOAD, Stage.ANALYZE)
    assert store.first_unfinished_stage(job) == Stage.SELECT
    _done(store, job.id, job.job_dir, *STAGES)
    assert store.first_unfinished_stage(job) is None


def test_done_stage_without_files_is_unfinished(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    _done(store, job.id, job.job_dir, Stage.DOWNLOAD, Stage.ANALYZE)
    (job.job_dir / "download.out").unlink()
    assert store.first_unfinished_stage(job) == Stage.DOWNLOAD


def test_running_without_process_becomes_failed(store: Store, jobs_dir: Path) -> None:
    job = store.create_job("u", jobs_dir)
    other = store.create_job("v", jobs_dir)
    store.update_job(job.id, status=JobStatus.RUNNING, current_stage=Stage.RENDER)
    store.set_stage(job.id, Stage.RENDER, StageStatus.RUNNING)
    assert store.fail_stale_running("Прервано") == [job.id]
    job = store.get_job(job.id)
    assert job.status == JobStatus.FAILED and job.error == "Прервано"
    assert store.get_stage(job.id, Stage.RENDER).status == StageStatus.FAILED
    assert store.get_job(other.id).status == JobStatus.CREATED
    assert store.fail_stale_running("Прервано") == []
