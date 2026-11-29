"""Модели данных фичи 001 (specs/001-link-to-clips/data-model.md).

Время везде UTC ISO 8601, таймкоды и длительности в секундах с 3 знаками. Пороги
длительности берутся из настроек (``Settings``), переданных в контексте валидации
(``model_validate(..., context={"settings": s})``); без контекста действуют значения
по умолчанию из ``config.Settings``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationInfo,
    field_validator,
    model_validator,
)

from reelsclipper.config import Settings

JOB_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
CLIP_FILE_RE = re.compile(r"^clips/clip_\d{2}_[0-9a-f]{8}\.mp4$")
CLIP_WIDTH = 1080
CLIP_HEIGHT = 1920
MIN_CLIPS = 5
MAX_CLIPS = 10


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


UtcDatetime = Annotated[
    AwareDatetime,
    AfterValidator(_to_utc),
    PlainSerializer(_iso_utc, return_type=str),
]
Seconds = Annotated[
    float,
    Field(ge=0),
    PlainSerializer(lambda v: round(v, 3), return_type=float),
]
Score = Annotated[int, Field(ge=0, le=100)]


def utcnow() -> datetime:
    return datetime.now(UTC)


def _limits(info: ValidationInfo) -> Settings:
    ctx = info.context or {}
    settings = ctx.get("settings")
    if isinstance(settings, Settings):
        return settings
    return _DEFAULT_LIMITS


# Только пороги длительности: остальные поля здесь не используются.
_DEFAULT_LIMITS = Settings.model_construct(
    min_source_s=Settings.model_fields["min_source_s"].default,
    max_source_s=Settings.model_fields["max_source_s"].default,
    clip_min_s=Settings.model_fields["clip_min_s"].default,
    clip_max_s=Settings.model_fields["clip_max_s"].default,
)

# Допуск на округление таймкодов до 3 знаков и длительность по ffprobe.
_EPS = 1e-3


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# --- Перечисления -------------------------------------------------------------------


class Stage(StrEnum):
    """Этапы конвейера в порядке выполнения (FR-021)."""

    DOWNLOAD = "download"
    ANALYZE = "analyze"
    SELECT = "select"
    RENDER = "render"
    METADATA = "metadata"
    REPORT = "report"

    @property
    def order(self) -> int:
        return STAGES.index(self)


STAGES: tuple[Stage, ...] = tuple(Stage)


class JobMode(StrEnum):
    AUTO = "auto"
    PICK = "pick"


class JobStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    WAITING_SELECTION = "waiting_selection"
    DONE = "done"
    FAILED = "failed"


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Orientation(StrEnum):
    LANDSCAPE = "landscape"
    SQUARE = "square"
    PORTRAIT = "portrait"


class Language(StrEnum):
    RU = "ru"
    EN = "en"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Reframe(StrEnum):
    SPEAKER = "speaker"
    MOTION = "motion"
    CENTER = "center"
    LETTERBOX = "letterbox"


# --- Задача и этапы -----------------------------------------------------------------


class Job(_Model):
    id: str
    url: str = Field(min_length=1)
    source_key: str | None = None
    job_dir: Path
    mode: JobMode = JobMode.AUTO
    status: JobStatus = JobStatus.CREATED
    current_stage: Stage | None = None
    error: str | None = None
    created_at: UtcDatetime = Field(default_factory=utcnow)
    started_at: UtcDatetime | None = None
    finished_at: UtcDatetime | None = None

    @field_validator("id")
    @classmethod
    def _id_format(cls, value: str) -> str:
        if not JOB_ID_RE.match(value):
            raise ValueError("id задачи должен иметь вид YYYYMMDD-HHMMSS-<6 hex>")
        return value

    @field_validator("error")
    @classmethod
    def _error_one_line(cls, value: str | None) -> str | None:
        if value is not None and "\n" in value.strip():
            raise ValueError("ошибка задачи пишется одной фразой (SC-007)")
        return value.strip() if value is not None else None


class StageRun(_Model):
    job_id: str
    stage: Stage
    status: StageStatus = StageStatus.PENDING
    started_at: UtcDatetime | None = None
    finished_at: UtcDatetime | None = None
    outputs: list[str] = Field(default_factory=list)
    error: str | None = None

    @field_validator("outputs")
    @classmethod
    def _relative_outputs(cls, value: list[str]) -> list[str]:
        for item in value:
            p = Path(item)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError(f"выход этапа должен быть путём внутри папки задачи: {item}")
        return value


# --- Исходник и анализ --------------------------------------------------------------


class SourceVideo(_Model):
    url: str
    source_key: str
    path: str = "source/video.mp4"
    duration_s: Seconds
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: float = Field(gt=0)
    orientation: Orientation
    language: Language | None = None
    original_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("duration_s")
    @classmethod
    def _duration_in_range(cls, value: float, info: ValidationInfo) -> float:
        lim = _limits(info)
        if not lim.min_source_s <= value <= lim.max_source_s:
            raise ValueError(
                f"длительность исходника {value:.0f} с вне диапазона "
                f"{lim.min_source_s:.0f}–{lim.max_source_s:.0f} с (FR-003)"
            )
        return value

    @staticmethod
    def orientation_for(width: int, height: int) -> Orientation:
        """Портрет/квадрат: ширина/высота ≤ 9/16 + 2% или почти 1:1 (research.md R7)."""
        ratio = width / height
        if ratio <= 9 / 16 * 1.02:
            return Orientation.PORTRAIT
        if 0.98 <= ratio <= 1.02 or ratio < 1:
            return Orientation.SQUARE
        return Orientation.LANDSCAPE


class Word(_Model):
    start: Seconds
    end: Seconds
    word: str
    prob: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> Word:
        if self.end < self.start:
            raise ValueError("конец слова раньше начала")
        return self


class Segment(_Model):
    start: Seconds
    end: Seconds
    text: str
    words: list[Word] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ordered(self) -> Segment:
        if self.end < self.start:
            raise ValueError("конец фразы раньше начала")
        return self


class Transcript(_Model):
    language: Language | None = None
    segments: list[Segment] = Field(default_factory=list)


class Signals(_Model):
    window_s: float = Field(default=0.5, gt=0)
    loudness: list[float] = Field(default_factory=list)
    scene_cuts: list[Seconds] = Field(default_factory=list)
    motion: list[float] = Field(default_factory=list)
    speech_ratio: float = Field(ge=0, le=1)


# --- Кандидаты и клипы --------------------------------------------------------------


class MomentCandidate(_Model):
    rank: int = Field(ge=1)
    id: str
    start_s: Seconds
    end_s: Seconds
    score: Score
    heuristic_score: Score
    llm_score: Score | None = None
    reason: str = Field(min_length=1, max_length=200)
    text: str = ""
    confidence: Confidence
    selected: bool = False

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> MomentCandidate:
        if self.id != f"c{self.rank}":
            raise ValueError(f"id кандидата должен быть c{self.rank}")
        lim = _limits(info)
        length = self.end_s - self.start_s
        if not lim.clip_min_s - _EPS <= length <= lim.clip_max_s + _EPS:
            raise ValueError(
                f"длина кандидата {length:.3f} с вне {lim.clip_min_s:g}–{lim.clip_max_s:g} с "
                "(FR-008)"
            )
        return self

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


class CandidateList(_Model):
    """Содержимое ``candidates.json`` (contracts/candidates.schema.json)."""

    job_id: str
    n_clips: int = Field(ge=MIN_CLIPS, le=MAX_CLIPS)
    mode: JobMode
    llm_model: str | None = None
    candidates: list[MomentCandidate] = Field(min_length=MIN_CLIPS)

    @model_validator(mode="after")
    def _invariants(self) -> CandidateList:
        ranks = [c.rank for c in self.candidates]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError("кандидаты должны идти по rank 1..K без пропусков")
        by_time = sorted(self.candidates, key=lambda c: c.start_s)
        for a, b in pairwise(by_time):
            if b.start_s < a.end_s:
                raise ValueError(f"кандидаты {a.id} и {b.id} пересекаются (FR-009)")
        return self

    @property
    def selected(self) -> list[MomentCandidate]:
        return [c for c in self.candidates if c.selected]


class MetadataCheck(_Model):
    passed: bool
    leaked_fields: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> MetadataCheck:
        if self.passed == bool(self.leaked_fields):
            raise ValueError("passed должно быть true ровно тогда, когда утечек нет")
        return self


class NewMetadata(_Model):
    creation_time: UtcDatetime
    uid: UUID


class Clip(_Model):
    index: int = Field(ge=1, le=MAX_CLIPS)
    candidate_id: str = Field(pattern=r"^c[0-9]+$")
    file: str
    start_s: Seconds
    end_s: Seconds
    duration_s: Seconds
    width: int = CLIP_WIDTH
    height: int = CLIP_HEIGHT
    reframe: Reframe
    new_metadata: NewMetadata
    metadata_check: MetadataCheck

    @field_validator("file")
    @classmethod
    def _file_name(cls, value: str) -> str:
        if not CLIP_FILE_RE.match(value):
            raise ValueError("файл клипа должен быть clips/clip_NN_<8 hex>.mp4 (FR-018)")
        return value

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> Clip:
        if (self.width, self.height) != (CLIP_WIDTH, CLIP_HEIGHT):
            raise ValueError("клип должен быть 1080×1920 (FR-013)")
        if self.end_s <= self.start_s:
            raise ValueError("конец клипа раньше начала")
        lim = _limits(info)
        # Фактическая длина по ffprobe может отличаться на кадр.
        if not lim.clip_min_s - 0.1 <= self.duration_s <= lim.clip_max_s + 0.1:
            raise ValueError(
                f"длина клипа {self.duration_s:.3f} с вне {lim.clip_min_s:g}–{lim.clip_max_s:g} с"
            )
        return self


class ReportClip(Clip):
    score: Score
    reason: str = Field(min_length=1)
    text: str = ""
    confidence: Confidence


class ReportSource(_Model):
    url: str
    duration_s: Seconds
    language: Language | None = None


class JobReport(_Model):
    """Содержимое ``report.json`` (contracts/report.schema.json)."""

    job_id: str
    source: ReportSource
    n_clips: int = Field(ge=MIN_CLIPS, le=MAX_CLIPS)
    mode: JobMode
    llm_model: str | None = None
    clips: list[ReportClip] = Field(min_length=MIN_CLIPS, max_length=MAX_CLIPS)
    warnings: list[str] = Field(default_factory=list)
    started_at: UtcDatetime
    finished_at: UtcDatetime
    elapsed_s: Seconds

    @model_validator(mode="after")
    def _check(self) -> JobReport:
        if any(not c.metadata_check.passed for c in self.clips):
            raise ValueError("в отчёт попадают только клипы, прошедшие проверку метаданных")
        if [c.index for c in self.clips] != list(range(1, len(self.clips) + 1)):
            raise ValueError("клипы в отчёте нумеруются 1..N")
        uids = {c.new_metadata.uid for c in self.clips}
        times = {c.new_metadata.creation_time for c in self.clips}
        if len(uids) != len(self.clips) or len(times) != len(self.clips):
            raise ValueError("creation_time и uid должны быть уникальны среди клипов (FR-017)")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at раньше started_at")
        return self


class LLMVerdict(_Model):
    """Ответ локальной LLM по JSON-схеме research.md R5."""

    score: Score
    reason: str = Field(min_length=1, max_length=120)
    hook: bool
    complete: bool
