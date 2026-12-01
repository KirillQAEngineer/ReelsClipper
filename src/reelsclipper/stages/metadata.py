"""Этап metadata: новые метаданные, проверка, брак в work/rejected (FR-016…FR-019, R8)."""

from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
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


@dataclass(frozen=True)
class SourceFacts:
    """Что ищем в клипах: теги исходника, ``info.json`` и строки для поиска в байтах."""

    tags: ProbeTags
    info: dict[str, Any]
    needles: dict[bytes, str]


def source_facts(job: Job, ctx: StageContext) -> SourceFacts:
    tags = ProbeTags.from_ffprobe(ctx.adapters.ffmpeg.probe(job.job_dir / "source" / "video.mp4"))
    info: dict[str, Any] = read_json(job.job_dir / "source" / "info.json")
    return SourceFacts(tags, info, byte_needles(info, extra=sensitive_values(tags, {})))


def clean_and_check(
    ctx: StageContext,
    src: Path,
    tmp: Path,
    facts: SourceFacts,
    when: datetime,
    uid: uuid.UUID,
    done: list[tuple[str, str]],
) -> tuple[MetadataCheck, ClipFacts]:
    """Перепаковка без исходных метаданных с новыми ``creation_time`` и uid, затем сверка.

    Общая для клипов (фича 001) и Reels (фича 002, FR-009).
    """
    ff = ctx.adapters.ffmpeg
    ff.remux_clean(src, tmp, creation_time=_mp4_time(when), uid=str(uid))
    probe = ProbeTags.from_ffprobe(ff.probe(tmp))
    exif = ctx.adapters.exiftool.read(tmp) if ctx.adapters.exiftool is not None else None
    clip = ClipFacts(
        probe=probe,
        uid=str(uid),
        creation_time=probe.creation_time or "",
        found_in_bytes=find_in_chunks(_chunks(tmp), facts.needles),
        exiftool=exif,
    )
    return check_clip(facts.tags, facts.info, clip, done), clip


def run(job: Job, ctx: StageContext) -> list[Path]:
    selected = selected_in_time_order(job, ctx)
    facts = source_facts(job, ctx)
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
        when = base + timedelta(seconds=index)
        ok, clip = _clean_one(job, ctx, index, cand.id, facts, when, done)
        if ok is not None:
            outputs.append(ok)
            done.append((clip.creation_time, clip.uid))
        else:
            rejected.append(index)
    if rejected:
        raise StageFailed(
            f"В клипах {', '.join(map(str, rejected))} остались исходные метаданные, "
            "они отложены в work/rejected"
        )
    return [*outputs, *(meta_path(job, i) for i in range(1, len(selected) + 1))]


def _clean_one(
    job: Job,
    ctx: StageContext,
    index: int,
    candidate_id: str,
    facts: SourceFacts,
    when: datetime,
    done: list[tuple[str, str]],
) -> tuple[Path | None, ClipFacts]:
    """Новые метаданные одного клипа: файл в ``clips/`` или брак в ``work/rejected``."""
    rendered, _ = render_paths(job, index)
    uid = uuid.uuid4()
    name = f"clip_{index:02d}_{uid.hex[:8]}.mp4"
    tmp = tmp_target(job.job_dir / "work" / "metadata" / name)
    check, clip = clean_and_check(ctx, rendered, tmp, facts, when, uid, done)
    record = {
        "index": index,
        "candidate_id": candidate_id,
        "file": f"clips/{name}",
        "new_metadata": NewMetadata(creation_time=when, uid=uid).model_dump(mode="json"),
        "metadata_check": check.model_dump(mode="json"),
    }
    if check.passed:
        path = atomic_move(tmp, job.job_dir / "clips" / name)
        atomic_write_json(meta_path(job, index), record)
        ctx.log.info("metadata.clip.ok", STAGE, index=index, file=name, tools=check.tools)
        return path, clip
    atomic_move(tmp, job.job_dir / "work" / "rejected" / name)
    atomic_write_json(meta_path(job, index), record)
    ctx.log.error("metadata.clip.rejected", STAGE, index=index, leaked=check.leaked_fields)
    return None, clip


def metadata_one(job: Job, ctx: StageContext, index: int) -> Path:
    """Новые метаданные одного перекодированного клипа (обрезка, US2, R2 шаг 3).

    Старый файл клипа удаляется только после успешной проверки нового.
    """
    selected = selected_in_time_order(job, ctx)
    if not 1 <= index <= len(selected):
        raise StageFailed(f"Клипа {index} в задаче нет")
    facts = source_facts(job, ctx)
    (job.job_dir / "clips").mkdir(parents=True, exist_ok=True)
    old: str | None = None
    if meta_path(job, index).exists():
        old = load_meta(job, index).get("file")
    others: list[tuple[str, str]] = []
    for i in range(1, len(selected) + 1):
        if i == index or not meta_path(job, i).exists():
            continue
        m = NewMetadata.model_validate(load_meta(job, i)["new_metadata"])
        others.append((_mp4_time(m.creation_time), str(m.uid)))
    path, _clip = _clean_one(
        job, ctx, index, selected[index - 1].id, facts, utcnow().replace(microsecond=0), others
    )
    if path is None:
        raise StageFailed(
            f"В клипе {index} остались исходные метаданные, он отложен в work/rejected"
        )
    if old and old != path.relative_to(job.job_dir).as_posix():
        (job.job_dir / old).unlink(missing_ok=True)
    return path


def load_meta(job: Job, index: int) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(meta_path(job, index).read_text(encoding="utf-8"))
    return data
