"""Один клип в несколько аккаунтов с разным оформлением (A5, #144, спека #140).

Вариация это копия задачи для другого аккаунта: общие исходник, анализ и готовые клипы
(жёсткие ссылки, без повторной нарезки), но свой шаблон аккаунта, своя сборка Reels и свои
публикации. Поэтому очередь, слоты, правки и замки работают без изменений: у каждой
публикации по-прежнему своя пара «задача + клип». Видео не искажается: меняется только
оформление, которое задаёт шаблон аккаунта.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from reelsclipper import templates
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, Job, JobStatus, Stage, StageStatus
from reelsclipper.stages import atomic_write_json, read_json
from reelsclipper.store import Store

# Что берётся из исходной задачи: всё нужное для сборки Reels и ничего из готовых Reels,
# отчёта, журнала и промежуточных файлов подготовки.
COPY_DIRS = (
    "source",
    "analysis",
    "clips",
    "work/render",
    "work/metadata",
    "publish/edits",
    "publish/posters",
)
COPY_FILES = ("candidates.json", "publish/film.json", "publish/captions.json")


class VariantError(ValueError):
    """Копию сделать нельзя; текст одной фразой для владельца."""


def _link(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:  # другая файловая система или нет прав на ссылки
        shutil.copy2(src, dst)


def _copy_tree(src: Path, dst: Path) -> None:
    for path in sorted(src.rglob("*")):
        if path.is_file():
            _link(path, dst / path.relative_to(src))


def copy_for_account(
    store: Store,
    settings: Settings,
    job: Job,
    account: IgAccount,
    clips: list[int] | None = None,
) -> Job:
    """Копия задачи для ``account``: этапы до метаданных готовы, подготовка ждёт.

    ``clips`` оставляет для публикации только эти Reels (остальные в копии не отмечены).
    Саму сборку Reels делает этап ``prepare`` (воркер или ``Pipeline.run(only=PREPARE)``).
    """
    if account.id is None:
        raise VariantError("Аккаунт не сохранён")
    if not store.stage_is_done(job, Stage.METADATA):
        raise VariantError("Сначала дождись готовых клипов задачи")
    if account.account_key == job.account_key:
        raise VariantError(f"Задача уже оформлена под @{account.username}")
    new = store.create_job(
        job.url,
        settings.jobs_dir,
        mode=job.mode,
        content_type=job.content_type.value,
        kind=job.kind,
        account_key=account.account_key,
    )
    try:
        for rel in COPY_DIRS:
            if (job.job_dir / rel).is_dir():
                _copy_tree(job.job_dir / rel, new.job_dir / rel)
        for rel in COPY_FILES:
            if (job.job_dir / rel).is_file():
                _copy_file(job.job_dir / rel, new.job_dir / rel)
        _retarget_captions(new, account, clips)
        for stage in Stage:
            if stage.order >= Stage.PREPARE.order:
                break
            run = store.get_stage(job.id, stage)
            store.set_stage(new.id, stage, StageStatus.DONE, outputs=list(run.outputs))
        new = store.update_job(new.id, status=JobStatus.RUNNING)
        new = store.update_job(new.id, status=JobStatus.DONE)
        templates.ensure_templates(store, settings, account.account_key)
        new = templates.apply_to_job(store, settings, new)
    except Exception:
        shutil.rmtree(new.job_dir, ignore_errors=True)
        store.delete_job(new.id)
        raise
    return new


def _copy_file(src: Path, dst: Path) -> None:
    """Файлы, которые копия потом правит (captions.json), копируются, а не линкуются."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _retarget_captions(job: Job, account: IgAccount, clips: list[int] | None) -> None:
    path = job.job_dir / "publish" / "captions.json"
    if not path.exists():
        return
    data = read_json(path)
    for entry in data.get("clips", []):
        entry["account_id"] = account.id
        if clips is not None:
            entry["publish"] = entry["index"] in clips
    atomic_write_json(path, data)
