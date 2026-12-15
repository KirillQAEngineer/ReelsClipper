"""Этап report: report.json и report.md из одних данных (FR-020, contracts/job-folder.md)."""

from __future__ import annotations

from datetime import tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reelsclipper.config import Settings
from reelsclipper.errors import fmt_duration
from reelsclipper.models import (
    Job,
    JobReport,
    Publication,
    ReportPublication,
    Stage,
    job_settings,
    utcnow,
)
from reelsclipper.stages import StageContext, atomic_write_json, atomic_write_text
from reelsclipper.stages.download import load_source
from reelsclipper.stages.metadata import load_meta
from reelsclipper.stages.prepare import load_asset
from reelsclipper.stages.render import load_edit, load_render_meta, selected_in_time_order
from reelsclipper.stages.select import WARN_LLM_OFF, WARN_NO_LLM, load_candidates

if TYPE_CHECKING:
    from reelsclipper.store import Store

STAGE = Stage.REPORT


def build_report(
    job: Job, ctx: StageContext, publications: dict[int, dict[str, Any]] | None = None
) -> JobReport:
    """Отчёт задачи; ``publications`` это статусы публикации по номеру клипа (фича 002)."""
    source = load_source(job, ctx.settings)
    candidates = load_candidates(job, ctx)
    selected = selected_in_time_order(job, ctx)
    clips = []
    warnings: list[str] = []
    from reelsclipper import uploads

    options = uploads.load_options(job)
    if options is not None:
        # Свой ролик моменты не выбирает: про LLM молчим, показываем предупреждения загрузки.
        warnings += options.warnings
    elif candidates.llm_model is None:
        warnings.append(WARN_LLM_OFF if not ctx.settings.llm_model else WARN_NO_LLM)
    for index, cand in enumerate(selected, start=1):
        meta = load_meta(job, index)
        render = load_render_meta(job, index)
        duration = ctx.adapters.ffmpeg.stream_info(job.job_dir / meta["file"]).duration_s
        clips.append(
            {
                "index": index,
                "candidate_id": cand.id,
                "file": meta["file"],
                "start_s": cand.start_s,
                "end_s": cand.end_s,
                "duration_s": duration,
                "width": 1080,
                "height": 1920,
                "score": cand.score,
                "reason": cand.reason,
                "text": cand.text,
                "confidence": cand.confidence,
                "reframe": render["reframe"],
                "new_metadata": meta["new_metadata"],
                "metadata_check": meta["metadata_check"],
                "edited": load_edit(job, index) is not None,
            }
            | _publish_fields(job, index, (publications or {}).get(index))
        )
        if cand.score < 40:
            warnings.append(f"Клип {index}: слабый момент (оценка {cand.score})")
        elif cand.confidence == "low":
            warnings.append(f"Клип {index}: низкая уверенность (мало речи или нет LLM)")
    started = job.started_at or job.created_at
    finished = utcnow()
    return JobReport.model_validate(
        {
            "job_id": job.id,
            "source": {
                "url": job.url,
                "duration_s": source.duration_s,
                "language": source.language,
            },
            "n_clips": len(clips),
            "mode": job.mode,
            "llm_model": candidates.llm_model,
            "clips": clips,
            "warnings": warnings,
            "started_at": started,
            "finished_at": finished,
            "elapsed_s": max(0.0, (finished - started).total_seconds()),
        },
        context={"settings": ctx.settings},
    )


def _publish_fields(job: Job, index: int, publication: dict[str, Any] | None) -> dict[str, Any]:
    asset = load_asset(job, index)
    if asset is None:
        return {}
    return {
        "hook": asset.hook,
        "caption": asset.caption,
        "text_source": asset.text_source,
        "has_subtitles": asset.has_subtitles,
        "reel_file": asset.file,
        "cover_preview": asset.cover_preview,
        "publication": publication,
    }


SOURCE_LABELS = {"llm": "LLM", "template": "шаблон", "owner": "владелец"}
STATE_LABELS = {
    "queued": "в очереди",
    "uploading": "загрузка",
    "processing": "обработка в Instagram",
    "publishing": "публикация",
    "published": "опубликован",
    "failed": "ошибка",
    "paused": "пауза",
    "removed": "снят с очереди",
}


TG_LABELS = {
    "pending": "ждёт отправки",
    "sending": "отправляется",
    "sent": "отправлен в канал",
    "failed": "не отправлен",
}


YT_LABELS = {
    "pending": "ждёт отправки",
    "sending": "отправляется",
    "sent": "на YouTube",
    "failed": "не отправлен",
    "skipped": "пропущен",
}


def publication_view(p: Publication) -> dict[str, Any]:
    """Поля публикации для отчёта (data-model.md › Clip в отчёте, FR-026)."""
    return {
        "status": p.status,
        "slot_at": p.slot_at,
        "published_at": p.published_at,
        "permalink": p.permalink,
        "error": p.error,
    }


def job_publication_views(settings: Settings, job_id: str) -> dict[int, dict[str, Any]]:
    from reelsclipper.store import Store

    if not settings.db_path.exists():
        return {}
    with Store(settings.db_path) as store:
        return {p.clip_index: publication_view(p) for p in store.job_publications(job_id)}


def tg_by_clip(store: Store, publications: list[Publication]) -> dict[int, str]:
    """Статус отправки в Telegram по номеру клипа. Только в ``report.md``: схема
    ``report.json`` (архив фичи 001) полей Telegram не знает.
    """
    posts = {t.publication_id: t.status.value for t in store.list_tg_posts()}
    return {p.clip_index: posts[p.id] for p in publications if p.id in posts}


def yt_by_clip(store: Store, publications: list[Publication]) -> dict[int, str]:
    """Статус отправки на YouTube по номеру клипа (только ``report.md``, как Telegram)."""
    posts = {t.publication_id: t.status.value for t in store.list_yt_posts()}
    return {p.clip_index: posts[p.id] for p in publications if p.id in posts}


TT_LABELS = {
    "pending": "ждёт отправки",
    "sending": "отправляется",
    "sent": "в TikTok",
    "failed": "не отправлен",
    "skipped": "пропущен",
}


def tt_by_clip(store: Store, publications: list[Publication]) -> dict[int, str]:
    """Статус отправки в TikTok по номеру клипа (только ``report.md``, как Telegram)."""
    posts = {t.publication_id: t.status.value for t in store.list_tt_posts()}
    return {p.clip_index: posts[p.id] for p in publications if p.id in posts}


def _job_tt(settings: Settings, job_id: str) -> dict[int, str]:
    from reelsclipper.store import Store

    if not settings.db_path.exists():
        return {}
    with Store(settings.db_path) as store:
        return tt_by_clip(store, store.job_publications(job_id))


def _job_tg(settings: Settings, job_id: str) -> tuple[dict[int, str], dict[int, str]]:
    from reelsclipper.store import Store

    if not settings.db_path.exists():
        return {}, {}
    with Store(settings.db_path) as store:
        pubs = store.job_publications(job_id)
        return tg_by_clip(store, pubs), yt_by_clip(store, pubs)


def update_publications(
    job: Job,
    settings: Settings,
    publications: list[Publication],
    tg: dict[int, str] | None = None,
    yt: dict[int, str] | None = None,
    tt: dict[int, str] | None = None,
) -> Path | None:
    """Обновляет статусы публикации в готовом отчёте без пересчёта клипов (T040)."""
    path = job.job_dir / "report.json"
    if not path.exists():
        return None
    report = JobReport.model_validate_json(
        path.read_text(encoding="utf-8"), context={"settings": job_settings(settings, job)}
    )
    by_index = {p.clip_index: publication_view(p) for p in publications}
    clips = [
        c.model_copy(update={"publication": ReportPublication.model_validate(by_index[c.index])})
        if c.index in by_index
        else c
        for c in report.clips
    ]
    report = report.model_copy(update={"clips": clips})
    atomic_write_json(path, report)
    atomic_write_text(job.job_dir / "report.md", render_markdown(report, settings.tz, tg, yt, tt))
    return path


def _mmss(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def render_markdown(
    report: JobReport,
    tz: tzinfo | None = None,
    tg: dict[int, str] | None = None,
    yt: dict[int, str] | None = None,
    tt: dict[int, str] | None = None,
) -> str:
    src = report.source
    llm = f"LLM {report.llm_model}" if report.llm_model else "без LLM"
    lines = [
        "# Отчёт ReelsClipper",
        "",
        f"Исходник: {src.url} · {fmt_duration(src.duration_s)} · язык "
        f"{src.language or 'не определён'} · клипов {report.n_clips} · {llm}",
        "",
        "| № | Файл | В исходнике | Длина | Оценка | Уверенность | Причина |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in report.clips:
        lines.append(
            f"| {c.index} | {c.file} | {_mmss(c.start_s)}–{_mmss(c.end_s)} | "
            f"{round(c.duration_s)} с | {c.score} | {c.confidence} | {c.reason} |"
        )
    if report.warnings:
        lines += ["", "## Предупреждения", ""] + [f"- {w}" for w in report.warnings]
    for c in report.clips:
        lines += ["", f"### Клип {c.index}", f"> {c.text or '(без речи)'}"]
        if c.reel_file:
            source = SOURCE_LABELS.get(str(c.text_source), str(c.text_source))
            subs = "с субтитрами" if c.has_subtitles else "без субтитров (нет речи)"
            lines += [
                "",
                f"Reel: {c.reel_file} ({subs}) · обложка: {c.cover_preview}",
                f"Хук: **{c.hook}** · текст: {source}",
                "",
                "```",
                c.caption or "",
                "```",
            ]
        if c.publication:
            p = c.publication
            when = p.published_at or p.slot_at
            stamp = ""
            if when is not None:
                stamp = f" · {when.astimezone(tz):%d.%m %H:%M}" + ("" if tz else " UTC")
            tail = f" · {p.permalink}" if p.permalink else (f" · {p.error}" if p.error else "")
            lines.append(
                f"Публикация: {STATE_LABELS.get(p.status.value, p.status.value)}{stamp}{tail}"
            )
            if tg and c.index in tg:
                lines.append(f"Telegram: {TG_LABELS.get(tg[c.index], tg[c.index])}")
            if yt and c.index in yt:
                lines.append(f"YouTube: {YT_LABELS.get(yt[c.index], yt[c.index])}")
            if tt and c.index in tt:
                lines.append(f"TikTok: {TT_LABELS.get(tt[c.index], tt[c.index])}")
    return "\n".join(lines) + "\n"


def run(job: Job, ctx: StageContext) -> list[Path]:
    report = build_report(job, ctx, job_publication_views(ctx.settings, job.id))
    json_path = atomic_write_json(job.job_dir / "report.json", report)
    tg, yt = _job_tg(ctx.settings, job.id)
    tt = _job_tt(ctx.settings, job.id)
    md_path = atomic_write_text(
        job.job_dir / "report.md", render_markdown(report, ctx.settings.tz, tg, yt, tt)
    )
    ctx.log.info("report.written", STAGE, clips=report.n_clips, warnings=len(report.warnings))
    return [json_path, md_path]
