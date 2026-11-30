"""Возобновление после сбоя (US3-1, US3-2, SC-006, T056, T061)."""

from __future__ import annotations

import errno
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.cli import app
from reelsclipper.config import Settings
from reelsclipper.joblog import read_events
from reelsclipper.models import JobStatus, Stage, StageStatus
from reelsclipper.pipeline import PipelineError
from reelsclipper.stages import Adapters
from tests.conftest import SyntheticVideo
from tests.harness import harness, make_adapters

URL = "https://youtu.be/fakeVideo42"


class CrashingFFmpeg(FFmpeg):
    """Падает на N-м запуске кодировщика, как прерывание во время нарезки."""

    def __init__(self, crash_on: int) -> None:
        super().__init__()
        self.crash_on = crash_on
        self.encodes = 0

    def start_encoder(self, dest: Path, **kw: Any) -> Any:
        self.encodes += 1
        if self.encodes == self.crash_on:
            raise RuntimeError("питание пропало")
        return super().start_encoder(dest, **kw)


def _ids(job_dir: Path) -> list[str]:
    data = json.loads((job_dir / "report.json").read_text(encoding="utf-8"))
    return [c["candidate_id"] for c in data["clips"]]


def test_resume_after_analyze_and_render_failures(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24)

    # Эталон: непрерванный запуск.
    with harness(settings, make_adapters(video)) as h:
        ref = h.pipeline().run(h.new_job())
        reference = _ids(ref.job_dir)

    settings2 = settings.model_copy(
        update={"jobs_dir": settings.jobs_dir / "b", "data_dir": settings.data_dir / "b"}
    )
    ff = CrashingFFmpeg(crash_on=3)
    adapters = make_adapters(video, ffmpeg=ff)
    real_transcribe = adapters.transcriber.transcribe
    calls = {"n": 0}

    def flaky(wav: Path, language: object = None) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("сбой Whisper")
        return real_transcribe(wav)

    adapters.transcriber.transcribe = flaky
    with harness(settings2, adapters) as h:
        job = h.new_job()
        with pytest.raises(PipelineError, match="анализ"):
            h.pipeline().run(job)
        assert h.store.get_job(job.id).current_stage == Stage.ANALYZE
        with pytest.raises(PipelineError, match="питание пропало"):
            h.pipeline().run(job)
        state = h.store.get_job(job.id)
        assert state.status == JobStatus.FAILED and state.current_stage == Stage.RENDER
        assert h.store.get_stage(job.id, Stage.RENDER).status == StageStatus.FAILED
        render_dir = job.job_dir / "work" / "render"
        first_two = {p: p.stat().st_mtime_ns for p in render_dir.glob("clip_0[12].mp4")}
        assert len(first_two) == 2

        job = h.pipeline().run(job)
        assert job.status == JobStatus.DONE
        assert adapters.downloader.downloads == 1  # повторной загрузки нет
        events = [e["event"] for e in read_events(job.job_dir / "job.log")]
        assert events.count("download.start") == 1
        assert events.count("render.clip.skip") == 2
        for path, mtime in first_two.items():
            assert path.stat().st_mtime_ns == mtime  # готовые клипы не пересозданы
        assert _ids(job.job_dir) == reference

        # Готовая задача: ничего не делается.
        again = h.pipeline().run(job)
        assert again.status == JobStatus.DONE
        assert ff.encodes == 2 + 4  # 2 до сбоя (+1 упал), 3 после, итого 6 вызовов


def test_disk_full_message(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    adapters = make_adapters(
        video, fail_on_download=OSError(errno.ENOSPC, "No space left on device")
    )
    with harness(settings, adapters) as h:
        job = h.new_job()
        with pytest.raises(PipelineError, match="Закончилось место на диске в"):
            h.pipeline().run(job)
        assert "Освободи место" in (h.store.get_job(job.id).error or "")


def test_cli_rerun_continues_then_reports_ready(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    adapters = make_adapters(video, ffmpeg=CrashingFFmpeg(crash_on=2))
    use_adapters(adapters)
    first = runner.invoke(app, ["run", URL])
    assert first.exit_code == 1 and "питание пропало" in first.stderr

    second = runner.invoke(app, ["run", "https://www.youtube.com/watch?v=fakeVideo42"])
    assert second.exit_code == 0, second.output
    assert "Продолжаю задачу" in second.stdout and "«нарезка»" in second.stdout
    assert "[1/7]" not in second.stdout
    assert adapters.downloader.downloads == 1
    clips_path = second.stdout.strip().splitlines()[-1].split("Клипы: ", 1)[1]

    third = runner.invoke(app, ["run", URL])
    assert third.exit_code == 0
    assert third.stdout.strip() == f"Задача уже готова: {clips_path}"

    fourth = runner.invoke(app, ["run", URL, "--new"])
    assert fourth.exit_code == 0
    jobs_dir = Path(cli_env["REELSCLIPPER_JOBS_DIR"])
    assert len([p for p in jobs_dir.iterdir() if p.is_dir()]) == 2
