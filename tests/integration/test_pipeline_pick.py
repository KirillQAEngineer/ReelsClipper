"""Режим выбора на конвейере (US2-1, US2-2, T051)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from reelsclipper.config import Settings
from reelsclipper.models import JobMode, JobStatus, Stage, StageStatus
from reelsclipper.pipeline import PipelineError, accept_selection
from reelsclipper.stages import AwaitingSelection
from tests.conftest import SyntheticVideo
from tests.harness import harness, make_adapters


def _report_ids(job_dir) -> list[str]:  # type: ignore[no-untyped-def]
    report = json.loads((job_dir / "report.json").read_text(encoding="utf-8"))
    return sorted(c["candidate_id"] for c in report["clips"])


def test_pick_flow_and_reselect(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    with harness(settings, make_adapters(video)) as h:
        job = h.new_job(mode=JobMode.PICK)
        with pytest.raises(AwaitingSelection):
            h.pipeline().run(job)
        job = h.store.get_job(job.id)
        assert job.status == JobStatus.WAITING_SELECTION
        assert h.store.get_stage(job.id, Stage.SELECT).status == StageStatus.PENDING
        assert (job.job_dir / "candidates.json").exists()
        assert h.notes.sent[-1].startswith("Кандидаты готовы")
        # Повторный запуск не пересчитывает кандидатов и снова ждёт.
        llm_calls = h.adapters.llm.calls
        with pytest.raises(AwaitingSelection):
            h.pipeline().run(job)
        assert h.adapters.llm.calls == llm_calls

        with pytest.raises(PipelineError, match="выбрано: 3"):
            accept_selection(h.store, h.settings, job, [1, 2, 3])

        job = accept_selection(h.store, h.settings, job, [1, 2, 4, 6, 7, 8])
        job = h.pipeline().run(job)
        assert job.status == JobStatus.DONE
        assert _report_ids(job.job_dir) == sorted(f"c{i}" for i in (1, 2, 4, 6, 7, 8))
        assert len(list((job.job_dir / "clips").glob("*.mp4"))) == 6

        # Перевыбор после готовой задачи пересобирает клипы.
        job = accept_selection(h.store, h.settings, job, [3, 4, 5, 6, 7])
        stages = {r.stage: r.status for r in h.store.get_stages(job.id)}
        assert stages[Stage.SELECT] == StageStatus.DONE
        assert all(
            stages[s] == StageStatus.PENDING for s in (Stage.RENDER, Stage.METADATA, Stage.REPORT)
        )
        job = h.pipeline().run(job)
        assert job.status == JobStatus.DONE
        assert _report_ids(job.job_dir) == sorted(f"c{i}" for i in (3, 4, 5, 6, 7))
        assert len(list((job.job_dir / "clips").glob("*.mp4"))) == 5
        assert len(list((job.job_dir / "work" / "render").glob("clip_*.mp4"))) == 5
