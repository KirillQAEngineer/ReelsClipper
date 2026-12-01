"""Скачивание готового Reel или сырого клипа в «Загрузки» (фича 005, US1, research.md R11).

«Готовый» это копия файла публикации байт в байт (FR-002), «сырой» это клип 9:16 этапа
``metadata`` без субтитров, заголовка, баннеров и стоп-кадра обложки. Оба уже прошли
замену метаданных; если проверка метаданных у файла не пройдена, файл не отдаётся.
Существующие файлы не перезаписываются, буфер обмена не трогается (FR-003, FR-004).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from reelsclipper.joblog import JobLog
from reelsclipper.models import Job

Variant = Literal["reel", "raw"]
VARIANTS: tuple[Variant, ...] = ("reel", "raw")


class ExportError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Exported:
    path: Path
    variant: Variant
    size_bytes: int

    @property
    def name(self) -> str:
        return self.path.name


def downloads_dir() -> Path:
    from platformdirs import user_downloads_dir

    return Path(user_downloads_dir())


def free_name(folder: Path, name: str) -> Path:
    """``name`` или ``stem (2).mp4``, ``stem (3).mp4``…: существующее не перезаписывается."""
    target = folder / name
    stem, suffix = target.stem, target.suffix
    n = 2
    while target.exists():
        target = folder / f"{stem} ({n}){suffix}"
        n += 1
    return target


def _source(job: Job, index: int, variant: Variant) -> Path:
    from reelsclipper.stages.prepare import load_asset

    asset = load_asset(job, index)
    if asset is None:
        raise ExportError(f"Reel {index} ещё не подготовлен", 409)
    if not asset.metadata_check.passed:
        raise ExportError(f"У Reel {index} не прошла проверка метаданных", 409)
    rel = asset.file if variant == "reel" else asset.clip_file
    path = job.job_dir / rel
    if not path.is_file():
        raise ExportError(f"Файла Reel {index} нет на диске", 409)
    return path


def export(job: Job, index: int, variant: Variant = "reel", dest: Path | None = None) -> Exported:
    """Копирует Reel ``index`` задачи в ``dest`` (по умолчанию «Загрузки»)."""
    if variant not in VARIANTS:
        raise ExportError("Вариант: reel или raw", 400)
    src = _source(job, index, variant)
    folder = dest or downloads_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = free_name(folder, f"{job.id}_{index:02d}_{variant}.mp4")
        tmp = target.with_name(target.name + ".part")
        shutil.copyfile(src, tmp)
        tmp.replace(target)
    except OSError as exc:
        raise ExportError(f"Не удалось сохранить файл: {exc.strerror or exc}", 422) from None
    size = target.stat().st_size
    with JobLog(job.job_dir) as log:
        log.info("export.done", clip=index, variant=variant, file=target.name, size=size)
    return Exported(target, variant, size)


__all__ = ["VARIANTS", "ExportError", "Exported", "downloads_dir", "export", "free_name"]
