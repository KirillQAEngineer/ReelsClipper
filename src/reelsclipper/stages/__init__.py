"""Общие помощники этапов конвейера.

Каждый этап реализует протокол ``run(job, ctx) -> list[Path]``: читает входы из папки
задачи, пишет выходы атомарно (``*.tmp`` → rename) и возвращает список записанных файлов.
Наличие файла означает, что он записан полностью (contracts/job-folder.md).
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.models import Job, Stage
from reelsclipper.spintax import SpinStore

# Обязательные выходы этапов (contracts/job-folder.md, «Выходы этапов»). Для render и
# metadata набор файлов зависит от выбранных кандидатов, здесь только папки; конкретные
# файлы этап возвращает сам, и они сохраняются в StageRun.outputs.
STAGE_OUTPUTS: dict[Stage, tuple[str, ...]] = {
    Stage.DOWNLOAD: ("source/video.mp4", "source/info.json", "source/source.json"),
    Stage.ANALYZE: ("analysis/transcript.json", "analysis/signals.json"),
    Stage.SELECT: ("candidates.json",),
    Stage.RENDER: ("work/render",),
    Stage.METADATA: ("clips",),
    Stage.PREPARE: ("publish/captions.json", "publish"),
    Stage.REPORT: ("report.json", "report.md"),
}


class StageFailed(RuntimeError):
    """Ошибка этапа с одной понятной фразой для владельца (SC-007)."""


class AwaitingSelection(Exception):
    """Режим pick: кандидаты записаны, нужен выбор владельца (FR-012)."""


@dataclass
class Adapters:
    """Внешние инструменты; в тестах подменяются фейками из ``tests/fakes.py``."""

    downloader: Any = None
    ffmpeg: Any = None
    transcriber: Any = None
    llm: Any = None
    faces: Any = None
    exiftool: Any = None


@dataclass
class StageContext:
    settings: Settings
    log: JobLog
    adapters: Adapters = field(default_factory=Adapters)
    notify: Callable[[str], None] | None = None
    # Фича 004: клипы, выложенные или выкладываемые сейчас; подготовка их не трогает.
    locked_clips: frozenset[int] = frozenset()
    # Спинтакс (#132): память выбранных вариантов; без неё выбор стабилен по задаче и клипу.
    spin_store: SpinStore | None = None


class StageFn(Protocol):
    def __call__(self, job: Job, ctx: StageContext) -> list[Path]: ...


def required_outputs(job: Job, stage: Stage) -> list[Path]:
    return [job.job_dir / rel for rel in STAGE_OUTPUTS[stage]]


def relative_outputs(job: Job, paths: list[Path]) -> list[str]:
    """Пути выходов относительно ``job_dir`` в POSIX-виде для ``StageRun.outputs``."""
    return [p.resolve().relative_to(job.job_dir.resolve()).as_posix() for p in paths]


def _tmp_path(path: Path) -> Path:
    return path.with_name(path.name + ".tmp")


def atomic_write_bytes(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(path)
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def atomic_write_text(path: Path, text: str) -> Path:
    return atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, data: BaseModel | dict[str, Any] | list[Any]) -> Path:
    if isinstance(data, BaseModel):
        payload: Any = data.model_dump(mode="json")
    else:
        payload = data
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return atomic_write_text(path, text)


def atomic_move(src: Path, dest: Path) -> Path:
    """Переносит готовый файл на место: сначала копия во ``*.tmp``, затем rename."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(dest)
    shutil.move(src, tmp)
    os.replace(tmp, dest)
    return dest


def tmp_target(path: Path) -> Path:
    """Временное имя для внешнего инструмента (ffmpeg); после записи вызвать ``commit_tmp``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.tmp{path.suffix}")
    tmp.unlink(missing_ok=True)
    return tmp


def commit_tmp(tmp: Path, path: Path) -> Path:
    os.replace(tmp, path)
    return path


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
