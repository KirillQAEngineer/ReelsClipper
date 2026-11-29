"""Этап download: проверка ссылки до загрузки, загрузка, source.json (FR-002, FR-003)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from reelsclipper.adapters.downloader import source_key
from reelsclipper.config import Settings
from reelsclipper.errors import SourceRejected
from reelsclipper.models import Job, SourceVideo, Stage
from reelsclipper.stages import StageContext, atomic_write_json

STAGE = Stage.DOWNLOAD
INFO_KEYS = ("title", "id", "uploader", "channel", "webpage_url", "uploader_id", "channel_id")


def check_probe(info: dict[str, Any], settings: Settings) -> None:
    """Отказ до загрузки: плейлист, эфир, длительность вне диапазона (FR-003)."""
    if info.get("_type") == "playlist" or info.get("entries") is not None:
        raise SourceRejected.playlist()
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise SourceRejected.live()
    duration = info.get("duration")
    if duration:
        if float(duration) < settings.min_source_s:
            raise SourceRejected.too_short(float(duration))
        if float(duration) > settings.max_source_s:
            raise SourceRejected.too_long(float(duration))


def probe(job: Job, ctx: StageContext) -> dict[str, Any]:
    info: dict[str, Any] = ctx.adapters.downloader.probe(job.url)
    check_probe(info, ctx.settings)
    return info


def run(job: Job, ctx: StageContext) -> list[Path]:
    src = job.job_dir / "source"
    video = src / "video.mp4"
    info = probe(job, ctx)
    ctx.log.info("download.fetch", STAGE, url=job.url)
    downloaded: dict[str, Any] = ctx.adapters.downloader.download(job.url, video)
    info = info | {k: v for k, v in downloaded.items() if v is not None}
    stream = ctx.adapters.ffmpeg.stream_info(video)
    file_tags = (ctx.adapters.ffmpeg.probe(video).get("format") or {}).get("tags") or {}
    duration = stream.duration_s or float(info.get("duration") or 0)
    if duration < ctx.settings.min_source_s:
        raise SourceRejected.too_short(duration)
    if duration > ctx.settings.max_source_s:
        raise SourceRejected.too_long(duration)
    source = SourceVideo.model_validate(
        {
            "url": job.url,
            "source_key": source_key(info),
            "duration_s": duration,
            "width": stream.width,
            "height": stream.height,
            "fps": stream.fps,
            "orientation": SourceVideo.orientation_for(stream.width, stream.height),
            "original_metadata": {
                "tags": file_tags,
                **{k: info[k] for k in INFO_KEYS if info.get(k) is not None},
            },
        },
        context={"settings": ctx.settings},
    )
    info_path = atomic_write_json(src / "info.json", info)
    source_path = atomic_write_json(src / "source.json", source)
    ctx.log.info(
        "download.saved",
        STAGE,
        size_mb=round(video.stat().st_size / 1e6, 1),
        duration_s=duration,
        width=stream.width,
        height=stream.height,
    )
    return [video, info_path, source_path]


def load_source(job: Job, settings: Settings) -> SourceVideo:
    from reelsclipper.stages import read_json

    return SourceVideo.model_validate(
        read_json(job.job_dir / "source" / "source.json"), context={"settings": settings}
    )
