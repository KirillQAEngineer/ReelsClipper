"""Подготовленная задача без ffmpeg и подключённый аккаунт для тестов публикации."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from reelsclipper.config import Settings
from reelsclipper.models import (
    IgAccount,
    IgAccountType,
    Job,
    JobReport,
    MetadataCheck,
    PublishAsset,
)
from reelsclipper.stages import atomic_write_json
from reelsclipper.store import Store

# 01.12.2026 12:00 UTC = 15:00 по Москве, до слота 18:00 МСК (15:00 UTC).
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET_TOKEN = "IGAAsecretTokenValue1234567890"

GOOD_PROBE: dict[str, Any] = {
    "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "5.0"},
    "streams": [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": 1080,
            "height": 1920,
            "avg_frame_rate": "24/1",
        },
        {"codec_type": "audio", "codec_name": "aac"},
    ],
}


def good_probe(path: object) -> dict[str, Any]:
    return GOOD_PROBE


def _clip(index: int, score: int) -> dict[str, Any]:
    start = 10.0 * index
    return {
        "index": index,
        "candidate_id": f"c{index}",
        "file": f"clips/clip_{index:02d}_{index:08x}.mp4",
        "start_s": start,
        "end_s": start + 5,
        "duration_s": 5.0,
        "reframe": "speaker",
        "new_metadata": {
            "creation_time": (NOW + timedelta(seconds=index)).isoformat(),
            "uid": str(uuid4()),
        },
        "metadata_check": {"passed": True, "leaked_fields": [], "tools": ["ffprobe"]},
        "score": score,
        "reason": "Причина",
        "text": "Текст клипа",
        "confidence": "high",
    }


def prepared_job(store: Store, settings: Settings, scores: tuple[int, ...] = (50, 90, 70)) -> Job:
    """Задача с Reels в ``publish/`` и отчётом, как после этапов prepare и report."""
    job = store.create_job("https://youtu.be/fakeVideo42", settings.jobs_dir)
    (job.job_dir / "publish").mkdir(parents=True)
    clips = []
    for index, score in enumerate(scores, start=1):
        reel = f"publish/reel_{index:02d}_{index:08x}.mp4"
        (job.job_dir / reel).write_bytes(b"\0" * 2048)
        asset = PublishAsset(
            clip_index=index,
            clip_file=f"clips/clip_{index:02d}_{index:08x}.mp4",
            file=reel,
            hook=f"Хук номер {index}",
            caption=f"Описание клипа {index}.\n\n#reels",
            hashtags=["reels"],
            text_source="llm",  # type: ignore[arg-type]
            has_subtitles=True,
            thumb_offset_ms=1000,
            cover_preview=f"publish/cover_{index:02d}.jpg",
            fingerprint="a" * 64,
            duration_s=5.0,
            size_bytes=2048,
            metadata_check=MetadataCheck(passed=True, tools=["ffprobe"]),
        )
        atomic_write_json(job.job_dir / "publish" / f"clip_{index:02d}.json", asset)
        clips.append(_clip(index, score) | {"hook": asset.hook, "reel_file": reel})
    # В отчёте не меньше 5 клипов (модель фичи 001); Reels есть только у первых.
    clips += [_clip(i, 30) for i in range(len(scores) + 1, 6)]
    report = JobReport.model_validate(
        {
            "job_id": job.id,
            "source": {"url": job.url, "duration_s": 60.0, "language": "ru"},
            "n_clips": len(clips),
            "mode": "auto",
            "llm_model": "fake-llm",
            "clips": clips,
            "warnings": [],
            "started_at": NOW.isoformat(),
            "finished_at": NOW.isoformat(),
            "elapsed_s": 1.0,
        },
        context={"settings": settings},
    )
    atomic_write_json(job.job_dir / "report.json", report)
    return job


def connect(store: Store, now: datetime = NOW, days: int = 60) -> IgAccount:
    return store.upsert_account(
        IgAccount(
            ig_user_id="17841400000000000",
            username="kirill_reels",
            account_type=IgAccountType.MEDIA_CREATOR,
            token_issued_at=now - timedelta(hours=1),
            token_expires_at=now + timedelta(days=days),
        )
    )


def trimmable_job(store: Store, settings: Settings) -> Any:
    """``prepared_job`` плюс то, что нужно обрезке (US2): кандидаты, исходник, слова, этапы.

    Клипы по 5 с каждые 10 с исходника длиной 60 с; слова каждую секунду по 0,6 с.
    """
    from reelsclipper.models import Stage, StageStatus

    job = prepared_job(store, settings, scores=(50, 90, 70, 60, 40))
    d = job.job_dir
    cands = [
        {
            "rank": i,
            "id": f"c{i}",
            "start_s": 10.0 * i - 5.0,
            "end_s": 10.0 * i,
            "score": 50,
            "heuristic_score": 50,
            "reason": "Причина",
            "text": "Текст",
            "confidence": "high",
            "selected": True,
        }
        for i in range(1, 6)
    ]
    atomic_write_json(
        d / "candidates.json",
        {"job_id": job.id, "n_clips": 5, "mode": "auto", "llm_model": None, "candidates": cands},
    )
    (d / "source").mkdir(exist_ok=True)
    (d / "source" / "video.mp4").write_bytes(b"\0" * 64)
    atomic_write_json(
        d / "source" / "source.json",
        {"duration_s": 60.0, "width": 1920, "height": 1080, "path": "source/video.mp4"},
    )
    words = [{"start": t + 0.2, "end": t + 0.8, "word": "слово", "prob": 0.9} for t in range(0, 60)]
    (d / "analysis").mkdir(exist_ok=True)
    atomic_write_json(
        d / "analysis" / "transcript.json",
        {"language": "ru", "segments": [{"start": 0.2, "end": 59.8, "text": "…", "words": words}]},
    )
    (d / "clips").mkdir(exist_ok=True)
    outputs = []
    for i in range(1, 6):
        rel = f"clips/clip_{i:02d}_{i:08x}.mp4"
        (d / rel).write_bytes(b"\0" * 64)
        outputs.append(rel)
    store.set_stage(job.id, Stage.METADATA, StageStatus.DONE, outputs=outputs)
    return job
