"""Брак метаданных: клип с тегом исходника не попадает в clips/ (FR-019, конституция IV)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import JobStatus, Stage, StageStatus
from reelsclipper.pipeline import PipelineError
from tests.conftest import SOURCE_TAGS, SyntheticVideo
from tests.harness import harness, make_adapters


class LeakyFFmpeg(FFmpeg):
    """Перепаковка, которая «забыла» убрать название исходника."""

    def remux_clean(self, src: Path, dest: Path, *, creation_time: str, uid: str) -> Path:
        subprocess.run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(src),
                "-c",
                "copy",
                "-metadata",
                f"title={SOURCE_TAGS['title']}",
                "-metadata",
                f"creation_time={creation_time}",
                "-metadata",
                f"comment={uid}",
                str(dest),
            ],
            check=True,
        )
        return dest


def test_leaked_clip_rejected(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    with harness(settings, make_adapters(video, ffmpeg=LeakyFFmpeg())) as h:
        job = h.new_job()
        with pytest.raises(PipelineError, match="исходные метаданные"):
            h.pipeline().run(job)
        job = h.store.get_job(job.id)
        assert job.status == JobStatus.FAILED
        assert job.current_stage == Stage.METADATA
        assert job.error and "work/rejected" in job.error
        assert h.store.get_stage(job.id, Stage.METADATA).status == StageStatus.FAILED
        assert h.store.get_stage(job.id, Stage.REPORT).status == StageStatus.PENDING
        assert not list((job.job_dir / "clips").glob("*.mp4"))
        rejected = list((job.job_dir / "work" / "rejected").glob("clip_*.mp4"))
        assert len(rejected) == 5
        assert not (job.job_dir / "report.json").exists()
        assert h.notes.sent and h.notes.sent[-1].startswith("Ошибка:")
