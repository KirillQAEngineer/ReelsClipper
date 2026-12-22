"""Этап select: окна → эвристика → LLM для короткого списка → выбор (FR-006…FR-010, R4–R6)."""

from __future__ import annotations

from pathlib import Path

from reelsclipper.core.count import candidate_count, clip_count
from reelsclipper.core.scoring import (
    HeuristicResult,
    blend,
    confidence,
    heuristic,
    make_reason,
    shortlist,
)
from reelsclipper.core.selection import Scored, select_preferring, to_candidates
from reelsclipper.core.windows import Window, build_windows
from reelsclipper.models import (
    MIN_CLIPS,
    CandidateList,
    Job,
    JobKind,
    JobMode,
    LLMVerdict,
    Signals,
    Stage,
    Transcript,
)
from reelsclipper.stages import AwaitingSelection, StageContext, atomic_write_json, read_json
from reelsclipper.stages.download import load_source

STAGE = Stage.SELECT
WARN_NO_LLM = "LLM недоступна, оценка только по эвристике"
WARN_LLM_OFF = "LLM отключена в настройках, оценка только по эвристике"


def load_transcript(job: Job) -> Transcript:
    return Transcript.model_validate(read_json(job.job_dir / "analysis" / "transcript.json"))


def load_signals(job: Job) -> Signals:
    return Signals.model_validate(read_json(job.job_dir / "analysis" / "signals.json"))


def load_candidates(job: Job, ctx: StageContext) -> CandidateList:
    return CandidateList.model_validate(
        read_json(job.job_dir / "candidates.json"), context={"settings": ctx.settings}
    )


def llm_model_in_use(ctx: StageContext) -> str | None:
    """Имя модели, если LLM настроена и отвечает; иначе ``None`` с предупреждением в логе."""
    if not ctx.settings.llm_model:
        ctx.log.warning("select.llm_disabled", STAGE, message=WARN_LLM_OFF)
        return None
    llm = ctx.adapters.llm
    if llm is None or not llm.available():
        ctx.log.warning("select.llm_unavailable", STAGE, message=WARN_NO_LLM)
        return None
    return str(getattr(llm, "model", ctx.settings.llm_model))


def score_windows(
    windows: list[Window], signals: Signals, n_clips: int, ctx: StageContext, language: object
) -> tuple[list[Scored], str | None]:
    scored = [(w, heuristic(w, signals)) for w in windows]
    model = llm_model_in_use(ctx)
    verdicts: dict[int, LLMVerdict] = {}
    if model is not None:
        short = shortlist([(w, r) for w, r in scored if w.text.strip()], n_clips)
        for w, _ in short:
            verdict = ctx.adapters.llm.score(w.text, language)
            if verdict is not None:
                verdicts[id(w)] = verdict
        ctx.log.info("select.llm_scored", STAGE, windows=len(short), answered=len(verdicts))
    pool: list[Scored] = []
    for w, res in scored:
        verdict = verdicts.get(id(w))
        pool.append(_to_scored(w, res, verdict))
    return pool, model


def _to_scored(w: Window, res: HeuristicResult, verdict: LLMVerdict | None) -> Scored:
    llm_score = verdict.score if verdict else None
    score = blend(res.score, llm_score)
    return Scored(
        window=w,
        score=score,
        heuristic_score=res.score,
        llm_score=llm_score,
        reason=make_reason(res, verdict),
        confidence=confidence(score, has_llm=verdict is not None, low_speech=w.low_speech),
    )


UPLOAD_REASON = "Свой ролик"
UPLOAD_TEXT_MAX = 2000


def run_upload(job: Job, ctx: StageContext) -> list[Path]:
    """Свой ролик (US5, R10): один кандидат на весь ролик, без оценки."""
    source = load_source(job, ctx.settings)
    transcript = load_transcript(job)
    text = " ".join(" ".join(s.text for s in transcript.segments).split())[:UPLOAD_TEXT_MAX]
    result = CandidateList.model_validate(
        {
            "job_id": job.id,
            "n_clips": 1,
            "mode": job.mode,
            "llm_model": None,
            "candidates": [
                {
                    "rank": 1,
                    "id": "c1",
                    "start_s": 0.0,
                    "end_s": source.duration_s,
                    "score": 100,
                    "heuristic_score": 100,
                    "reason": UPLOAD_REASON,
                    "text": text,
                    "confidence": "high",
                    "selected": True,
                }
            ],
        },
        context={"settings": ctx.settings},
    )
    path = atomic_write_json(job.job_dir / "candidates.json", result)
    ctx.log.info("select.upload", STAGE, duration_s=source.duration_s)
    return [path]


def run(job: Job, ctx: StageContext) -> list[Path]:
    if job.kind == JobKind.UPLOAD:
        return run_upload(job, ctx)
    source = load_source(job, ctx.settings)
    transcript = load_transcript(job)
    signals = load_signals(job)
    s = ctx.settings
    n = clip_count(source.duration_s)
    k = candidate_count(n)
    windows = build_windows(transcript, signals, source.duration_s, s.clip_min_s, s.clip_max_s)
    ctx.log.info("select.windows", STAGE, windows=len(windows), n_clips=n, k=k)
    pool, model = score_windows(windows, signals, n, ctx, source.language)
    rated = [p for p in pool if p.llm_score is not None]
    others = [p for p in pool if p.llm_score is None]
    chosen = select_preferring(rated, others, k, s.clip_min_s)
    if MIN_CLIPS <= len(chosen) < n:
        # Не набралось нужных непересекающихся моментов: берём сколько нашлось, но не меньше 5.
        ctx.log.warning("select.fewer_clips", STAGE, wanted=n, found=len(chosen))
        n = len(chosen)
    candidates = to_candidates(chosen, n, context={"settings": s})
    result = CandidateList.model_validate(
        {
            "job_id": job.id,
            "n_clips": n,
            "mode": job.mode,
            "llm_model": model,
            "candidates": [c.model_dump() for c in candidates],
        },
        context={"settings": s},
    )
    path = atomic_write_json(job.job_dir / "candidates.json", result)
    weak = [c.id for c in result.candidates if c.selected and c.score < 40]
    if weak:
        ctx.log.warning("select.weak", STAGE, candidates=weak)
    if job.mode == JobMode.PICK:
        # Этап завершится только после выбора владельца (pick / run --pick).
        ctx.log.info("select.waiting", STAGE, candidates=len(result.candidates))
        raise AwaitingSelection(str(path))
    ctx.log.info("select.chosen", STAGE, candidates=len(result.candidates), selected=n)
    return [path]
