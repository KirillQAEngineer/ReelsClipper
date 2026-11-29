"""Вертикальный ролик и ролик без речи (Edge Cases spec.md, T027)."""

from __future__ import annotations

import json
from collections.abc import Callable

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import JobStatus
from tests.conftest import SyntheticVideo
from tests.fakes import FakeLLM
from tests.harness import harness, make_adapters


def test_portrait_source_letterboxed(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24, width=180, height=320)
    with harness(settings, make_adapters(video)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        report = json.loads((job.job_dir / "report.json").read_text(encoding="utf-8"))
        assert {c["reframe"] for c in report["clips"]} == {"letterbox"}
        info = FFmpeg().stream_info(next((job.job_dir / "clips").glob("*.mp4")))
        assert (info.width, info.height) == (1080, 1920)


def test_silent_source_low_confidence(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24, silent=True)
    with harness(settings, make_adapters(video, phrases=[], llm=FakeLLM(is_available=False))) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        report = json.loads((job.job_dir / "report.json").read_text(encoding="utf-8"))
        assert report["n_clips"] == 5
        assert report["llm_model"] is None
        assert any("LLM недоступна" in w for w in report["warnings"])
        assert {c["confidence"] for c in report["clips"]} == {"low"}
        assert report["source"]["language"] in ("ru", None)
