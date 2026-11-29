"""Этап report: report.json и report.md из одних данных (FR-020, contracts/job-folder.md)."""

from __future__ import annotations

from pathlib import Path

from reelsclipper.errors import fmt_duration
from reelsclipper.models import Job, JobReport, Stage, utcnow
from reelsclipper.stages import StageContext, atomic_write_json, atomic_write_text
from reelsclipper.stages.download import load_source
from reelsclipper.stages.metadata import load_meta
from reelsclipper.stages.render import load_render_meta, selected_in_time_order
from reelsclipper.stages.select import WARN_LLM_OFF, WARN_NO_LLM, load_candidates

STAGE = Stage.REPORT


def build_report(job: Job, ctx: StageContext) -> JobReport:
    source = load_source(job, ctx.settings)
    candidates = load_candidates(job, ctx)
    selected = selected_in_time_order(job, ctx)
    clips = []
    warnings: list[str] = []
    if candidates.llm_model is None:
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
            }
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


def _mmss(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def render_markdown(report: JobReport) -> str:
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
    return "\n".join(lines) + "\n"


def run(job: Job, ctx: StageContext) -> list[Path]:
    report = build_report(job, ctx)
    json_path = atomic_write_json(job.job_dir / "report.json", report)
    md_path = atomic_write_text(job.job_dir / "report.md", render_markdown(report))
    ctx.log.info("report.written", STAGE, clips=report.n_clips, warnings=len(report.warnings))
    return [json_path, md_path]
