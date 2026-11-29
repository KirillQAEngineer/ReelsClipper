"""Хранилище задач и статусов этапов: SQLite через stdlib ``sqlite3`` в режиме WAL.

Этап считается готовым, только если в БД он ``done`` и все его выходы существуют на диске
(research.md R9). Выходы хранятся относительно ``job_dir``.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from reelsclipper.models import (
    STAGES,
    Job,
    JobMode,
    JobStatus,
    Stage,
    StageRun,
    StageStatus,
    utcnow,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    source_key    TEXT,
    job_dir       TEXT NOT NULL,
    mode          TEXT NOT NULL,
    status        TEXT NOT NULL,
    current_stage TEXT,
    error         TEXT,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS jobs_source_key ON jobs(source_key);
CREATE TABLE IF NOT EXISTS stages (
    job_id      TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    outputs     TEXT NOT NULL DEFAULT '[]',
    error       TEXT,
    PRIMARY KEY (job_id, stage)
);
"""

# Разрешённые переходы статуса задачи (data-model.md › Job, «Переходы статуса»).
JOB_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.CREATED: frozenset({JobStatus.RUNNING, JobStatus.FAILED}),
    JobStatus.RUNNING: frozenset(
        {JobStatus.DONE, JobStatus.FAILED, JobStatus.WAITING_SELECTION, JobStatus.RUNNING}
    ),
    JobStatus.WAITING_SELECTION: frozenset({JobStatus.RUNNING, JobStatus.FAILED}),
    JobStatus.FAILED: frozenset({JobStatus.RUNNING}),
    # Перевыбор или перезапуск этапа с --force в готовой задаче.
    JobStatus.DONE: frozenset({JobStatus.RUNNING}),
}


class StoreError(RuntimeError):
    pass


class JobNotFound(StoreError):
    pass


class InvalidTransition(StoreError):
    pass


def new_job_id(now: datetime | None = None) -> str:
    """``YYYYMMDD-HHMMSS-<6 hex>``: без названия и ID ролика (FR-018)."""
    ts = (now or utcnow()).strftime("%Y%m%d-%H%M%S")
    return f"{ts}-{secrets.token_hex(3)}"


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class Store:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    # --- задачи ---------------------------------------------------------------------

    def create_job(
        self,
        url: str,
        jobs_dir: Path,
        mode: JobMode = JobMode.AUTO,
        source_key: str | None = None,
    ) -> Job:
        job_id = new_job_id()
        while self._row("SELECT 1 FROM jobs WHERE id = ?", job_id) is not None:
            job_id = new_job_id()
        job = Job(id=job_id, url=url, source_key=source_key, job_dir=jobs_dir / job_id, mode=mode)
        with self._tx() as c:
            c.execute(
                "INSERT INTO jobs (id, url, source_key, job_dir, mode, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    job.id,
                    job.url,
                    job.source_key,
                    str(job.job_dir),
                    job.mode.value,
                    job.status.value,
                    _dt(job.created_at),
                ),
            )
            c.executemany(
                "INSERT INTO stages (job_id, stage, status) VALUES (?, ?, ?)",
                [(job.id, s.value, StageStatus.PENDING.value) for s in STAGES],
            )
        return job

    def get_job(self, job_id: str) -> Job:
        row = self._row("SELECT * FROM jobs WHERE id = ?", job_id)
        if row is None:
            raise JobNotFound(f"Задача не найдена: {job_id}")
        return self._job(row)

    def find_by_source_key(self, source_key: str) -> Job | None:
        row = self._row(
            "SELECT * FROM jobs WHERE source_key = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            source_key,
        )
        return self._job(row) if row is not None else None

    def find_by_dir(self, job_dir: Path) -> Job | None:
        row = self._row("SELECT * FROM jobs WHERE job_dir = ?", str(job_dir))
        return self._job(row) if row is not None else None

    def last_job(self) -> Job | None:
        row = self._row("SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT 1")
        return self._job(row) if row is not None else None

    def list_jobs(self, limit: int = 20) -> list[Job]:
        rows = self._conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._job(r) for r in rows]

    def update_job(self, job_id: str, **fields: Any) -> Job:
        """Меняет поля задачи; смена ``status`` проверяется по таблице переходов."""
        job = self.get_job(job_id)
        new_status = fields.get("status")
        if new_status is not None:
            new_status = JobStatus(new_status)
            if new_status != job.status and new_status not in JOB_TRANSITIONS[job.status]:
                raise InvalidTransition(
                    f"Недопустимый переход задачи {job.status.value} → {new_status.value}"
                )
        updated = job.model_copy(update=fields)
        updated = Job.model_validate(updated.model_dump())
        with self._tx() as c:
            c.execute(
                "UPDATE jobs SET url=?, source_key=?, job_dir=?, mode=?, status=?,"
                " current_stage=?, error=?, started_at=?, finished_at=? WHERE id=?",
                (
                    updated.url,
                    updated.source_key,
                    str(updated.job_dir),
                    updated.mode.value,
                    updated.status.value,
                    updated.current_stage.value if updated.current_stage else None,
                    updated.error,
                    _dt(updated.started_at),
                    _dt(updated.finished_at),
                    job_id,
                ),
            )
        return updated

    def fail_stale_running(self, message: str) -> list[str]:
        """Задачи в ``running`` без живого процесса (одна задача за раз) → ``failed``.

        Вызывается при старте команды: процесс, который их вёл, уже завершился.
        """
        stale = [
            r["id"]
            for r in self._conn.execute(
                "SELECT id FROM jobs WHERE status = ?", (JobStatus.RUNNING.value,)
            ).fetchall()
        ]
        for job_id in stale:
            for run in self.get_stages(job_id):
                if run.status == StageStatus.RUNNING:
                    self.set_stage(job_id, run.stage, StageStatus.FAILED, error=message)
            self.update_job(job_id, status=JobStatus.FAILED, error=message)
        return stale

    # --- этапы ----------------------------------------------------------------------

    def get_stages(self, job_id: str) -> list[StageRun]:
        rows = self._conn.execute("SELECT * FROM stages WHERE job_id = ?", (job_id,)).fetchall()
        runs = [self._stage(r) for r in rows]
        return sorted(runs, key=lambda r: r.stage.order)

    def get_stage(self, job_id: str, stage: Stage) -> StageRun:
        row = self._row("SELECT * FROM stages WHERE job_id = ? AND stage = ?", job_id, stage.value)
        if row is None:
            raise JobNotFound(f"Задача не найдена: {job_id}")
        return self._stage(row)

    def set_stage(
        self,
        job_id: str,
        stage: Stage,
        status: StageStatus,
        outputs: list[str] | None = None,
        error: str | None = None,
    ) -> StageRun:
        current = self.get_stage(job_id, stage)
        now = utcnow()
        update: dict[str, Any] = {"status": status, "error": error}
        if status == StageStatus.RUNNING:
            update |= {"started_at": now, "finished_at": None, "outputs": []}
        elif status in (StageStatus.DONE, StageStatus.FAILED):
            update["finished_at"] = now
            if outputs is not None:
                update["outputs"] = outputs
        elif status == StageStatus.PENDING:
            update |= {"started_at": None, "finished_at": None, "outputs": []}
        run = StageRun.model_validate(current.model_copy(update=update).model_dump())
        with self._tx() as c:
            c.execute(
                "UPDATE stages SET status=?, started_at=?, finished_at=?, outputs=?, error=?"
                " WHERE job_id=? AND stage=?",
                (
                    run.status.value,
                    _dt(run.started_at),
                    _dt(run.finished_at),
                    json.dumps(run.outputs),
                    run.error,
                    job_id,
                    stage.value,
                ),
            )
        return run

    def reset_stages_from(self, job_id: str, stage: Stage) -> None:
        """Сбрасывает ``stage`` и все последующие этапы в ``pending``."""
        for s in STAGES[stage.order :]:
            self.set_stage(job_id, s, StageStatus.PENDING)

    def stage_is_done(self, job: Job, stage: Stage) -> bool:
        run = self.get_stage(job.id, stage)
        if run.status != StageStatus.DONE or not run.outputs:
            return False
        return all((job.job_dir / rel).exists() for rel in run.outputs)

    def first_unfinished_stage(self, job: Job) -> Stage | None:
        for stage in STAGES:
            if not self.stage_is_done(job, stage):
                return stage
        return None

    # --- служебное ------------------------------------------------------------------

    def _row(self, sql: str, *params: object) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
        return row

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        return Job.model_validate(
            {
                "id": row["id"],
                "url": row["url"],
                "source_key": row["source_key"],
                "job_dir": row["job_dir"],
                "mode": row["mode"],
                "status": row["status"],
                "current_stage": row["current_stage"],
                "error": row["error"],
                "created_at": row["created_at"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
            }
        )

    @staticmethod
    def _stage(row: sqlite3.Row) -> StageRun:
        return StageRun.model_validate(
            {
                "job_id": row["job_id"],
                "stage": row["stage"],
                "status": row["status"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "outputs": json.loads(row["outputs"]),
                "error": row["error"],
            }
        )
