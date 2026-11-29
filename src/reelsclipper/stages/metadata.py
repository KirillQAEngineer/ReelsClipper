"""Этап metadata: новые метаданные, проверка, брак в work/rejected (FR-016…FR-019, R8)."""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from reelsclipper.core.metadata_check import (
    ClipFacts,
    ProbeTags,
    byte_needles,
    check_clip,
    find_in_chunks,
    sensitive_values,
)
from reelsclipper.models import Job, MetadataCheck, NewMetadata, Stage, utcnow
from reelsclipper.stages import (
    StageContext,
    StageFailed,
    atomic_move,
    atomic_write_json,
    read_json,
    tmp_target,
)
from reelsclipper.stages.render import render_paths, selected_in_time_order

STAGE = Stage.METADATA
CHUNK = 1 << 20


def meta_path(job: Job, index: int) -> Path:
    return job.job_dir / "work" / "metadata" / f"clip_{index:02d}.json"


def _chunks(path: Path) -> Any:
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            yield chunk


def _mp4_time(dt: Any) -> str:
    return str(dt.strftime("%Y-%m-%dT%H:%M:%S.000000Z"))


def run(job: Job, ctx: StageContext) -> list[Path]:
    selected = selected_in_time_order(job, ctx)
    ff = ctx.adapters.ffmpeg
    video = job.job_dir / "source" / "video.mp4"
    source_tags = ProbeTags.from_ffprobe(ff.probe(video))
    info: dict[str, Any] = read_json(job.job_dir / "source" / "info.json")
    needles = byte_needles(info, extra=sensitive_values(source_tags, {}))
    clips_dir = job.job_dir / "clips"
    rejected_dir = job.job_dir / "work" / "rejected"
    for d in (clips_dir, rejected_dir):
        if d.exists():
            shutil.rmtree(d)
    clips_dir.mkdir(parents=True)
    # creation_time в MP4 хранится с точностью до секунды: у клипов разные секунды (FR-017).
    base = utcnow().replace(microsecond=0)
    done: list[tuple[str, str]] = []
    outputs: list[Path] = []
    rejected: list[int] = []
    for index, cand in enumerate(selected, start=1):
        rendered, _ = render_paths(job, index)
        uid = uuid.uuid4()
        when = base + timedelta(seconds=index)
        name = f"clip_{index:02d}_{uid.hex[:8]}.mp4"
        tmp = tmp_target(job.job_dir / "work" / "metadata" / name)
        ff.remux_clean(rendered, tmp, creation_time=_mp4_time(when), uid=str(uid))
        probe = ProbeTags.from_ffprobe(ff.probe(tmp))
        exif = ctx.adapters.exiftool.read(tmp) if ctx.adapters.exiftool is not None else None
        facts = ClipFacts(
            probe=probe,
            uid=str(uid),
            creation_time=probe.creation_time or "",
            found_in_bytes=find_in_chunks(_chunks(tmp), needles),
            exiftool=exif,
        )
        check: MetadataCheck = check_clip(source_tags, info, facts, done)
        record = {
            "index": index,
            "candidate_id": cand.id,
            "file": f"clips/{name}",
            "new_metadata": NewMetadata(creation_time=when, uid=uid).model_dump(mode="json"),
            "metadata_check": check.model_dump(mode="json"),
        }
        atomic_write_json(meta_path(job, index), record)
        if check.passed:
            outputs.append(atomic_move(tmp, clips_dir / name))
            done.append((facts.creation_time, facts.uid))
            ctx.log.info("metadata.clip.ok", STAGE, index=index, file=name, tools=check.tools)
        else:
            atomic_move(tmp, rejected_dir / name)
            rejected.append(index)
            ctx.log.error("metadata.clip.rejected", STAGE, index=index, leaked=check.leaked_fields)
    if rejected:
        raise StageFailed(
            f"В клипах {', '.join(map(str, rejected))} остались исходные метаданные, "
            "они отложены в work/rejected"
        )
    return [*outputs, *(meta_path(job, i) for i in range(1, len(selected) + 1))]


def load_meta(job: Job, index: int) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(meta_path(job, index).read_text(encoding="utf-8"))
    return data
