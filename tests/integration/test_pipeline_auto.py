"""Полный конвейер на синтетическом ролике с фейками (SC-002, SC-003, US1)."""

from __future__ import annotations

import re
from collections.abc import Callable

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.joblog import read_events
from reelsclipper.models import JobReport, JobStatus
from tests.conftest import SOURCE_TAGS, SyntheticVideo
from tests.harness import harness, job_files, make_adapters

CLIP_RE = re.compile(r"^clip_\d{2}_[0-9a-f]{8}\.mp4$")


def test_auto_pipeline_produces_clean_vertical_clips(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    with harness(settings, make_adapters(video)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        assert job.source_key == "youtube:fakeVideo42"
        assert "fakeVideo42" not in job.id

        clips = sorted((job.job_dir / "clips").iterdir())
        assert len(clips) == 5  # N = 5 для ролика короче 30 мин
        ff = FFmpeg()
        for clip in clips:
            assert CLIP_RE.match(clip.name)
            info = ff.stream_info(clip)
            assert (info.width, info.height) == (1080, 1920)
            assert 3 - 0.1 <= info.duration_s <= 6 + 0.1
            v, a = ff.stream_durations(clip)
            assert a is not None and abs(v - a) <= 1 / 24 + 0.03
            probe = ff.probe(clip)
            tags = probe["format"].get("tags", {})
            for value in SOURCE_TAGS.values():
                assert value not in tags.values()
            assert not probe.get("chapters")
            raw = clip.read_bytes()
            assert "Секретное название исходника".encode() not in raw

        report = JobReport.model_validate_json(
            (job.job_dir / "report.json").read_text(encoding="utf-8"),
            context={"settings": h.settings},
        )
        assert report.n_clips == 5 and report.llm_model == "fake-llm"
        assert [c.index for c in report.clips] == [1, 2, 3, 4, 5]
        assert [c.start_s for c in report.clips] == sorted(c.start_s for c in report.clips)
        assert all(c.metadata_check.passed for c in report.clips)
        assert (
            (job.job_dir / "report.md")
            .read_text(encoding="utf-8")
            .startswith("# Отчёт ReelsClipper")
        )

        files = job_files(job)
        for required in (
            "job.log",
            "source/video.mp4",
            "source/info.json",
            "source/source.json",
            "analysis/audio.wav",
            "analysis/transcript.json",
            "analysis/signals.json",
            "candidates.json",
            "report.json",
            "report.md",
        ):
            assert required in files
        assert {f"work/render/clip_0{i}.mp4" for i in range(1, 6)} <= files
        assert not any(f.endswith(".tmp") or ".tmp." in f for f in files)

        assert [line[:5] for line in h.lines] == [f"[{k}/7]" for k in range(1, 8)]
        assert h.notes.sent and h.notes.sent[-1].startswith("Готово: 5 клипов")
        events = [e["event"] for e in read_events(job.job_dir / "job.log")]
        assert events[0] == "download.start" and "job.done" in events
