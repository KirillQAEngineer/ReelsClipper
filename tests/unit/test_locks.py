"""Блокировки между процессами и признак живой задачи (research.md R3)."""

from __future__ import annotations

import multiprocessing
from pathlib import Path

from reelsclipper.locks import is_locked, job_lock, job_lock_path, try_lock
from reelsclipper.models import JobStatus
from reelsclipper.pipeline import INTERRUPTED
from reelsclipper.store import Store


def _hold(path: str, ready: object, release: object) -> None:
    with try_lock(Path(path)):
        ready.set()  # type: ignore[attr-defined]
        release.wait(10)  # type: ignore[attr-defined]


def test_is_locked_sees_other_process(tmp_path: Path) -> None:
    path = tmp_path / "x.lock"
    assert not is_locked(path)
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    proc = ctx.Process(target=_hold, args=(str(path), ready, release))
    proc.start()
    try:
        assert ready.wait(20)
        assert is_locked(path)
        with try_lock(path) as got:
            assert not got
    finally:
        release.set()
        proc.join(20)
    assert not is_locked(path)


def test_fail_stale_running_keeps_jobs_with_live_owner(store: Store, tmp_path: Path) -> None:
    live = store.create_job("https://youtu.be/a", tmp_path / "jobs")
    dead = store.create_job("https://youtu.be/b", tmp_path / "jobs")
    for job in (live, dead):
        store.update_job(job.id, status=JobStatus.RUNNING)
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    proc = ctx.Process(target=_hold, args=(str(job_lock_path(live.job_dir)), ready, release))
    proc.start()
    try:
        assert ready.wait(20)
        assert store.fail_stale_running(INTERRUPTED) == [dead.id]
        assert store.get_job(live.id).status == JobStatus.RUNNING
    finally:
        release.set()
        proc.join(20)


def test_job_lock_is_reentrant_free_after_exit(tmp_path: Path) -> None:
    with job_lock(tmp_path) as got:
        assert got
    assert not is_locked(job_lock_path(tmp_path))
