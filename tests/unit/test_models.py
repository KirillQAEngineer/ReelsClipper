from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from reelsclipper.config import Settings
from reelsclipper.models import (
    STAGES,
    CandidateList,
    Clip,
    Job,
    JobReport,
    LLMVerdict,
    MetadataCheck,
    MomentCandidate,
    Orientation,
    Segment,
    Signals,
    SourceVideo,
    Stage,
    StageRun,
    Word,
)

NOW = datetime(2026, 11, 29, 19, 5, 12, tzinfo=UTC)


def test_stage_order() -> None:
    assert [s.value for s in STAGES] == [
        "download",
        "analyze",
        "select",
        "render",
        "metadata",
        "prepare",
        "report",
    ]
    assert Stage.RENDER.order == 3
    assert Stage.PREPARE.order == Stage.METADATA.order + 1


# --- Job ---------------------------------------------------------------------------


def _job(**kw: Any) -> Job:
    base: dict[str, Any] = {
        "id": "20261129-190512-a1b2c3",
        "url": "https://youtu.be/x",
        "job_dir": Path("/tmp/j"),
    }
    return Job(**(base | kw))


def test_job_defaults() -> None:
    job = _job()
    assert job.status == "created"
    assert job.mode == "auto"
    assert job.created_at.tzinfo is not None


@pytest.mark.parametrize(
    "bad_id", ["20261129-190512", "2026-11-29-a1b2c3", "20261129-190512-ZZZZZZ", "title-video"]
)
def test_job_id_format(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        _job(id=bad_id)


def test_job_error_is_one_phrase() -> None:
    with pytest.raises(ValidationError):
        _job(error="строка 1\nстрока 2")
    assert _job(error="  Прервано  ").error == "Прервано"


def test_job_rejects_unknown_status_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        _job(status="paused")
    with pytest.raises(ValidationError):
        _job(title="нельзя")


def test_datetime_serialized_utc_iso() -> None:
    msk = timezone(timedelta(hours=3))
    job = _job(created_at=datetime(2026, 11, 29, 22, 5, 12, tzinfo=msk))
    data = json.loads(job.model_dump_json())
    assert data["created_at"] == "2026-11-29T19:05:12.000Z"


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError):
        _job(created_at=datetime(2026, 1, 1))


def test_stage_run_outputs_relative() -> None:
    run = StageRun(job_id="j", stage=Stage.DOWNLOAD, outputs=["source/video.mp4"])
    assert run.status == "pending"
    for bad in ["/etc/passwd", "../x.json"]:
        with pytest.raises(ValidationError):
            StageRun(job_id="j", stage=Stage.DOWNLOAD, outputs=[bad])


# --- SourceVideo -------------------------------------------------------------------


def _source(duration: float, **kw: Any) -> dict[str, Any]:
    return {
        "url": "u",
        "source_key": "youtube:x",
        "duration_s": duration,
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "orientation": "landscape",
    } | kw


@pytest.mark.parametrize("duration", [300, 2400, 10_800])
def test_source_duration_in_range(duration: float) -> None:
    assert SourceVideo.model_validate(_source(duration)).duration_s == duration


@pytest.mark.parametrize("duration", [299.9, 10_800.1, 0])
def test_source_duration_out_of_range(duration: float) -> None:
    with pytest.raises(ValidationError, match="FR-003"):
        SourceVideo.model_validate(_source(duration))


def test_source_duration_uses_settings_from_context() -> None:
    small = Settings.model_construct(min_source_s=10, max_source_s=600)
    ok = SourceVideo.model_validate(_source(20), context={"settings": small})
    assert ok.duration_s == 20
    with pytest.raises(ValidationError):
        SourceVideo.model_validate(_source(601), context={"settings": small})


def test_source_language_enum() -> None:
    assert SourceVideo.model_validate(_source(400, language="ru")).language == "ru"
    with pytest.raises(ValidationError):
        SourceVideo.model_validate(_source(400, language="de"))


@pytest.mark.parametrize(
    ("w", "h", "expected"),
    [
        (1920, 1080, Orientation.LANDSCAPE),
        (1080, 1920, Orientation.PORTRAIT),
        (1080, 1080, Orientation.SQUARE),
        (1080, 1350, Orientation.SQUARE),
        (320, 240, Orientation.LANDSCAPE),
    ],
)
def test_orientation(w: int, h: int, expected: Orientation) -> None:
    assert SourceVideo.orientation_for(w, h) == expected


# --- Transcript / Signals ------------------------------------------------------------


def test_word_and_segment_order() -> None:
    with pytest.raises(ValidationError):
        Word(start=2, end=1, word="x", prob=0.5)
    with pytest.raises(ValidationError):
        Segment(start=5, end=4, text="x")
    with pytest.raises(ValidationError):
        Word(start=1, end=2, word="x", prob=1.5)


def test_signals_speech_ratio_bounds() -> None:
    assert Signals(speech_ratio=0.78).window_s == 0.5
    with pytest.raises(ValidationError):
        Signals(speech_ratio=1.2)


def test_timecodes_three_decimals() -> None:
    w = Word(start=1.23456, end=2.000049, word="да", prob=0.9)
    assert json.loads(w.model_dump_json()) == {
        "start": 1.235,
        "end": 2.0,
        "word": "да",
        "prob": 0.9,
    }


# --- MomentCandidate / CandidateList -------------------------------------------------


def _cand(rank: int, start: float, length: float = 40, **kw: Any) -> dict[str, Any]:
    return {
        "rank": rank,
        "id": f"c{rank}",
        "start_s": start,
        "end_s": start + length,
        "score": 80,
        "heuristic_score": 70,
        "llm_score": 87,
        "reason": "Законченная история",
        "text": "текст",
        "confidence": "high",
    } | kw


def test_candidate_valid() -> None:
    c = MomentCandidate.model_validate(_cand(1, 10))
    assert c.duration_s == 40
    assert c.selected is False


@pytest.mark.parametrize(
    "override",
    [
        {"id": "c2"},
        {"rank": 0, "id": "c0"},
        {"score": 101},
        {"heuristic_score": -1},
        {"llm_score": 120},
        {"reason": ""},
        {"reason": "x" * 201},
        {"confidence": "unknown"},
        {"start_s": -1},
    ],
)
def test_candidate_constraints(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MomentCandidate.model_validate(_cand(1, 10) | override)


@pytest.mark.parametrize("length", [29.9, 60.1])
def test_candidate_length_30_60(length: float) -> None:
    with pytest.raises(ValidationError, match="FR-008"):
        MomentCandidate.model_validate(_cand(1, 10, length))


def test_candidate_llm_score_nullable() -> None:
    assert MomentCandidate.model_validate(_cand(1, 0, llm_score=None)).llm_score is None


def _list(cands: list[dict[str, Any]]) -> dict[str, Any]:
    return {"job_id": "j", "n_clips": 5, "mode": "auto", "llm_model": None, "candidates": cands}


def test_candidate_list_valid() -> None:
    cl = CandidateList.model_validate(
        _list([_cand(i, (i - 1) * 50, selected=i <= 2) for i in range(1, 9)])
    )
    assert [c.id for c in cl.selected] == ["c1", "c2"]


def test_candidate_list_rejects_overlap() -> None:
    cands = [_cand(i, (i - 1) * 50) for i in range(1, 9)]
    cands[3] = _cand(4, 120)  # c3 = 100..140
    with pytest.raises(ValidationError, match="FR-009"):
        CandidateList.model_validate(_list(cands))


def test_candidate_list_rank_sequence_and_size() -> None:
    with pytest.raises(ValidationError):
        CandidateList.model_validate(_list([_cand(i, i * 50) for i in (1, 2, 3, 4, 6)]))
    with pytest.raises(ValidationError):
        CandidateList.model_validate(_list([_cand(i, i * 50) for i in range(1, 5)]))
    with pytest.raises(ValidationError):
        CandidateList.model_validate(
            _list([_cand(i, i * 50) for i in range(1, 9)]) | {"n_clips": 11}
        )


# --- Clip / MetadataCheck / JobReport -------------------------------------------------


def test_metadata_check_consistency() -> None:
    assert MetadataCheck(passed=True, tools=["ffprobe", "bytes"]).passed
    with pytest.raises(ValidationError):
        MetadataCheck(passed=True, leaked_fields=["title"])
    with pytest.raises(ValidationError):
        MetadataCheck(passed=False)


def _clip(index: int, **kw: Any) -> dict[str, Any]:
    start = 100.0 * index
    return {
        "index": index,
        "candidate_id": f"c{index}",
        "file": f"clips/clip_{index:02d}_{index:08x}.mp4",
        "start_s": start,
        "end_s": start + 44,
        "duration_s": 44.0,
        "reframe": "speaker",
        "new_metadata": {
            "creation_time": (NOW + timedelta(seconds=index)).isoformat(),
            "uid": str(uuid4()),
        },
        "metadata_check": {"passed": True, "leaked_fields": [], "tools": ["ffprobe", "bytes"]},
    } | kw


def test_clip_valid_and_defaults() -> None:
    clip = Clip.model_validate(_clip(1))
    assert (clip.width, clip.height) == (1080, 1920)


@pytest.mark.parametrize(
    "override",
    [
        {"file": "clips/Секретное название.mp4"},
        {"file": "clips/clip_1_abc.mp4"},
        {"width": 720},
        {"index": 11},
        {"reframe": "zoom"},
        {"duration_s": 25.0},
        {"duration_s": 61.0},
        {"end_s": 50.0},
        {"candidate_id": "x1"},
    ],
)
def test_clip_constraints(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Clip.model_validate(_clip(1) | override)


def _report(clips: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    extra = {"score": 80, "reason": "Причина", "text": "", "confidence": "high"}
    return {
        "job_id": "20261129-190512-a1b2c3",
        "source": {"url": "https://youtu.be/x", "duration_s": 2412.0, "language": "ru"},
        "n_clips": len(clips),
        "mode": "auto",
        "llm_model": "qwen2.5:3b",
        "clips": [c | extra for c in clips],
        "warnings": [],
        "started_at": NOW.isoformat(),
        "finished_at": (NOW + timedelta(minutes=38)).isoformat(),
        "elapsed_s": 2280.0,
    } | kw


def test_report_valid_roundtrip() -> None:
    report = JobReport.model_validate(_report([_clip(i) for i in range(1, 8)]))
    data = json.loads(report.model_dump_json())
    assert data["started_at"].endswith("Z")
    assert JobReport.model_validate(data) == report


def test_report_rejects_failed_metadata_check() -> None:
    bad = _clip(2, metadata_check={"passed": False, "leaked_fields": ["title"], "tools": []})
    with pytest.raises(ValidationError, match="прошедшие"):
        JobReport.model_validate(_report([_clip(1), bad, *[_clip(i) for i in range(3, 6)]]))


def test_report_rejects_duplicate_uid_or_time() -> None:
    clips = [_clip(i) for i in range(1, 6)]
    clips[1]["new_metadata"] = clips[0]["new_metadata"]
    with pytest.raises(ValidationError, match="FR-017"):
        JobReport.model_validate(_report(clips))


def test_report_clip_count_and_order() -> None:
    with pytest.raises(ValidationError):
        JobReport.model_validate(_report([_clip(i) for i in range(1, 5)]))
    clips = [_clip(i) for i in range(1, 6)]
    clips[0]["index"] = 3
    with pytest.raises(ValidationError):
        JobReport.model_validate(_report(clips))
    with pytest.raises(ValidationError):
        JobReport.model_validate(
            _report([_clip(i) for i in range(1, 6)], finished_at="2020-01-01T00:00:00Z")
        )


def test_llm_verdict_schema() -> None:
    v = LLMVerdict(score=90, reason="Сильный крючок", hook=True, complete=True)
    assert v.score == 90
    with pytest.raises(ValidationError):
        LLMVerdict(score=90, reason="x" * 121, hook=True, complete=True)
