"""Этап ``prepare``: из клипов фичи 001 делает Reels для публикации (фича 002, US1).

На каждый клип: хук и описание (локальная LLM или шаблон) в ``publish/captions.json``,
субтитры по 2–4 слова и хук в ASS, вшивание ffmpeg, перепаковка с новыми метаданными и
проверка (FR-009), превью обложки. Пересобирается только то, что изменилось (R6).
"""

from __future__ import annotations

import hashlib
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from reelsclipper.assets import FONT_FAMILY, FONT_FILE, FONT_SHA256
from reelsclipper.core.caption import (
    CaptionDraft,
    compose_caption,
    template_caption,
    validate_llm_caption,
)
from reelsclipper.core.subtitles import (
    STYLE_VERSION,
    THUMB_OFFSET_MS,
    build_ass,
    chunk_words,
    clip_words,
)
from reelsclipper.models import (
    CaptionEntry,
    Captions,
    Job,
    Language,
    MomentCandidate,
    PublishAsset,
    Stage,
    TextSource,
    Transcript,
    utcnow,
)
from reelsclipper.stages import (
    StageContext,
    StageFailed,
    atomic_move,
    atomic_write_json,
    atomic_write_text,
    commit_tmp,
    read_json,
    tmp_target,
)
from reelsclipper.stages.metadata import clean_and_check, load_meta, source_facts
from reelsclipper.stages.render import selected_in_time_order

STAGE = Stage.PREPARE


def publish_dir(job: Job) -> Path:
    return job.job_dir / "publish"


def captions_path(job: Job) -> Path:
    return publish_dir(job) / "captions.json"


def asset_path(job: Job, index: int) -> Path:
    return publish_dir(job) / f"clip_{index:02d}.json"


def load_captions(job: Job) -> Captions:
    path = captions_path(job)
    return Captions.model_validate(read_json(path)) if path.exists() else Captions()


def load_asset(job: Job, index: int) -> PublishAsset | None:
    path = asset_path(job, index)
    return PublishAsset.model_validate(read_json(path)) if path.exists() else None


def load_assets(job: Job) -> list[PublishAsset]:
    return [
        PublishAsset.model_validate(read_json(p))
        for p in sorted(publish_dir(job).glob("clip_[0-9][0-9].json"))
    ]


def _draft(ctx: StageContext, text: str, language: Language | None) -> CaptionDraft:
    llm = ctx.adapters.llm
    if ctx.settings.llm_model and llm is not None and hasattr(llm, "caption") and text.strip():
        try:
            reply = llm.caption(text, language) if llm.available() else None
        except Exception:  # LLM не должна ронять подготовку (US1-4)
            reply = None
        draft = validate_llm_caption(reply, text, language)
        if draft is not None:
            return draft
        ctx.log.warning("prepare.caption.template", STAGE, reason="LLM не дала годного текста")
    return template_caption(text, language)


def ensure_captions(
    job: Job, ctx: StageContext, clips: list[tuple[int, MomentCandidate]], language: Language | None
) -> Captions:
    """Дописывает недостающие записи; уже готовые и правленные владельцем не трогает."""
    current = load_captions(job)
    entries = {c.index: c for c in current.clips}
    changed = False
    for index, cand in clips:
        if index in entries:
            continue
        d = _draft(ctx, cand.text, language)
        entries[index] = CaptionEntry(
            index=index, hook=d.hook, text=d.text, hashtags=d.hashtags, source=d.source
        )
        changed = True
    captions = Captions(clips=[entries[i] for i in sorted(entries)])
    if changed or not captions_path(job).exists():
        atomic_write_json(captions_path(job), captions)
    return captions


def fingerprint(clip_file: Path, ass: str) -> str:
    """Отпечаток входов видео: клип, субтитры с хуком, стиль, шрифт (research.md R6)."""
    h = hashlib.sha256()
    st = clip_file.stat()
    for part in (clip_file.name, str(st.st_size), ass, str(STYLE_VERSION), FONT_SHA256):
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _workdir(job: Job) -> Path:
    work = job.job_dir / "work" / "prepare"
    fonts = work / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    target = fonts / FONT_FILE.name
    if not target.exists():
        shutil.copyfile(FONT_FILE, target)
    return work


def run(job: Job, ctx: StageContext) -> list[Path]:
    ff = ctx.adapters.ffmpeg
    selected = selected_in_time_order(job, ctx)
    transcript = Transcript.model_validate(read_json(job.job_dir / "analysis" / "transcript.json"))
    words = [w for seg in transcript.segments for w in seg.words]
    clips = list(enumerate(selected, start=1))
    publish_dir(job).mkdir(parents=True, exist_ok=True)
    captions = ensure_captions(job, ctx, clips, transcript.language)
    facts = None
    base = utcnow().replace(microsecond=0)
    done: list[tuple[str, str]] = []
    rejected: list[int] = []
    outputs: list[Path] = [captions_path(job), publish_dir(job)]
    stats = {"rebuilt": 0, "reused": 0}
    for n, (index, cand) in enumerate(clips):
        ctx.log.info("prepare.progress", STAGE, done=n, total=len(clips))
        entry = captions.get(index)
        assert entry is not None
        clip_file = job.job_dir / load_meta(job, index)["file"]
        info = ff.stream_info(clip_file)
        chunks = chunk_words(clip_words(words, cand.start_s, cand.end_s), clip_len=info.duration_s)
        ass = build_ass(chunks, entry.hook, FONT_FAMILY)
        fp = fingerprint(clip_file, ass)
        caption, tags = compose_caption(entry.text, entry.hashtags, ctx.settings.hashtags)
        old = load_asset(job, index)
        common: dict[str, Any] = {
            "hook": entry.hook,
            "caption": caption,
            "hashtags": tags,
            "text_source": TextSource.OWNER if entry.edited else entry.source,
        }
        if old is not None and old.fingerprint == fp and (job.job_dir / old.file).exists():
            # Видео не менялось: обновляются только тексты, без перекодирования (R6).
            atomic_write_json(asset_path(job, index), old.model_copy(update=common))
            outputs.append(asset_path(job, index))
            stats["reused"] += 1
            continue
        if facts is None:
            facts = source_facts(job, ctx)
        work = _workdir(job)
        ass_name = f"clip_{index:02d}.ass"
        atomic_write_text(work / ass_name, ass)
        atomic_write_text(publish_dir(job) / ass_name, ass)
        burned = tmp_target(work / f"burn_{index:02d}.mp4")
        ff.burn_ass(clip_file, ass_name, work, burned, info.fps, ctx.settings.reel_preset)
        uid = uuid.uuid4()
        when = base + timedelta(seconds=index)
        name = f"reel_{index:02d}_{uid.hex[:8]}.mp4"
        tmp = tmp_target(work / name)
        check, clip = clean_and_check(ctx, burned, tmp, facts, when, uid, done)
        burned.unlink(missing_ok=True)
        if not check.passed:
            atomic_move(tmp, job.job_dir / "work" / "rejected" / name)
            rejected.append(index)
            ctx.log.error("prepare.reel.rejected", STAGE, index=index, leaked=check.leaked_fields)
            continue
        done.append((clip.creation_time, clip.uid))
        reel = atomic_move(tmp, publish_dir(job) / name)
        if old is not None and old.file != f"publish/{name}":
            (job.job_dir / old.file).unlink(missing_ok=True)
        cover = publish_dir(job) / f"cover_{index:02d}.jpg"
        cover_tmp = tmp_target(cover)
        commit_tmp(ff.extract_frame(reel, THUMB_OFFSET_MS, cover_tmp), cover)
        reel_info = ff.stream_info(reel)
        asset = PublishAsset.model_validate(
            common
            | {
                "clip_index": index,
                "clip_file": clip_file.relative_to(job.job_dir).as_posix(),
                "file": f"publish/{name}",
                "has_subtitles": bool(chunks),
                "thumb_offset_ms": THUMB_OFFSET_MS,
                "cover_preview": f"publish/{cover.name}",
                "fingerprint": fp,
                "duration_s": reel_info.duration_s,
                "size_bytes": reel.stat().st_size,
                "metadata_check": check,
            }
        )
        atomic_write_json(asset_path(job, index), asset)
        outputs.append(asset_path(job, index))
        stats["rebuilt"] += 1
        ctx.log.info("prepare.reel.ok", STAGE, index=index, file=name, subtitles=bool(chunks))
    if rejected:
        raise StageFailed(
            f"В Reels {', '.join(map(str, rejected))} остались исходные метаданные, "
            "они отложены в work/rejected"
        )
    ctx.log.info("prepare.done", STAGE, **stats)
    return outputs
