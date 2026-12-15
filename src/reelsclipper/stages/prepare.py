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
from reelsclipper.core import banners as banner_core
from reelsclipper.core.caption import (
    CaptionDraft,
    template_caption,
    validate_llm_caption,
)
from reelsclipper.core.subtitles import (
    STYLE_VERSION,
    build_ass,
    chunk_words,
    clip_words,
)
from reelsclipper.core.template import STANDARD_NAME, render_caption, render_hook, standard_template
from reelsclipper.models import (
    CaptionEntry,
    Captions,
    Job,
    Language,
    MomentCandidate,
    PublishAsset,
    Stage,
    TemplateSnapshot,
    TextSource,
    Transcript,
    utcnow,
)
from reelsclipper.spintax import clip_chooser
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
from reelsclipper.stages.render import load_edit, selected_in_time_order

STAGE = Stage.PREPARE
STILL_S = 0.5  # стоп-кадр обложки (фича 004, R11, решение владельца)
STILL_THUMB_MS = 250


def publish_dir(job: Job) -> Path:
    return job.job_dir / "publish"


def captions_path(job: Job) -> Path:
    return publish_dir(job) / "captions.json"


def asset_path(job: Job, index: int) -> Path:
    return publish_dir(job) / f"clip_{index:02d}.json"


def snapshot_file(job: Job) -> Path:
    return publish_dir(job) / "template.json"


def covers_dir(job: Job) -> Path:
    return publish_dir(job) / "covers"


def covers_index_path(job: Job) -> Path:
    return covers_dir(job) / "index.json"


def load_cover_index(job: Job) -> dict[str, Any]:
    """``{"<n>": {"key", "duration_s", "options": [CoverOption]}}`` (data-model.md)."""
    path = covers_index_path(job)
    if not path.exists():
        return {}
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cover_plan(
    at_s: float | None, window_s: float, template_ms: int, duration_s: float
) -> tuple[int, float | None]:
    """Момент обложки → (``thumb_offset`` в мс, момент стоп-кадра или ``None``).

    Кадр внутри окна заголовка берётся прямо из Reel; позже него становится стоп-кадром
    0,5 с в начале Reel, обложка тогда его середина (R11).
    """
    if at_s is None or at_s >= duration_s:
        return template_ms, None
    if at_s <= window_s:
        return round(at_s * 1000), None
    return STILL_THUMB_MS, round(at_s, 3)


def load_snapshot(job: Job, ctx: StageContext) -> TemplateSnapshot:
    """Снимок шаблона задачи (фича 004, R4); нет снимка → «Стандартный» как в фиче 002."""
    path = snapshot_file(job)
    if path.exists():
        return TemplateSnapshot.model_validate(read_json(path))
    body = standard_template(ctx.settings.hashtags)
    return TemplateSnapshot.model_validate(body.model_dump() | {"name": STANDARD_NAME})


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
    from reelsclipper import uploads

    current = load_captions(job)
    entries = {c.index: c for c in current.clips}
    changed = False
    options = uploads.load_options(job)
    for index, cand in clips:
        if index in entries:
            continue
        d = _draft(ctx, cand.text, language)
        entries[index] = CaptionEntry(
            index=index,
            # Свой ролик без галочки «Заголовок»: формула заголовка не применяется (R10).
            hook=d.hook if options is None or options.hook else "",
            text=d.text,
            hashtags=d.hashtags,
            source=d.source,
            account_id=options.account_id if options is not None else None,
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


def _sample_frames(path: Path, duration_s: float, faces: Any) -> list[Any]:
    """Кадры клипа раз в 0,5 с в 270×480 с оценкой (core/covers.py)."""
    import cv2

    from reelsclipper.core.covers import SAMPLE_SIZE, frame_stats, sample_times

    cap = cv2.VideoCapture(str(path))
    out = []
    try:
        for t in sample_times(duration_s):
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, SAMPLE_SIZE)
            found: list[tuple[float, float]] = []
            if faces is not None:
                try:
                    area = float(small.shape[0] * small.shape[1])
                    found = [(f.w * f.h / area, f.score) for f in faces.detect(small)]
                except Exception:  # детектор не должен ронять подготовку
                    found = []
            out.append(frame_stats(t, cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), found))
    finally:
        cap.release()
    return out


def ensure_cover_options(
    job: Job,
    ctx: StageContext,
    index: int,
    clip_file: Path,
    duration_s: float,
    hook_ass: str,
    template_ms: int,
    key: str,
) -> None:
    """Варианты обложки клипа: момент шаблона + до 3 подобранных (US7, R11)."""
    from reelsclipper.core.covers import pick_covers

    idx = load_cover_index(job)
    current = idx.get(str(index))
    if isinstance(current, dict) and current.get("key") == key:
        return
    faces = ctx.adapters.faces
    if faces is not None and hasattr(faces, "cached") and not faces.cached():
        faces = None  # без модели лиц оцениваем только резкость: в сеть не ходим
    tpl_at = min(template_ms / 1000, max(0.0, duration_s - 0.05))
    try:
        picks = pick_covers(
            _sample_frames(clip_file, duration_s, faces), duration_s, exclude=[tpl_at]
        )
    except Exception as exc:  # варианты необязательны: обложка по шаблону остаётся
        ctx.log.warning("prepare.covers.failed", STAGE, index=index, reason=str(exc))
        picks = []
    folder = covers_dir(job)
    folder.mkdir(parents=True, exist_ok=True)
    work = _workdir(job)
    ass_name = f"cover_{index:02d}.ass"
    atomic_write_text(work / ass_name, hook_ass)
    options: list[dict[str, Any]] = []
    moments = [(tpl_at, "template", None), *((p.t, "auto", p.score) for p in picks)]
    for k, (at_s, source, score) in enumerate(moments):
        dest = folder / f"clip_{index:02d}_{k}.jpg"
        tmp = tmp_target(dest)
        try:
            commit_tmp(ctx.adapters.ffmpeg.render_cover(clip_file, at_s, ass_name, work, tmp), dest)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            ctx.log.warning("prepare.covers.preview_failed", STAGE, index=index, reason=str(exc))
            continue
        options.append(
            {
                "k": k,
                "at_s": round(at_s, 3),
                "source": source,
                "preview": dest.relative_to(job.job_dir).as_posix(),
                "score": score,
            }
        )
    idx = load_cover_index(job)
    idx[str(index)] = {"key": key, "duration_s": round(duration_s, 3), "options": options}
    atomic_write_json(covers_index_path(job), idx)


def _film_cover(job: Job) -> tuple[Path, str, str] | None:
    """Постер фильма, ASS с названием и ключ для отпечатка (US8, R12) или ``None``."""
    from reelsclipper import films
    from reelsclipper.core.subtitles import build_film_ass

    chosen = films.chosen_poster(job)
    if chosen is None:
        return None
    poster, film = chosen
    film_ass = build_film_ass(film.title, film.meta_line, FONT_FAMILY)
    digest = hashlib.sha256(poster.read_bytes() + film_ass.encode("utf-8")).hexdigest()
    return poster, film_ass, digest


def _workdir(job: Job) -> Path:
    work = job.job_dir / "work" / "prepare"
    fonts = work / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    target = fonts / FONT_FILE.name
    if not target.exists():
        shutil.copyfile(FONT_FILE, target)
    return work


def burn_subtitles(job: Job) -> bool:
    """Субтитры у нарезки всегда, у своего ролика только с галочкой (FR-043)."""
    from reelsclipper import uploads

    options = uploads.load_options(job)
    return options is None or options.subtitles


def run(job: Job, ctx: StageContext, only: frozenset[int] | None = None) -> list[Path]:
    """Reels задачи; ``only`` ограничивает пересборку этими номерами (обрезка, US2)."""
    ff = ctx.adapters.ffmpeg
    selected = selected_in_time_order(job, ctx)
    transcript = Transcript.model_validate(read_json(job.job_dir / "analysis" / "transcript.json"))
    words = [w for seg in transcript.segments for w in seg.words]
    if not burn_subtitles(job):
        words = []
    clips = list(enumerate(selected, start=1))
    publish_dir(job).mkdir(parents=True, exist_ok=True)
    captions = ensure_captions(job, ctx, clips, transcript.language)
    snap = load_snapshot(job, ctx)
    film_cover = _film_cover(job)
    from reelsclipper.templates import clip_tags, job_film_values

    film_vals = job_film_values(job)
    facts = None
    base = utcnow().replace(microsecond=0)
    done: list[tuple[str, str]] = []
    rejected: list[int] = []
    outputs: list[Path] = [captions_path(job), publish_dir(job)]
    stats = {"rebuilt": 0, "reused": 0, "locked": 0}
    for n, (index, cand) in enumerate(clips):
        ctx.log.info("prepare.progress", STAGE, done=n, total=len(clips))
        entry = captions.get(index)
        assert entry is not None
        if only is not None and index not in only:
            outputs.append(asset_path(job, index))
            continue
        if index in ctx.locked_clips and load_asset(job, index) is not None:
            # Выложен или выкладывается: ни текст, ни видео не меняются (фича 004, FR-019).
            outputs.append(asset_path(job, index))
            stats["locked"] += 1
            continue
        clip_file = job.job_dir / load_meta(job, index)["file"]
        info = ff.stream_info(clip_file)
        chunks = chunk_words(clip_words(words, cand.start_s, cand.end_s), clip_len=info.duration_s)
        hook = render_hook(
            snap, entry.hook, clip_chooser(ctx.spin_store, job.account_key, job.id, index, "hook")
        )
        ass_plain = build_ass(chunks, hook, FONT_FAMILY, snap.cover, snap.subs)
        hook_ass = build_ass([], hook, FONT_FAMILY, snap.cover)
        base_fp = fingerprint(clip_file, ass_plain)
        # Баннеры владельца (фича 005, US6): текстовые плашки в ASS, картинки оверлеем.
        edit = load_edit(job, index)
        placements = list(edit.banners if edit is not None and edit.banners else snap.banners)
        ass = banner_core.add_to_ass(ass_plain, placements, FONT_FAMILY, info.duration_s)
        bpart = banner_core.fingerprint_part(placements)
        video_ass = f"{ass}\n{bpart}" if bpart else ass
        ensure_cover_options(
            job,
            ctx,
            index,
            clip_file,
            info.duration_s,
            hook_ass,
            snap.cover.thumb_offset_ms,
            f"{base_fp}:{snap.cover.thumb_offset_ms}",
        )
        thumb_ms, still_at = cover_plan(
            entry.cover_at_s, snap.cover.duration_s, snap.cover.thumb_offset_ms, info.duration_s
        )
        fp = fingerprint(
            clip_file, video_ass if still_at is None else f"{video_ass}\nstill:{still_at}"
        )
        if film_cover is not None:
            # Фильм с выбранным постером (US8): обложка это постер с названием стоп-кадром.
            thumb_ms, still_at = STILL_THUMB_MS, None
            fp = fingerprint(clip_file, f"{video_ass}\nposter:{film_cover[2]}")
        own = list(entry.hashtags) if entry.own_tags else []
        caption, tags = render_caption(
            snap,
            entry.text,
            hook,
            clip_tags(job, own),
            film_vals,
            clip_chooser(ctx.spin_store, job.account_key, job.id, index, "caption"),
        )
        old = load_asset(job, index)
        common: dict[str, Any] = {
            "hook": hook,
            "caption": caption,
            "hashtags": tags,
            "text_source": TextSource.OWNER if entry.edited else entry.source,
            "template_version": snap.version,
        }
        if old is not None and old.fingerprint == fp and (job.job_dir / old.file).exists():
            # Видео не менялось: обновляются только тексты, без перекодирования (R6).
            update = dict(common)
            if old.thumb_offset_ms != thumb_ms and not old.has_still:
                # Сменился только момент кадра обложки (фича 004): новое превью, без кодека.
                cover = job.job_dir / old.cover_preview
                cover_tmp = tmp_target(cover)
                commit_tmp(ff.extract_frame(job.job_dir / old.file, thumb_ms, cover_tmp), cover)
                update["thumb_offset_ms"] = thumb_ms
            atomic_write_json(asset_path(job, index), old.model_copy(update=update))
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
        still = None
        if film_cover is not None:
            atomic_write_text(work / "film.ass", film_cover[1])
            still = ff.render_poster_cover(
                film_cover[0], "film.ass", work, work / f"still_{index:02d}.jpg"
            )
        elif still_at is not None:
            still_ass = f"still_{index:02d}.ass"
            atomic_write_text(work / still_ass, hook_ass)
            still = ff.render_cover(
                clip_file, still_at, still_ass, work, work / f"still_{index:02d}.jpg"
            )
        try:
            overlays = banner_core.overlays(
                placements, ctx.settings.data_dir, (info.width, info.height), info.duration_s
            )
        except (OSError, banner_core.BannerError) as exc:
            raise StageFailed(f"Reel {index}: картинка баннера недоступна ({exc})") from None
        ff.burn_ass(
            clip_file,
            ass_name,
            work,
            burned,
            info.fps,
            ctx.settings.reel_preset,
            still=still,
            still_s=STILL_S,
            size=(info.width, info.height),
            has_audio=info.has_audio,
            overlays=overlays,
        )
        if still is not None:
            still.unlink(missing_ok=True)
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
        commit_tmp(ff.extract_frame(reel, thumb_ms, cover_tmp), cover)
        reel_info = ff.stream_info(reel)
        asset = PublishAsset.model_validate(
            common
            | {
                "clip_index": index,
                "clip_file": clip_file.relative_to(job.job_dir).as_posix(),
                "file": f"publish/{name}",
                "has_subtitles": bool(chunks),
                "thumb_offset_ms": thumb_ms,
                "has_still": still is not None,
                "cover_preview": f"publish/{cover.name}",
                "fingerprint": fp,
                "banners": len(placements),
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
