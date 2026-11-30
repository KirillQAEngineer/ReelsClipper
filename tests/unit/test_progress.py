"""Прогресс этапа и примерный остаток (research.md R4)."""

from __future__ import annotations

import json
from pathlib import Path

from reelsclipper.models import Stage
from reelsclipper.progress import eta_seconds, stage_progress, tail_events


def _log(job_dir: Path, *events: dict[str, object], junk: bool = False) -> None:
    job_dir.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e) for e in events]
    if junk:
        lines.insert(1, "{битая строка")
    (job_dir / "job.log").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_last_progress_of_current_stage(tmp_path: Path) -> None:
    _log(
        tmp_path,
        {"event": "render.start"},
        {"event": "render.progress", "done": 1, "total": 5},
        {"event": "render.progress", "done": 3, "total": 5},
        junk=True,
    )
    p = stage_progress(tmp_path, Stage.RENDER)
    assert p is not None
    assert p.fraction == 0.6


def test_progress_resets_on_stage_restart(tmp_path: Path) -> None:
    _log(
        tmp_path,
        {"event": "render.progress", "done": 4, "total": 5},
        {"event": "render.start"},
    )
    assert stage_progress(tmp_path, Stage.RENDER) is None
    assert stage_progress(tmp_path, None) is None


def test_tail_reads_only_end_of_big_log(tmp_path: Path) -> None:
    line = json.dumps({"event": "x", "pad": "a" * 200})
    big = "\n".join([line] * 2000) + "\n" + json.dumps({"event": "last"}) + "\n"
    (tmp_path / "job.log").write_text(big, encoding="utf-8")
    events = tail_events(tmp_path / "job.log", limit_bytes=4096)
    assert events[-1]["event"] == "last"
    assert len(events) < 30


def test_eta_counts_rest_of_stage_and_following_stages() -> None:
    first = eta_seconds(Stage.DOWNLOAD, None, 1800.0)
    later = eta_seconds(Stage.RENDER, None, 1800.0)
    assert first is not None and later is not None
    assert first > later > 0
    assert eta_seconds(Stage.RENDER, None, None) is None
