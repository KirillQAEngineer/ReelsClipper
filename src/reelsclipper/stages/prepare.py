"""Этап ``prepare``: подготовка клипов к публикации (фича 002, US1).

Пока это каркас: пишет пустой ``publish/captions.json``, чтобы конвейер проходил все семь
этапов. Субтитры, хук, описание и Reels добавляются в US1 (tasks.md T018–T024).
"""

from __future__ import annotations

from pathlib import Path

from reelsclipper.models import Captions, Job
from reelsclipper.stages import StageContext, atomic_write_json


def run(job: Job, ctx: StageContext) -> list[Path]:
    publish = job.job_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    captions = publish / "captions.json"
    if not captions.exists():
        atomic_write_json(captions, Captions())
    return [captions, publish]
