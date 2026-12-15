"""Оркестратор: порядок этапов, статусы, возобновление, лог, уведомления (FR-021…FR-024)."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from reelsclipper import owner_notify
from reelsclipper.config import Settings
from reelsclipper.core.selection import SelectionError, apply_selection
from reelsclipper.errors import SourceRejected, disk_full_message
from reelsclipper.joblog import JobLog
from reelsclipper.locks import job_lock
from reelsclipper.models import (
    STAGES,
    CandidateList,
    Job,
    JobKind,
    JobStatus,
    Stage,
    StageStatus,
    TextSource,
    job_settings,
    utcnow,
)
from reelsclipper.notify import notify
from reelsclipper.stages import (
    Adapters,
    AwaitingSelection,
    StageContext,
    StageFailed,
    StageFn,
    analyze,
    atomic_write_json,
    download,
    metadata,
    prepare,
    read_json,
    relative_outputs,
    render,
    report,
    select,
)
from reelsclipper.store import Store

STAGE_FUNCS: dict[Stage, StageFn] = {
    Stage.DOWNLOAD: download.run,
    Stage.ANALYZE: analyze.run,
    Stage.SELECT: select.run,
    Stage.RENDER: render.run,
    Stage.METADATA: metadata.run,
    Stage.PREPARE: prepare.run,
    Stage.REPORT: report.run,
}
LABELS = {
    Stage.DOWNLOAD: "Загрузка",
    Stage.ANALYZE: "Анализ",
    Stage.SELECT: "Выбор моментов",
    Stage.RENDER: "Нарезка",
    Stage.METADATA: "Метаданные",
    Stage.PREPARE: "Подготовка",
    Stage.REPORT: "Отчёт",
}
INTERRUPTED = "Прервано"

Progress = Callable[[str], None]


class PipelineError(Exception):
    """Задача упала; ``str(exc)`` это одна фраза для владельца, ``exit_code`` код CLI."""

    def __init__(self, message: str, exit_code: int = 1, stage: Stage | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.stage = stage


def progress_line(stage: Stage, summary: str | None) -> str:
    label = LABELS[stage]
    dots = "." * max(2, 16 - len(label))
    tail = f" ({summary})" if summary else ""
    return f"[{stage.order + 1}/{len(STAGES)}] {label} {dots} готово{tail}"


def fmt_elapsed(seconds: float) -> str:
    if seconds < 60:
        return f"{round(seconds)} с"
    if seconds < 3600:
        return f"{round(seconds / 60)} мин"
    h, rest = divmod(round(seconds / 60), 60)
    return f"{h} ч {rest} мин"


def summarize(job: Job, stage: Stage) -> str | None:
    """Краткий итог этапа для строки прогресса (contracts/cli.md)."""
    d = job.job_dir
    try:
        if stage == Stage.DOWNLOAD:
            return f"{(d / 'source/video.mp4').stat().st_size / 1e6:.0f} МБ"
        if stage == Stage.ANALYZE:
            lang = read_json(d / "source/source.json").get("language") or "не определён"
            ratio = read_json(d / "analysis/signals.json")["speech_ratio"]
            return f"язык: {lang}, речь {round(ratio * 100)}%"
        if stage == Stage.SELECT:
            cands = read_json(d / "candidates.json")["candidates"]
            n = sum(1 for c in cands if c["selected"])
            return f"{n} из {len(cands)} кандидатов"
        if stage == Stage.RENDER:
            return f"{len(list((d / 'work/render').glob('clip_*.mp4')))} клипов"
        if stage == Stage.METADATA:
            return "проверка: 0 исходных полей"
        if stage == Stage.PREPARE:
            assets = prepare.load_assets(job)
            by_source = {src: sum(1 for a in assets if a.text_source == src) for src in TextSource}
            parts = [
                f"{n} {label}"
                for src, label in (
                    (TextSource.LLM, "LLM"),
                    (TextSource.TEMPLATE, "шаблон"),
                    (TextSource.OWNER, "твои"),
                )
                if (n := by_source[src])
            ]
            return f"{len(assets)} Reels, описания: {', '.join(parts) or 'нет'}"
    except (OSError, KeyError, ValueError):
        return None
    return None


@dataclass
class Pipeline:
    store: Store
    settings: Settings
    adapters: Adapters
    progress: Progress | None = None
    notifier: Callable[[str, str], None] | None = None
    _log: JobLog | None = field(default=None, init=False)

    def _emit(self, line: str) -> None:
        if self.progress is not None:
            self.progress(line)

    def _notify(self, message: str, log: JobLog, event: str | None = None) -> None:
        notify(message, enabled=self.settings.notify, log=log, sender=self.notifier)
        if event is not None:
            owner_notify.dispatch(self.store, self.settings, event, message, log=log)

    def run(self, job: Job, *, until: Stage | None = None, only: Stage | None = None) -> Job:
        """Проходит этапы с первого незавершённого (или один этап ``only``)."""
        job = self.store.get_job(job.id)
        if (
            job.status == JobStatus.DONE
            and only is None
            and self.store.first_unfinished_stage(job) is None
        ):
            return job
        if job.status == JobStatus.WAITING_SELECTION and only is None:
            raise AwaitingSelection(str(job.job_dir / "candidates.json"))
        log = JobLog(job.job_dir)
        # Свой ролик (US5): лимиты Reels и один клип вместо 5–10 нарезок по 30–60 с.
        ctx = StageContext(
            settings=job_settings(self.settings, job),
            log=log,
            adapters=self.adapters,
            spin_store=self.store,
        )
        started = time.monotonic()
        # Пока задача идёт, её блокировку держит этот процесс: окно и другие команды
        # видят, что задача жива, и не считают её прерванной (фича 003, R3).
        held = job_lock(job.job_dir)
        held.__enter__()
        try:
            job = self.store.update_job(
                job.id,
                status=JobStatus.RUNNING,
                error=None,
                started_at=job.started_at or utcnow(),
                finished_at=None,
            )
            stages = [only] if only else self._pending(job, until)
            if only == Stage.PREPARE:
                # Отчёт показывает хуки и описания: после подготовки он пересобирается.
                stages.append(Stage.REPORT)
            for stage in stages:
                job = self._run_stage(job, stage, ctx)
            if only is None and self.store.first_unfinished_stage(job) is None:
                job = self.store.update_job(
                    job.id, status=JobStatus.DONE, current_stage=None, finished_at=utcnow()
                )
                n = len(list((job.job_dir / "clips").glob("clip_*.mp4")))
                log.info("job.done", clips=n, elapsed_s=round(time.monotonic() - started, 1))
                if job.kind == JobKind.UPLOAD:
                    self._notify(f"Готово: свой ролик. Папка: {job.job_dir / 'clips'}", log, "job")
                else:
                    self._notify(f"Готово: {n} клипов. Папка: {job.job_dir / 'clips'}", log, "job")
                # Свой ролик ставится в план по выбору при загрузке (services.publish_upload).
                if self.settings.auto_queue and job.kind != JobKind.UPLOAD:
                    self._auto_queue(job, log)
            elif only is not None:
                done = self.store.first_unfinished_stage(job) is None
                job = self.store.update_job(
                    job.id,
                    status=JobStatus.DONE if done else JobStatus.FAILED,
                    error=None if done else f"Готов этап {only.value}, продолжи командой run",
                    finished_at=utcnow() if done else None,
                )
            return job
        finally:
            held.__exit__(None, None, None)
            log.close()

    def _auto_queue(self, job: Job, log: JobLog) -> None:
        """``REELSCLIPPER_AUTO_QUEUE``: задача сразу встаёт в очередь (FR-015)."""
        from reelsclipper.publisher import QueueError, queue_job

        try:
            added = queue_job(self.store, self.settings, job, utcnow())
        except QueueError as exc:
            log.warning("queue.skipped", message=str(exc))
            return
        tz = self.settings.tz
        for p in added:
            self._emit(f"В очереди: клип {p.clip_index} → {p.slot_at.astimezone(tz):%d.%m %H:%M}")
        log.info("queue.added", count=len(added))

    def _pending(self, job: Job, until: Stage | None) -> list[Stage]:
        first = self.store.first_unfinished_stage(job)
        if first is None:
            return []
        last = until.order if until else len(STAGES) - 1
        # Всё после первого незавершённого этапа пересчитывается заново.
        return list(STAGES[first.order : last + 1])

    def _run_stage(self, job: Job, stage: Stage, ctx: StageContext) -> Job:
        log = ctx.log
        if stage == Stage.PREPARE:
            # Фича 004: снимок шаблона задачи и защита выложенных клипов (R4, FR-019).
            from reelsclipper import templates

            job = templates.rebind_orphan(self.store, job)
            templates.ensure_snapshot(self.store, self.settings, job)
            ctx.locked_clips = templates.locked_clips(self.store, job)
        job = self.store.update_job(job.id, current_stage=stage)
        self.store.set_stage(job.id, stage, StageStatus.RUNNING)
        log.info(f"{stage.value}.start", stage.value)
        t0 = time.monotonic()
        try:
            outputs = STAGE_FUNCS[stage](job, ctx)
        except AwaitingSelection:
            self.store.set_stage(job.id, stage, StageStatus.PENDING)
            self.store.update_job(job.id, status=JobStatus.WAITING_SELECTION, current_stage=stage)
            log.info("job.waiting_selection", stage.value)
            self._notify("Кандидаты готовы, задача ждёт выбора моментов", log)
            raise
        except SourceRejected as exc:
            self._fail(job, stage, str(exc), log)
            raise PipelineError(str(exc), exit_code=4, stage=stage) from exc
        except KeyboardInterrupt:
            self._fail(job, stage, INTERRUPTED, log, notify_owner=False)
            raise
        except StageFailed as exc:
            self._fail(job, stage, str(exc), log, exc=True)
            raise PipelineError(str(exc), stage=stage) from exc
        except OSError as exc:
            if exc.errno == 28:  # ENOSPC
                msg = disk_full_message(job.job_dir.parent)
            else:
                msg = f"Ошибка этапа {LABELS[stage].lower()}: {exc.strerror or exc}"
            self._fail(job, stage, msg, log, exc=True)
            raise PipelineError(msg, stage=stage) from exc
        except Exception as exc:
            first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            msg = f"Ошибка этапа {LABELS[stage].lower()}: {first}"[:300]
            self._fail(job, stage, msg, log, exc=True)
            raise PipelineError(msg, stage=stage) from exc
        rel = relative_outputs(job, outputs)
        self.store.set_stage(job.id, stage, StageStatus.DONE, outputs=rel)
        if stage == Stage.DOWNLOAD:
            key = read_json(job.job_dir / "source" / "source.json")["source_key"]
            job = self.store.update_job(job.id, source_key=key)
        log.info(f"{stage.value}.done", stage.value, elapsed_s=round(time.monotonic() - t0, 2))
        self._emit(progress_line(stage, summarize(job, stage)))
        return self.store.get_job(job.id)

    def _fail(
        self,
        job: Job,
        stage: Stage,
        message: str,
        log: JobLog,
        *,
        exc: bool = False,
        notify_owner: bool = True,
    ) -> None:
        one_line = " ".join(message.split())
        self.store.set_stage(job.id, stage, StageStatus.FAILED, error=one_line)
        self.store.update_job(job.id, status=JobStatus.FAILED, current_stage=stage, error=one_line)
        log.error(f"{stage.value}.error", stage.value, exc_info=exc, error=one_line)
        if notify_owner:
            self._notify(f"Ошибка: {one_line}", log, "job")


def accept_selection(
    store: Store,
    settings: Settings,
    job: Job,
    ranks: list[int] | None,
    *,
    from_file: bool = False,
) -> Job:
    """Принимает выбор владельца: запись в candidates.json, select = done, сброс последующих.

    Перевыбор в готовой задаче сбрасывает render, metadata, report в pending (US2-2).
    """
    path = job.job_dir / "candidates.json"
    if not path.exists():
        raise PipelineError("Кандидатов ещё нет: дождись этапа выбора моментов", exit_code=2)
    if job.kind == JobKind.UPLOAD:
        raise PipelineError("У своего ролика один Reel: выбирать моменты не нужно", exit_code=2)
    current = CandidateList.model_validate(read_json(path), context={"settings": settings})
    if from_file:
        ranks = [c.rank for c in current.candidates if c.selected]
        if not ranks:
            raise PipelineError(
                "В candidates.json не отмечено ни одного клипа (selected: true)", exit_code=2
            )
    try:
        chosen = apply_selection(current.candidates, ranks, current.n_clips)
    except SelectionError as exc:
        raise PipelineError(str(exc), exit_code=2) from exc
    updated = current.model_copy(update={"candidates": chosen})
    atomic_write_json(
        path, CandidateList.model_validate(updated.model_dump(), context={"settings": settings})
    )
    store.set_stage(job.id, Stage.SELECT, StageStatus.DONE, outputs=["candidates.json"])
    store.reset_stages_from(job.id, Stage.RENDER)
    # Номера клипов теперь про другие моменты: обрезка владельцем к ним не относится (US2).
    shutil.rmtree(job.job_dir / "publish" / "edits", ignore_errors=True)
    with JobLog(job.job_dir) as log:
        log.info(
            "select.accepted",
            Stage.SELECT.value,
            selected=[c.id for c in chosen if c.selected],
        )
    if job.status != JobStatus.RUNNING:
        job = store.update_job(
            job.id, status=JobStatus.RUNNING, error=None, current_stage=Stage.RENDER
        )
    return job


def clips_dir(job: Job) -> Path:
    return job.job_dir / "clips"
