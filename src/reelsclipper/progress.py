"""Прогресс задачи для окна: этап, доля этапа и примерный остаток (research.md R4)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reelsclipper.joblog import LOG_NAME
from reelsclipper.models import STAGES, Stage

TAIL_BYTES = 64 * 1024
# Грубые доли этапов в общем времени задачи, пока своей истории нет (MacBook Air, small).
DEFAULT_SHARE: dict[Stage, float] = {
    Stage.DOWNLOAD: 0.10,
    Stage.ANALYZE: 0.40,
    Stage.SELECT: 0.10,
    Stage.RENDER: 0.25,
    Stage.METADATA: 0.03,
    Stage.PREPARE: 0.11,
    Stage.REPORT: 0.01,
}
# Секунд работы на минуту исходника, пока своей истории нет.
DEFAULT_S_PER_SOURCE_MIN = 20.0


@dataclass
class StageProgress:
    stage: str
    done: float
    total: float

    @property
    def fraction(self) -> float:
        return max(0.0, min(1.0, self.done / self.total)) if self.total > 0 else 0.0


def tail_events(path: Path, limit_bytes: int = TAIL_BYTES) -> list[dict[str, Any]]:
    """Последние события ``job.log`` без чтения всего файла; битые строки пропускаются."""
    if not path.exists():
        return []
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > limit_bytes:
            f.seek(size - limit_bytes, os.SEEK_SET)
            f.readline()
        data = f.read().decode("utf-8", errors="replace")
    out = []
    for line in data.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def stage_progress(job_dir: Path, stage: Stage | None) -> StageProgress | None:
    """Последнее ``<stage>.progress`` текущего этапа после его старта."""
    if stage is None:
        return None
    found: StageProgress | None = None
    for ev in tail_events(job_dir / LOG_NAME):
        name = ev.get("event")
        if name == f"{stage.value}.start":
            found = None
        elif name == f"{stage.value}.progress":
            try:
                found = StageProgress(stage.value, float(ev["done"]), float(ev["total"]))
            except (KeyError, TypeError, ValueError):
                continue
    return found


def eta_seconds(
    stage: Stage | None,
    progress: StageProgress | None,
    source_duration_s: float | None,
    s_per_source_min: float | None = None,
) -> float | None:
    """Примерный остаток задачи: несделанная часть текущего этапа и все следующие."""
    if stage is None or not source_duration_s:
        return None
    total_s = (source_duration_s / 60.0) * (s_per_source_min or DEFAULT_S_PER_SOURCE_MIN)
    left = (1.0 - (progress.fraction if progress else 0.0)) * DEFAULT_SHARE.get(stage, 0.0)
    left += sum(DEFAULT_SHARE.get(s, 0.0) for s in STAGES[stage.order + 1 :])
    return round(total_s * left)
