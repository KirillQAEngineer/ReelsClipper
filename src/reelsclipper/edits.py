"""Обрезка одного Reel владельцем (фича 005, US2, research.md R2–R4).

``ClipEdit`` лежит в ``<job>/publish/edits/clip_NN.json``. Этапы конвейера берут отрезок
клипа из правки (``stages.render.selected_in_time_order``), поэтому пересборка одного
Reel это ``render_one`` → ``metadata_one`` → ``prepare`` только этого номера → отчёт.
Остальные клипы задачи не перекодируются.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reelsclipper.config import Settings
from reelsclipper.core import banners as banner_core
from reelsclipper.core import trim
from reelsclipper.joblog import JobLog
from reelsclipper.locks import job_lock
from reelsclipper.models import (
    BannerPlacement,
    CandidateList,
    Captions,
    ClipEdit,
    CoverStyle,
    Job,
    MomentCandidate,
    PublicationStatus,
    Stage,
    TemplateSnapshot,
    Word,
    job_settings,
)
from reelsclipper.stages import (
    Adapters,
    StageContext,
    atomic_write_json,
    atomic_write_text,
    read_json,
)
from reelsclipper.stages.render import edit_path, load_edit, render_paths
from reelsclipper.store import INFLIGHT, Store

EXIT_ARGS = 2
EXIT_LOCKED = 4
EXIT_BUSY = 5
WORDS_AROUND_S = 300.0  # слова для шкалы в окне: ±5 мин вокруг отрезка


class EditError(Exception):
    """Правку нельзя применить. ``code`` это код выхода CLI, ``status`` это HTTP."""

    def __init__(self, message: str, code: int = EXIT_ARGS, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class EditLocked(EditError):
    """Reel опубликован (код 4) или публикуется прямо сейчас (код 5)."""

    def __init__(self, message: str, code: int = EXIT_LOCKED) -> None:
        super().__init__(message, code, 409)


@dataclass(frozen=True)
class Segment:
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


# --- чтение ---------------------------------------------------------------------------


def _auto(job: Job, settings: Settings) -> list[MomentCandidate]:
    settings = job_settings(settings, job)
    path = job.job_dir / "candidates.json"
    if not path.exists():
        raise EditError("Клипов ещё нет: дождись нарезки", status=409)
    cl = CandidateList.model_validate(read_json(path), context={"settings": settings})
    return sorted(cl.selected, key=lambda c: c.start_s)


def auto_segment(job: Job, settings: Settings, index: int) -> Segment:
    """Отрезок, выбранный системой (без правки)."""
    auto = _auto(job, settings)
    if not 1 <= index <= len(auto):
        raise EditError(f"Клипа {index} в задаче нет", status=404)
    c = auto[index - 1]
    return Segment(c.start_s, c.end_s)


def current_segment(job: Job, settings: Settings, index: int) -> Segment:
    auto = auto_segment(job, settings, index)
    edit = load_edit(job, index)
    return Segment(edit.start_s, edit.end_s) if edit is not None else auto


def source_duration(job: Job) -> float:
    data = read_json(job.job_dir / "source" / "source.json")
    return float(data["duration_s"])


def words(job: Job) -> list[Word]:
    path = job.job_dir / "analysis" / "transcript.json"
    if not path.exists():
        return []
    from reelsclipper.stages.select import load_transcript

    return [w for s in load_transcript(job).segments for w in s.words]


def lock_reason(store: Store, job: Job, index: int) -> tuple[str, int] | None:
    """Почему обрезка недоступна: опубликован (код 4) или публикуется (код 5)."""
    for p in store.job_publications(job.id):
        if p.clip_index != index:
            continue
        if p.status == PublicationStatus.PUBLISHED:
            return "Reel уже опубликован: выложенный ролик не меняется", EXIT_LOCKED
        if p.status in INFLIGHT:
            return "Reel сейчас публикуется: дождись конца публикации", EXIT_BUSY
    return None


def ensure_unlocked(store: Store, job: Job, index: int) -> None:
    reason = lock_reason(store, job, index)
    if reason is not None:
        raise EditLocked(*reason)


def ensure_ready(store: Store, job: Job) -> None:
    if not store.stage_is_done(job, Stage.METADATA):
        raise EditError("Сначала дождись готовых клипов", EXIT_BUSY, 409)


def plan(
    job: Job,
    settings: Settings,
    index: int,
    start_s: float | None,
    end_s: float | None,
    snap: bool = True,
) -> trim.Bounds:
    """Итоговые границы без сохранения: прилипают только сдвинутые края (FR-011)."""
    settings = job_settings(settings, job)
    cur = current_segment(job, settings, index)
    start = cur.start_s if start_s is None else float(start_s)
    end = cur.end_s if end_s is None else float(end_s)
    ws = words(job) if snap else []
    if snap and abs(start - cur.start_s) > 1e-3:
        start = trim.snap_to_phrase(ws, start, "start")
    if snap and abs(end - cur.end_s) > 1e-3:
        end = trim.snap_to_phrase(ws, end, "end")
    try:
        return trim.check_bounds(
            start,
            end,
            source_duration(job),
            auto_min_s=settings.clip_min_s,
            auto_max_s=settings.clip_max_s,
        )
    except trim.TrimError as exc:
        raise EditError(str(exc), EXIT_LOCKED, 422) from None


def view(store: Store, settings: Settings, job: Job, index: int) -> dict[str, Any]:
    """Данные для вкладки «Длина» (contracts/gui-api.md › GET .../edit)."""
    settings = job_settings(settings, job)
    auto = auto_segment(job, settings, index)
    edit = load_edit(job, index)
    cur = Segment(edit.start_s, edit.end_s) if edit is not None else auto
    lo, hi = cur.start_s - WORDS_AROUND_S, cur.end_s + WORDS_AROUND_S
    reason = lock_reason(store, job, index)
    warnings: list[str] = []
    if not settings.clip_min_s <= cur.duration_s <= settings.clip_max_s:
        warnings.append(
            f"Длина {cur.duration_s:.1f} с вне обычных "
            f"{settings.clip_min_s:g}–{settings.clip_max_s:g} с"
        )
    return {
        "start_s": cur.start_s,
        "end_s": cur.end_s,
        "duration_s": round(cur.duration_s, 3),
        "auto": {"start_s": auto.start_s, "end_s": auto.end_s},
        "source_s": source_duration(job),
        "snap": edit.snap if edit is not None else True,
        "edited": edit is not None,
        "words": [
            {"s": round(w.start, 3), "e": round(w.end, 3)}
            for w in words(job)
            if lo <= w.start <= hi
        ],
        "phrases": _phrases_near(job, lo, hi),
        "banners": [b.model_dump(mode="json") for b in edit.banners] if edit else [],
        "banner_warnings": banner_warnings(job, settings, index, edit.banners if edit else []),
        "locked": reason is not None,
        "locked_reason": reason[0] if reason else None,
        "warnings": warnings,
        "preview": preview_window(job, settings, index),
    }


def preview_window(job: Job, settings: Settings, index: int) -> dict[str, Any] | None:
    """Окно 9:16 для предпросмотра обрезки в браузере (#108), без кодирования.

    Видео это исходник задачи, окно сдвигается по кадрированию последней сборки клипа.
    ``track`` это точки «время исходника, левый край окна»; за крайними точками окно
    стоит на месте. Нет метаданных сборки → режим по размеру кадра, окно по центру.
    ``None``, если размер исходника неизвестен.
    """
    from reelsclipper.core.reframe import build_trajectory

    try:
        src = read_json(job.job_dir / "source" / "source.json")
        w, h = int(src["width"]), int(src["height"])
        video = str(src.get("path") or "source/video.mp4")
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if w <= 0 or h <= 0:
        return None
    base = build_trajectory([], w, h)
    out: dict[str, Any] = {
        "video": video,
        "frame_w": w,
        "frame_h": h,
        "mode": base.mode.value,
        "crop_w": base.crop_w,
        "track": [],
    }
    try:
        meta = read_json(render_paths(job, index)[1])
        t0 = float(meta["start_s"])
        traj = meta.get("trajectory") or {}
        track = [
            [round(t0 + float(t), 3), float(x)]
            for t, x in zip(traj.get("times") or [], traj.get("xs") or [], strict=False)
        ]
        mode, crop_w = str(meta["reframe"]), int(meta["crop_w"])
    except (OSError, ValueError, KeyError, TypeError):
        return out
    out.update(mode=mode, crop_w=crop_w, track=track)
    return out


def _phrases_near(job: Job, lo: float, hi: float) -> dict[str, list[float]]:
    starts, ends = trim.phrase_edges(words(job))
    return {
        "starts": [t for t in starts if lo <= t <= hi],
        "ends": [t for t in ends if lo <= t <= hi],
    }


def boundary_frames(
    settings: Settings, ffmpeg: Any, job: Job, start_s: float, end_s: float
) -> dict[str, Path]:
    """Кадры исходника на границах, по одному кадру ffmpeg (кэш ``data_dir/preview``)."""
    from reelsclipper.templates import _trim_cache, preview_dir

    src = job.job_dir / "source" / "video.mp4"
    work = preview_dir(settings)
    st = src.stat()
    out: dict[str, Path] = {}
    for name, t in (("start", start_s), ("end", max(0.0, end_s - 0.05))):
        key = hashlib.sha256(
            f"trim\0{src.resolve()}\0{st.st_mtime_ns}\0{t:.2f}".encode()
        ).hexdigest()[:32]
        dest = work / f"cover_{key}.jpg"
        if not dest.exists():
            ffmpeg.extract_frame(src, round(t * 1000), dest)
        out[name] = dest
    _trim_cache(work)
    return out


# --- пересборка -----------------------------------------------------------------------


Progress = Callable[[str], None]


def _shift_cover(job: Job, index: int, old: Segment, new: Segment) -> None:
    from reelsclipper.stages.prepare import captions_path, load_captions

    if not captions_path(job).exists():
        return
    caps = load_captions(job)
    entry = caps.get(index)
    if entry is None or entry.cover_at_s is None:
        return
    moved = trim.shift_cover(entry.cover_at_s, old.start_s, new.start_s, new.duration_s)
    clips = [
        c.model_copy(update={"cover_at_s": moved}) if c.index == index else c for c in caps.clips
    ]
    atomic_write_json(captions_path(job), Captions(clips=clips))


def _rebuild(
    store: Store,
    settings: Settings,
    adapters: Adapters,
    job: Job,
    index: int,
    log: JobLog,
    progress: Progress,
    replaced: list[bool],
) -> None:
    """Пересборка одного Reel; ``replaced[0]`` = файл клипа уже заменён новым."""
    from reelsclipper import templates
    from reelsclipper.stages import prepare, report
    from reelsclipper.stages.metadata import metadata_one
    from reelsclipper.stages.render import render_one

    ctx = StageContext(
        settings=job_settings(settings, job), log=log, adapters=adapters, spin_store=store
    )
    progress(f"Клип {index}: нарезка и 9:16")
    render_one(job, ctx, index)
    progress(f"Клип {index}: новые метаданные")
    from reelsclipper.models import StageStatus
    from reelsclipper.stages import relative_outputs

    run = store.get_stage(job.id, Stage.METADATA)
    new_clip = metadata_one(job, ctx, index)
    replaced[0] = True
    # Имя файла клипа сменилось: этап metadata должен ссылаться на новый файл.
    prefix = f"clips/clip_{index:02d}_"
    outputs = [o for o in run.outputs if not o.startswith(prefix)]
    outputs += relative_outputs(job, [new_clip])
    store.set_stage(job.id, Stage.METADATA, StageStatus.DONE, outputs=sorted(outputs))
    if store.stage_is_done(job, Stage.PREPARE):
        progress(f"Клип {index}: субтитры, заголовок и обложка")
        templates.ensure_snapshot(store, settings, job)
        ctx.locked_clips = templates.locked_clips(store, job)
        prepare.run(job, ctx, only=frozenset({index}))
    if store.stage_is_done(job, Stage.REPORT):
        report.run(job, ctx)


class _Backup:
    """Состояние одного клипа до пересборки: вернуть его, если клип не заменился.

    Нарезка (``work/render``) сохраняется жёсткой ссылкой: ``commit_tmp`` заменяет файл
    переименованием, поэтому старое видео остаётся целым без копирования.
    """

    def __init__(self, job: Job, index: int) -> None:
        from reelsclipper.stages.metadata import meta_path
        from reelsclipper.stages.prepare import captions_path
        from reelsclipper.stages.render import render_paths

        self.texts: dict[Path, bytes | None] = {}
        for p in (edit_path(job, index), captions_path(job), meta_path(job, index)):
            self.texts[p] = p.read_bytes() if p.exists() else None
        self.links: list[tuple[Path, Path]] = []
        for p in render_paths(job, index):
            if not p.exists():
                continue
            bak = p.with_name(p.name + ".bak")
            bak.unlink(missing_ok=True)
            try:
                os.link(p, bak)
            except OSError:
                shutil.copy2(p, bak)
            self.links.append((p, bak))

    def restore(self) -> None:
        for p, raw in self.texts.items():
            if raw is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)
        for p, bak in self.links:
            os.replace(bak, p)
        self.links = []

    def drop(self) -> None:
        for _p, bak in self.links:
            bak.unlink(missing_ok=True)
        self.links = []


def apply(
    store: Store,
    settings: Settings,
    adapters: Adapters,
    job: Job,
    index: int,
    bounds: trim.Bounds | None,
    *,
    snap: bool = True,
    progress: Progress | None = None,
) -> Segment:
    """Сохраняет правку (``bounds``) или сбрасывает её (``None``) и пересобирает один Reel.

    Если нарезка или метаданные не удались, прежняя правка возвращается и файлы Reel
    остаются старыми. Reel в плане публикаций остаётся на своём месте (US2-6).
    """
    emit = progress or (lambda _line: None)
    ensure_ready(store, job)
    ensure_unlocked(store, job, index)
    with job_lock(job.job_dir) as got:
        if not got:
            raise EditError("Задача сейчас занята, подожди", EXIT_BUSY, 409)
        # Публикатор мог взять Reel между проверкой и замком: проверяем ещё раз.
        ensure_unlocked(store, job, index)
        old_seg = current_segment(job, settings, index)
        path = edit_path(job, index)
        old_edit = load_edit(job, index)
        backup = _Backup(job, index)
        if bounds is None and old_edit is not None and old_edit.banners:
            # Сброс длины не убирает баннеры (US6): правка остаётся с отрезком системы.
            auto = auto_segment(job, settings, index)
            atomic_write_json(
                path,
                ClipEdit(
                    index=index,
                    start_s=auto.start_s,
                    end_s=auto.end_s,
                    snap=old_edit.snap,
                    banners=old_edit.banners,
                ),
            )
        elif bounds is None:
            path.unlink(missing_ok=True)
        else:
            edit = ClipEdit(
                index=index,
                start_s=bounds.start_s,
                end_s=bounds.end_s,
                snap=snap,
                banners=old_edit.banners if old_edit is not None else [],
            )
            atomic_write_json(path, edit)
        new_seg = current_segment(job, settings, index)
        with JobLog(job.job_dir) as log:
            log.info(
                "edit.trim",
                index=index,
                start_s=new_seg.start_s,
                end_s=new_seg.end_s,
                snap=snap,
                reset=bounds is None,
            )
            replaced = [False]
            try:
                _shift_cover(job, index, old_seg, new_seg)
                _rebuild(store, settings, adapters, job, index, log, emit, replaced)
            except BaseException:
                if not replaced[0]:
                    # Клип не поменялся: правка, обложка, запись клипа и нарезка как были.
                    backup.restore()
                else:
                    backup.drop()
                log.error("edit.trim.failed", index=index, exc_info=True)
                raise
            backup.drop()
    return new_seg


# --- баннеры (US6) ---------------------------------------------------------------------


def _cover_style(job: Job) -> CoverStyle:
    from reelsclipper.stages.prepare import snapshot_file

    path = snapshot_file(job)
    if not path.exists():
        return CoverStyle()
    try:
        return TemplateSnapshot.model_validate(read_json(path)).cover
    except (OSError, ValueError):
        return CoverStyle()


def _image_sizes(
    settings: Settings, placements: list[BannerPlacement]
) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for p in placements:
        if p.image and p.image not in out:
            try:
                out[p.image] = banner_core.image_size(settings.data_dir / p.image)
            except (OSError, banner_core.BannerError):
                continue
    return out


def banner_warnings(
    job: Job, settings: Settings, index: int, placements: list[BannerPlacement]
) -> list[str]:
    """Предупреждения о перекрытии заголовка и субтитров (FR-053)."""
    if not placements:
        return []
    from reelsclipper.stages.prepare import load_asset

    try:
        asset = load_asset(job, index)
    except (OSError, ValueError):
        asset = None
    seg = current_segment(job, settings, index)
    late = [
        f"Баннер {n} показывается до {p.end_s:g} с, а Reel теперь {seg.duration_s:.1f} с"
        for n, p in enumerate(placements, start=1)
        if p.end_s is not None and p.end_s > seg.duration_s + 0.05
    ]
    return late + banner_core.overlaps(
        placements,
        hook=asset.hook if asset is not None else "",
        style=_cover_style(job),
        subtitles=asset.has_subtitles if asset is not None else True,
        images=_image_sizes(settings, placements),
    )


def check_banners(
    job: Job, settings: Settings, index: int, placements: list[BannerPlacement]
) -> list[str]:
    """Проверка баннеров без сохранения: число, отрезок, файлы. Возвращает предупреждения."""
    seg = current_segment(job, settings, index)
    try:
        banner_core.validate(placements, seg.duration_s)
    except banner_core.BannerError as exc:
        raise EditError(str(exc)) from None
    for n, p in enumerate(placements, start=1):
        if p.image and not (settings.data_dir / p.image).is_file():
            raise EditError(f"Баннер {n}: картинка не найдена, добавь её в библиотеку заново")
    return banner_warnings(job, settings, index, placements)


def set_banners(
    store: Store,
    settings: Settings,
    adapters: Adapters,
    job: Job,
    index: int,
    placements: list[BannerPlacement],
    *,
    progress: Progress | None = None,
) -> list[str]:
    """Сохраняет баннеры Reel и пересобирает только его (``prepare`` одного номера).

    Видео клипа не перекодируется заново: баннеры прожигаются вместе с субтитрами. Если
    пересборка не удалась, возвращается прежняя правка. Если Reel уже успел замениться
    (сбой на отчёте), его отпечаток не совпадёт с правкой и следующий ``prepare``
    пересоберёт его по прежним баннерам.
    """
    emit = progress or (lambda _line: None)
    ensure_ready(store, job)
    ensure_unlocked(store, job, index)
    warnings = check_banners(job, settings, index, placements)
    with job_lock(job.job_dir) as got:
        if not got:
            raise EditError("Задача сейчас занята, подожди", EXIT_BUSY, 409)
        ensure_unlocked(store, job, index)
        path = edit_path(job, index)
        old_raw = path.read_bytes() if path.exists() else None
        old_edit = load_edit(job, index)
        auto = auto_segment(job, settings, index)
        if old_edit is not None:
            new_edit: ClipEdit | None = old_edit.model_copy(update={"banners": placements})
            trimmed = (old_edit.start_s, old_edit.end_s) != (auto.start_s, auto.end_s)
            if not placements and not trimmed:
                new_edit = None
        elif placements:
            new_edit = ClipEdit(
                index=index, start_s=auto.start_s, end_s=auto.end_s, banners=placements
            )
        else:
            new_edit = None
        if new_edit is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write_json(path, ClipEdit.model_validate(new_edit.model_dump()))
        with JobLog(job.job_dir) as log:
            log.info(
                "edit.banners",
                index=index,
                count=len(placements),
                ids=[p.banner_id for p in placements],
            )
            try:
                _rebuild_banners(store, settings, adapters, job, index, log, emit)
            except BaseException:
                if old_raw is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(old_raw)
                log.error("edit.banners.failed", index=index, exc_info=True)
                raise
    return warnings


def _rebuild_banners(
    store: Store,
    settings: Settings,
    adapters: Adapters,
    job: Job,
    index: int,
    log: JobLog,
    progress: Progress,
) -> None:
    from reelsclipper import templates
    from reelsclipper.stages import prepare, report

    if not store.stage_is_done(job, Stage.PREPARE):
        return  # Reels ещё не собраны: баннеры возьмёт обычный этап prepare
    ctx = StageContext(
        settings=job_settings(settings, job), log=log, adapters=adapters, spin_store=store
    )
    progress(f"Клип {index}: баннеры, субтитры и заголовок")
    templates.ensure_snapshot(store, settings, job)
    ctx.locked_clips = templates.locked_clips(store, job)
    prepare.run(job, ctx, only=frozenset({index}))
    if store.stage_is_done(job, Stage.REPORT):
        report.run(job, ctx)


def banner_frame(
    settings: Settings,
    ffmpeg: Any,
    job: Job,
    index: int,
    at_s: float,
    placements: list[BannerPlacement],
) -> Path:
    """Кадр Reel в момент ``at_s`` с баннерами до сохранения (FR-053, кэш ``data_dir/preview``)."""
    from reelsclipper.assets import FONT_FAMILY
    from reelsclipper.core.subtitles import build_ass
    from reelsclipper.stages.metadata import load_meta
    from reelsclipper.stages.prepare import _workdir, publish_dir
    from reelsclipper.templates import _trim_cache, preview_dir

    try:
        clip_file = job.job_dir / load_meta(job, index)["file"]
    except (OSError, KeyError, ValueError):
        raise EditError("Клипа ещё нет: дождись нарезки", status=409) from None
    info = ffmpeg.stream_info(clip_file)
    at = min(max(0.0, at_s), max(0.0, info.duration_s - 0.05))
    ass_file = publish_dir(job) / f"clip_{index:02d}.ass"
    base = (
        ass_file.read_text(encoding="utf-8")
        if ass_file.exists()
        else build_ass([], "", FONT_FAMILY, _cover_style(job))
    )
    ass = banner_core.add_to_ass(
        banner_core.strip_banners(base), placements, FONT_FAMILY, info.duration_s
    )
    try:
        items = banner_core.overlays(
            placements, settings.data_dir, (info.width, info.height), info.duration_s
        )
    except (OSError, banner_core.BannerError) as exc:
        raise EditError(f"Картинка баннера недоступна: {exc}") from None
    st = clip_file.stat()
    key = hashlib.sha256(
        "\0".join(
            [
                "banners",
                str(clip_file.resolve()),
                str(st.st_mtime_ns),
                f"{at:.2f}",
                ass,
                *(f"{o.path.name}:{o.x}:{o.y}:{o.w}:{o.h}" for o in items),
            ]
        ).encode()
    ).hexdigest()[:32]
    work = preview_dir(settings)
    dest = work / f"cover_{key}.jpg"
    if not dest.exists():
        wd = _workdir(job)
        # Имя по ключу: параллельные предпросмотры не читают чужой ASS (сервер многопоточный).
        name = f"preview_banners_{index:02d}_{key[:12]}.ass"
        atomic_write_text(wd / name, ass)
        tmp = dest.with_name(dest.stem + ".part.jpg")
        try:
            ffmpeg.render_banner_frame(clip_file, at, name, wd, tmp, items)
            os.replace(tmp, dest)
        finally:
            (wd / name).unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
    _trim_cache(work)
    return dest


__all__ = [
    "EditError",
    "EditLocked",
    "Segment",
    "apply",
    "auto_segment",
    "banner_frame",
    "banner_warnings",
    "boundary_frames",
    "check_banners",
    "current_segment",
    "ensure_ready",
    "ensure_unlocked",
    "plan",
    "preview_window",
    "set_banners",
    "view",
]
