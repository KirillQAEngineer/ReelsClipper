"""Какие метаданные сменились в клипе по сравнению с исходником (доработки фичи 004).

Сравниваются теги файла (ffprobe) исходного ролика и готового клипа, плюс данные
ролика с площадки (``info.json``): их не должно быть ни в тегах, ни в байтах клипа.
Общая логика окна и CLI.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from reelsclipper.core.metadata_check import INFO_FIELDS, ProbeTags
from reelsclipper.models import Job
from reelsclipper.stages import read_json

Probe = Callable[[Path], dict[str, Any]]

FIELD_LABELS = {
    "title": "Название",
    "artist": "Автор",
    "author": "Автор",
    "album_artist": "Автор альбома",
    "comment": "Комментарий",
    "description": "Описание",
    "synopsis": "Описание",
    "date": "Дата",
    "creation_time": "Дата создания",
    "encoder": "Кодировщик",
    "handler_name": "Обработчик дорожки",
    "language": "Язык",
    "major_brand": "Формат",
    "minor_version": "Версия формата",
    "compatible_brands": "Совместимые форматы",
    "purl": "Ссылка",
    "uid": "Уникальный id файла",
    "vendor_id": "Производитель",
    "com.apple.quicktime.title": "Название (Apple)",
}
INFO_LABELS = {
    "title": "Название ролика",
    "id": "id ролика",
    "uploader": "Автор канала",
    "channel": "Канал",
    "webpage_url": "Ссылка на ролик",
    "uploader_id": "id автора",
    "channel_id": "id канала",
}
STATE_LABELS = {
    "removed": "убрано",
    "replaced": "заменено",
    "same": "без изменений",
    "added": "новое",
}


class MetadataViewError(Exception):
    def __init__(self, message: str, status: int = 404) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _label(key: str) -> str:
    scope, _, name = key.partition(":")
    base = FIELD_LABELS.get(name.lower(), name)
    if scope.startswith("stream"):
        kind = "видео" if scope == "stream0" else "звук" if scope == "stream1" else scope
        return f"{base} ({kind})"
    if scope.startswith("chapter"):
        return f"{base} (глава)"
    return base


def _state(before: str | None, after: str | None) -> str:
    if before is not None and after is None:
        return "removed"
    if before is None:
        return "added"
    return "same" if before == after else "replaced"


def _clip_record(job: Job, index: int) -> dict[str, Any]:
    path = job.job_dir / "work" / "metadata" / f"clip_{index:02d}.json"
    try:
        data = read_json(path)
    except (OSError, ValueError):
        raise MetadataViewError(f"Для клипа {index} нет данных о метаданных") from None
    if not isinstance(data, dict):
        raise MetadataViewError(f"Для клипа {index} нет данных о метаданных")
    return data


def changes(job: Job, index: int, probe: Probe) -> dict[str, Any]:
    """Таблица «было → стало» для клипа ``index`` задачи."""
    record = _clip_record(job, index)
    clip = job.job_dir / str(record.get("file") or "")
    source = job.job_dir / "source" / "video.mp4"
    if not clip.is_file():
        raise MetadataViewError(f"Файла клипа {index} нет")
    after = ProbeTags.from_ffprobe(probe(clip))
    before = ProbeTags.from_ffprobe(probe(source)) if source.is_file() else None
    before_tags = before.tags if before else {}

    new_meta = record.get("new_metadata") or {}
    uid = str(new_meta.get("uid") or "")
    rows: list[dict[str, str]] = []
    for key in sorted(set(before_tags) | set(after.tags)):
        old, new = before_tags.get(key), after.tags.get(key)
        state = _state(old, new)
        rows.append(
            {
                "key": key,
                "label": "Уникальный id клипа" if uid and new == uid else _label(key),
                "before": old or "",
                "after": new or "",
                "state": state,
                "state_label": STATE_LABELS[state],
            }
        )
    order = {"removed": 0, "replaced": 1, "added": 2, "same": 3}
    rows.sort(key=lambda r: (order[r["state"]], r["label"]))

    try:
        info = read_json(job.job_dir / "source" / "info.json")
    except (OSError, ValueError):
        info = {}
    check = record.get("metadata_check") or {}
    leaked = set(check.get("leaked_fields") or [])
    source_rows = [
        {
            "field": f,
            "label": INFO_LABELS.get(f, f),
            "value": str(info[f]),
            "in_clip": f in leaked,
        }
        for f in INFO_FIELDS
        if isinstance(info, dict) and info.get(f)
    ]
    return {
        "clip": index,
        "file": record.get("file"),
        "source_checked": before is not None,
        "passed": bool(check.get("passed")),
        "tools": list(check.get("tools") or []),
        "leaked": sorted(leaked),
        "new": {"creation_time": new_meta.get("creation_time"), "uid": new_meta.get("uid")},
        "chapters": {"before": before.chapters if before else None, "after": after.chapters},
        "cover_art": {
            "before": before.attached_pic if before else None,
            "after": after.attached_pic,
        },
        "rows": rows,
        "source": source_rows,
        "counts": {
            s: sum(1 for r in rows if r["state"] == s) for s in ("removed", "replaced", "added")
        },
    }
