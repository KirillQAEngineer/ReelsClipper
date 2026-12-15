"""Модели данных фич 001 и 002 (docs/specs/*/data-model.md).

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
from typing import Annotated, Any, Literal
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

# Фича 002: лимиты Instagram для Reels и правила текста (research.md R5, R10).
REEL_FILE_RE = re.compile(r"^publish/reel_\d{2}_[0-9a-f]{8}\.mp4$")
CAPTION_MAX_CHARS = 2200
HASHTAGS_MAX = 30
MENTIONS_MAX = 20
HOOK_MAX_WORDS = 6
HOOK_MAX_CHARS = 40
REEL_MIN_S = 3.0
REEL_MAX_S = 900.0
REEL_MAX_BYTES = 300 * 1024 * 1024
MAX_PUBLISH_ATTEMPTS = 3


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


def _min_clips(lim: Settings) -> int:
    """5 клипов на нарезку по ссылке; свой ролик даёт задачу с одним Reel (III, фича 005)."""
    return 1 if lim.single_clip else MIN_CLIPS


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
    PREPARE = "prepare"
    REPORT = "report"

    @property
    def order(self) -> int:
        return STAGES.index(self)


STAGES: tuple[Stage, ...] = tuple(Stage)


class ContentType(StrEnum):
    """Что нарезается (фича 004, US8): от этого зависит обложка."""

    OTHER = "other"
    FILM = "film"


class JobKind(StrEnum):
    """Откуда задача (фича 005, R10): нарезка по ссылке или свой загруженный ролик."""

    LINK = "link"
    UPLOAD = "upload"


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


def job_settings(settings: Settings, job: Job) -> Settings:
    """Пороги задачи: у своего ролика лимиты Reels (3 с – 15 мин) и один клип (R10)."""
    if job.kind != JobKind.UPLOAD:
        return settings
    out = settings.model_copy(
        update={
            "min_source_s": REEL_MIN_S,
            "max_source_s": REEL_MAX_S,
            "clip_min_s": REEL_MIN_S,
            "clip_max_s": REEL_MAX_S,
        }
    )
    out._single_clip = True
    return out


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
    # Фича 004: аккаунт и шаблон задачи (None = основной шаблон аккаунта).
    account_key: str = "default"
    template_id: int | None = None
    content_type: ContentType = ContentType.OTHER
    # Фича 005: нарезка по ссылке или свой ролик (data-model.md › Job.kind).
    kind: JobKind = JobKind.LINK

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
    n_clips: int = Field(ge=1, le=MAX_CLIPS)
    mode: JobMode
    llm_model: str | None = None
    candidates: list[MomentCandidate] = Field(min_length=1)

    @model_validator(mode="after")
    def _invariants(self, info: ValidationInfo) -> CandidateList:
        least = _min_clips(_limits(info))
        if self.n_clips < least or len(self.candidates) < least:
            raise ValueError(f"нужно не меньше {least} клипов и кандидатов (FR-007)")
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
    # Фича 005: отрезок задан владельцем, длина проверяется по лимитам Reels (R3).
    edited: bool = False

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
        if self.edited:
            if not REEL_MIN_S - 0.1 <= self.duration_s <= REEL_MAX_S + 0.1:
                raise ValueError(f"длина клипа {self.duration_s:.3f} с вне 3 с–15 мин")
            return self
        # Фактическая длина по ffprobe может отличаться на кадр.
        if not lim.clip_min_s - 0.1 <= self.duration_s <= lim.clip_max_s + 0.1:
            raise ValueError(
                f"длина клипа {self.duration_s:.3f} с вне {lim.clip_min_s:g}–{lim.clip_max_s:g} с"
            )
        return self


class ReportPublication(_Model):
    status: PublicationStatus
    slot_at: UtcDatetime | None = None
    published_at: UtcDatetime | None = None
    permalink: str | None = None
    error: str | None = None


class ReportClip(Clip):
    score: Score
    reason: str = Field(min_length=1)
    text: str = ""
    confidence: Confidence
    # Фича 002 (data-model.md › Clip в отчёте); у отчётов 001 этих полей нет.
    hook: str | None = None
    caption: str | None = None
    text_source: TextSource | None = None
    has_subtitles: bool | None = None
    reel_file: str | None = None
    cover_preview: str | None = None
    publication: ReportPublication | None = None


class ReportSource(_Model):
    url: str
    duration_s: Seconds
    language: Language | None = None


class JobReport(_Model):
    """Содержимое ``report.json`` (contracts/report.schema.json)."""

    job_id: str
    source: ReportSource
    n_clips: int = Field(ge=1, le=MAX_CLIPS)
    mode: JobMode
    llm_model: str | None = None
    clips: list[ReportClip] = Field(min_length=1, max_length=MAX_CLIPS)
    warnings: list[str] = Field(default_factory=list)
    started_at: UtcDatetime
    finished_at: UtcDatetime
    elapsed_s: Seconds

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> JobReport:
        least = _min_clips(_limits(info))
        if self.n_clips < least or len(self.clips) < least:
            raise ValueError(f"в отчёте нужно не меньше {least} клипов")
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


# --- Фича 002: подготовка и публикация (docs/specs/002-instagram-publishing/data-model.md) ---


class TextSource(StrEnum):
    LLM = "llm"
    TEMPLATE = "template"
    OWNER = "owner"


def _check_hook(value: str) -> str:
    value = " ".join(value.split())
    if not value:
        return value  # заголовок необязателен (фича 004, FR-004a)
    if len(value.split()) > HOOK_MAX_WORDS or len(value) > HOOK_MAX_CHARS:
        raise ValueError(f"хук до {HOOK_MAX_WORDS} слов и {HOOK_MAX_CHARS} символов")
    return value


def _check_tags(value: list[str]) -> list[str]:
    for tag in value:
        if not tag or tag.startswith("#") or tag != tag.lower() or not re.fullmatch(r"\w+", tag):
            raise ValueError(f"хэштег «{tag}» должен быть без #, в нижнем регистре, из букв и _")
    if len(set(value)) != len(value):
        raise ValueError("хэштеги не должны повторяться")
    if len(value) > HASHTAGS_MAX:
        raise ValueError(f"не больше {HASHTAGS_MAX} хэштегов")
    return value


Hook = Annotated[str, AfterValidator(_check_hook)]
Hashtags = Annotated[list[str], AfterValidator(_check_tags)]


class CaptionEntry(_Model):
    """Запись ``publish/captions.json``: то, что владелец может править (FR-008)."""

    index: int = Field(ge=1, le=MAX_CLIPS)
    hook: Hook
    text: str = Field(max_length=CAPTION_MAX_CHARS)
    hashtags: Hashtags = Field(default_factory=list)
    source: TextSource = TextSource.TEMPLATE
    edited: bool = False
    # Хэштеги клипа задал владелец; темы от модели в описание не идут (решение 2026-12-01).
    own_tags: bool = False
    # Фича 004: отметка «Публиковать», выбранный кадр обложки, по какому шаблону собрано.
    publish: bool = True
    cover_at_s: float | None = Field(default=None, ge=0)
    template_id: int | None = None
    template_version: int | None = None
    # Фича 005: целевой аккаунт до постановки в очередь (None = основной).
    account_id: int | None = Field(default=None, ge=1)


class Captions(_Model):
    clips: list[CaptionEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> Captions:
        idx = [c.index for c in self.clips]
        if len(set(idx)) != len(idx):
            raise ValueError("номера клипов в captions.json не должны повторяться")
        return self

    def get(self, index: int) -> CaptionEntry | None:
        return next((c for c in self.clips if c.index == index), None)


class PublishAsset(_Model):
    """``publish/clip_NN.json``: готовый к публикации Reel (data-model.md › PublishAsset)."""

    clip_index: int = Field(ge=1, le=MAX_CLIPS)
    clip_file: str
    file: str
    hook: Hook
    caption: str = Field(min_length=1, max_length=CAPTION_MAX_CHARS)
    hashtags: Hashtags = Field(default_factory=list)
    text_source: TextSource
    has_subtitles: bool
    thumb_offset_ms: int = Field(ge=0)
    cover_preview: str
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_s: Seconds
    size_bytes: int = Field(gt=0, le=REEL_MAX_BYTES)
    metadata_check: MetadataCheck
    template_version: int | None = None
    has_still: bool = False  # стоп-кадр обложки в начале (фича 004, R11)
    banners: int = Field(default=0, ge=0)  # сколько баннеров прожжено (фича 005, US6)

    @field_validator("clip_file")
    @classmethod
    def _clip_file(cls, value: str) -> str:
        if not CLIP_FILE_RE.match(value):
            raise ValueError("clip_file должен быть clips/clip_NN_<8 hex>.mp4")
        return value

    @field_validator("file")
    @classmethod
    def _reel_file(cls, value: str) -> str:
        if not REEL_FILE_RE.match(value):
            raise ValueError("файл Reel должен быть publish/reel_NN_<8 hex>.mp4 (FR-018)")
        return value

    @model_validator(mode="after")
    def _check(self) -> PublishAsset:
        if not REEL_MIN_S <= self.duration_s <= REEL_MAX_S:
            raise ValueError(f"длина Reel {self.duration_s:.1f} с вне 3 с–15 мин")
        if self.thumb_offset_ms >= self.duration_s * 1000:
            raise ValueError("кадр обложки должен быть внутри клипа")
        return self


class IgAccountType(StrEnum):
    BUSINESS = "BUSINESS"
    MEDIA_CREATOR = "MEDIA_CREATOR"


class IgAccountStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class IgAccount(_Model):
    """Подключённый аккаунт; сам токен хранится вне базы (research.md R11).

    Фича 005: аккаунтов несколько (таблица ``ig_accounts``), ровно один основной.
    """

    id: int | None = Field(default=None, ge=1)
    is_default: bool = False
    ig_user_id: str = Field(min_length=1)
    username: str = Field(min_length=1)
    account_type: IgAccountType
    token_issued_at: UtcDatetime
    token_expires_at: UtcDatetime
    status: IgAccountStatus = IgAccountStatus.ACTIVE
    last_warned_at: UtcDatetime | None = None
    # Автосторис (#116): к каждому новому Reel аккаунта выкладывается сторис. По умолчанию выкл.
    stories_enabled: bool = False
    # Кросспостинг в Telegram (#109): канал аккаунта; ``tg_linked_at``: что вышло раньше, в канал
    # не уходит.
    tg_chat_id: str | None = None
    tg_chat_title: str | None = None
    tg_linked_at: UtcDatetime | None = None
    # Здоровье (#134): последняя ежесуточная проверка токена запросом к API и её итог.
    token_checked_at: UtcDatetime | None = None
    token_problem: str | None = None
    # YouTube Shorts (#142): канал аккаунта; ``yt_linked_at``: что вышло раньше, на канал не идёт.
    yt_channel_id: str | None = None
    yt_channel_title: str | None = None
    yt_linked_at: UtcDatetime | None = None
    yt_privacy: str = "public"
    yt_category: str = "24"
    yt_problem: str | None = None
    # TikTok (#164): аккаунт TikTok; ``tt_linked_at``: что вышло раньше, в TikTok не идёт.
    # ``tt_mode``: draft (файл приходит в приложение TikTok) или direct (прямая публикация).
    tt_open_id: str | None = None
    tt_display_name: str | None = None
    tt_linked_at: UtcDatetime | None = None
    tt_mode: str = "draft"
    tt_privacy: str = "SELF_ONLY"
    tt_problem: str | None = None

    @model_validator(mode="after")
    def _dates(self) -> IgAccount:
        if self.token_expires_at <= self.token_issued_at:
            raise ValueError("срок токена раньше времени выдачи")
        return self

    @property
    def account_key(self) -> str:
        """Ключ шаблонов и задач аккаунта (фича 004): ``ig:<id>``."""
        return f"ig:{self.ig_user_id}"


class PublicationStatus(StrEnum):
    QUEUED = "queued"
    UPLOADING = "uploading"
    PROCESSING = "processing"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    PAUSED = "paused"
    REMOVED = "removed"


class Publication(_Model):
    """Строка таблицы ``publications`` (data-model.md › Publication)."""

    id: int = Field(ge=1)
    job_id: str
    clip_index: int = Field(ge=1, le=MAX_CLIPS)
    slot_at: UtcDatetime
    status: PublicationStatus = PublicationStatus.QUEUED
    attempts: int = Field(default=0, ge=0, le=MAX_PUBLISH_ATTEMPTS)
    next_attempt_at: UtcDatetime | None = None
    started_at: UtcDatetime | None = None
    container_id: str | None = None
    media_id: str | None = None
    permalink: str | None = None
    published_at: UtcDatetime | None = None
    caught_up: bool = False
    error: str | None = None
    # Фича 005: целевой аккаунт (None = основной) и точное время владельца.
    account_id: int | None = Field(default=None, ge=1)
    fixed: bool = False
    queued_at: UtcDatetime = Field(default_factory=utcnow)
    updated_at: UtcDatetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _check(self) -> Publication:
        if self.status == PublicationStatus.PUBLISHED and not (self.media_id and self.published_at):
            raise ValueError("у опубликованного Reel должны быть media_id и published_at")
        if self.error is not None and "\n" in self.error.strip():
            raise ValueError("ошибка публикации пишется одной фразой")
        return self


class StoryStatus(StrEnum):
    QUEUED = "queued"
    UPLOADING = "uploading"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    SKIPPED = "skipped"


class Story(_Model):
    """Строка таблицы ``stories``: автосторис к опубликованному Reel (#116)."""

    id: int = Field(ge=1)
    publication_id: int = Field(ge=1)
    account_id: int | None = Field(default=None, ge=1)
    due_at: UtcDatetime
    status: StoryStatus = StoryStatus.QUEUED
    attempts: int = Field(default=0, ge=0)
    next_attempt_at: UtcDatetime | None = None
    container_id: str | None = None
    media_id: str | None = None
    published_at: UtcDatetime | None = None
    error: str | None = None
    updated_at: UtcDatetime = Field(default_factory=utcnow)


class PostKind(StrEnum):
    """Что публикуется отдельным постом (B3): карусель или фото-сторис."""

    CAROUSEL = "carousel"
    PHOTO_STORY = "photo_story"


class PostStatus(StrEnum):
    QUEUED = "queued"
    UPLOADING = "uploading"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"


class PostItem(_Model):
    """Пункт поста: фото или видео. ``file`` лежит в папке поста."""

    id: int = Field(ge=1)
    post_id: int = Field(ge=1)
    position: int = Field(ge=0)
    file: str
    kind: Literal["photo", "video"]
    duration: float | None = None
    container_id: str | None = None


class Post(_Model):
    """Строка таблицы ``posts``: карусель или фото-сторис аккаунта (этап 3, B3)."""

    id: int = Field(ge=1)
    account_id: int | None = Field(default=None, ge=1)
    kind: PostKind
    caption: str = ""
    status: PostStatus = PostStatus.QUEUED
    slot_at: UtcDatetime
    container_id: str | None = None
    media_id: str | None = None
    permalink: str | None = None
    attempts: int = Field(default=0, ge=0)
    error: str | None = None
    created_at: UtcDatetime = Field(default_factory=utcnow)
    published_at: UtcDatetime | None = None
    updated_at: UtcDatetime = Field(default_factory=utcnow)
    items: list[PostItem] = Field(default_factory=list)


class TgStatus(StrEnum):
    """Статус отправки Reel в Telegram; строки нет, если канала у аккаунта не было."""

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


class TgPost(_Model):
    """Строка таблицы ``tg_posts``: отправка опубликованного Reel в канал (#109)."""

    id: int = Field(ge=1)
    publication_id: int = Field(ge=1)
    chat_id: str
    status: TgStatus = TgStatus.PENDING
    message_id: int | None = None
    sent_at: UtcDatetime | None = None
    error: str | None = None
    updated_at: UtcDatetime = Field(default_factory=utcnow)


class YtStatus(StrEnum):
    """Статус отправки Reel на YouTube; строки нет, если канала у аккаунта не было."""

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


class YtPost(_Model):
    """Строка таблицы ``yt_posts``: отправка опубликованного Reel на канал как Short (#143)."""

    id: int = Field(ge=1)
    publication_id: int = Field(ge=1)
    channel_id: str
    status: YtStatus = YtStatus.PENDING
    video_id: str | None = None
    sent_at: UtcDatetime | None = None
    error: str | None = None
    attempts: int = 0
    updated_at: UtcDatetime = Field(default_factory=utcnow)


class TtStatus(StrEnum):
    """Статус отправки Reel в TikTok; строки нет, если аккаунта TikTok не было."""

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


class TtPost(_Model):
    """Строка таблицы ``tt_posts``: отправка опубликованного Reel в TikTok (#164)."""

    id: int = Field(ge=1)
    publication_id: int = Field(ge=1)
    open_id: str
    mode: str = "draft"
    status: TtStatus = TtStatus.PENDING
    publish_id: str | None = None
    sent_at: UtcDatetime | None = None
    error: str | None = None
    attempts: int = 0
    updated_at: UtcDatetime = Field(default_factory=utcnow)


ReportClip.model_rebuild()
JobReport.model_rebuild()


# --- Фича 004: шаблоны публикаций (docs/specs/004-publication-templates/data-model.md) ---

DEFAULT_ACCOUNT = "default"
TEMPLATE_NAME_MAX = 60
HOOK_FORMULA_MAX = 40
COLOR_RE = r"^#[0-9A-Fa-f]{6}$"


class CoverSize(StrEnum):
    S = "S"
    M = "M"
    L = "L"
    XL = "XL"


class Backdrop(StrEnum):
    NONE = "none"
    BOX = "box"
    OUTLINE = "outline"


class HookPosition(StrEnum):
    TOP = "top"
    CENTER = "center"
    ABOVE_SUBS = "above_subs"


class CoverStyle(_Model):
    """Оформление заголовка и момент кадра обложки (data-model.md › CoverStyle)."""

    text_color: str = Field(default="#FFFFFF", pattern=COLOR_RE)
    size: CoverSize = CoverSize.L
    backdrop: Backdrop = Backdrop.BOX
    backdrop_color: str = Field(default="#000000", pattern=COLOR_RE)
    backdrop_opacity: int = Field(default=60, ge=0, le=100)
    position: HookPosition = HookPosition.TOP
    uppercase: bool = False
    duration_s: float = Field(default=2.0, ge=1.0, le=5.0)
    cover_at: float = Field(default=0.5, ge=0.1, le=0.9)

    @property
    def thumb_offset_ms(self) -> int:
        return round(self.duration_s * self.cover_at * 1000)


MAX_BANNERS_PER_REEL = 5


class SubStyle(_Model):
    """Оформление субтитров аккаунта (A5, #145). Значения по умолчанию = прежний вид."""

    text_color: str = Field(default="#FFFFFF", pattern=COLOR_RE)
    outline_color: str = Field(default="#000000", pattern=COLOR_RE)
    size: int = Field(default=78, ge=48, le=120)
    margin_v: int = Field(default=640, ge=200, le=1000)


class TemplateBody(_Model):
    """Тело шаблона: то, что задаёт вид публикации (без id и служебных полей)."""

    caption_formula: str = Field(default="{text}\n\n{hashtags}", max_length=CAPTION_MAX_CHARS)
    hashtags: Hashtags = Field(default_factory=list)
    hook_formula: str = Field(default="{hook}", max_length=HOOK_FORMULA_MAX * 2)
    cover: CoverStyle = Field(default_factory=CoverStyle)
    subs: SubStyle = Field(default_factory=SubStyle)
    banners: list[BannerPlacement] = Field(default_factory=list, max_length=MAX_BANNERS_PER_REEL)


class PublicationTemplate(TemplateBody):
    """Шаблон публикации аккаунта (data-model.md › PublicationTemplate)."""

    id: int | None = None
    account_key: str = DEFAULT_ACCOUNT
    name: str = Field(min_length=1, max_length=TEMPLATE_NAME_MAX)
    version: int = Field(default=1, ge=1)
    is_default: bool = False
    created_at: UtcDatetime = Field(default_factory=utcnow)
    updated_at: UtcDatetime = Field(default_factory=utcnow)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("название шаблона не может быть пустым")
        return value

    def body(self) -> TemplateBody:
        return TemplateBody.model_validate(self.model_dump(include=set(TemplateBody.model_fields)))


class TemplateSnapshot(TemplateBody):
    """``publish/template.json``: снимок шаблона, по которому собирается задача (R4)."""

    template_id: int | None = None
    version: int = Field(default=1, ge=1)
    account_key: str = DEFAULT_ACCOUNT
    name: str = "Стандартный"
    applied_at: UtcDatetime = Field(default_factory=utcnow)


# --- фильмы (фича 004, US8, research.md R12) --------------------------------------------


class FilmInfo(_Model):
    """Подтверждённый фильм задачи (``publish/film.json``)."""

    source: Literal["tmdb", "manual"]
    tmdb_id: int | None = None
    title: str = Field(min_length=1, max_length=120)
    original_title: str | None = None
    year: int | None = Field(default=None, ge=1888, le=2100)
    genres: list[str] = Field(default_factory=list, max_length=3)
    overview: str = Field(default="", max_length=1000)  # описание фильма для {plot}
    poster: int | None = None  # выбранный постер (PosterOption.k) для всех Reels задачи

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Название фильма не может быть пустым")
        return value

    @field_validator("genres")
    @classmethod
    def _genres(cls, value: list[str]) -> list[str]:
        return [g.strip() for g in value if g.strip()][:3]

    @field_validator("overview", mode="before")
    @classmethod
    def _overview(cls, value: object) -> str:
        return " ".join(str(value or "").split())[:1000]

    @property
    def genre_line(self) -> str:
        """«Криминал, боевик» для {genre} в описании."""
        text = ", ".join(g.lower() for g in self.genres)
        return text[:1].upper() + text[1:]

    @property
    def meta_line(self) -> str:
        """«Жанр / Жанр · Год» для обложки."""
        parts = []
        if self.genres:
            parts.append(" / ".join(g.capitalize() for g in self.genres[:2]))
        if self.year:
            parts.append(str(self.year))
        return " · ".join(parts)


class PosterOption(_Model):
    k: int = Field(ge=0)
    file: str  # путь относительно папки задачи
    source: Literal["tmdb", "own"]
    width: int = 0
    height: int = 0
    vote: float = 0.0


# --- Фича 005: правки Reel, баннеры, слоты расписания (docs/specs/005-.../data-model.md) ---

BANNER_NAME_MAX = 60
BANNER_TEXT_MAX = 80
BANNER_IMAGE_MAX_BYTES = 5 * 1024 * 1024
BANNER_IMAGE_MAX_SIDE = 4096
MAX_SCHEDULE_SLOTS = 20
BANNER_IMAGE_RE = r"^banners/[0-9a-f]{64}\.png$"  # только копии в data_dir/banners (R6)
_HHMM_RE = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


class BannerKind(StrEnum):
    IMAGE = "image"
    TEXT = "text"


class BannerSize(StrEnum):
    S = "S"
    M = "M"
    L = "L"


class BannerStyle(_Model):
    text_color: str = Field(default="#FFFFFF", pattern=COLOR_RE)
    backdrop_color: str = Field(default="#000000", pattern=COLOR_RE)
    backdrop_opacity: int = Field(default=60, ge=0, le=100)
    size: BannerSize = BannerSize.M


class Banner(_Model):
    """Баннер в библиотеке (data-model.md › Banner)."""

    id: int | None = Field(default=None, ge=1)
    name: str = Field(min_length=1, max_length=BANNER_NAME_MAX)
    kind: BannerKind
    image: str | None = Field(default=None, pattern=BANNER_IMAGE_RE)  # относительно data_dir
    text: str | None = Field(default=None, min_length=1, max_length=BANNER_TEXT_MAX)
    style: BannerStyle = Field(default_factory=BannerStyle)
    created_at: UtcDatetime = Field(default_factory=utcnow)

    @field_validator("name", "text")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return " ".join(value.split()) if value is not None else None

    @model_validator(mode="after")
    def _kind(self) -> Banner:
        if self.kind == BannerKind.IMAGE and not self.image:
            raise ValueError("у баннера-картинки нужен файл")
        if self.kind == BannerKind.TEXT and not self.text:
            raise ValueError("у текстового баннера нужен текст")
        return self


class BannerPlacement(_Model):
    """Баннер на конкретном Reel: копия параметров и место (data-model.md › BannerPlacement)."""

    banner_id: int | None = Field(default=None, ge=1)
    kind: BannerKind
    image: str | None = Field(default=None, pattern=BANNER_IMAGE_RE)
    text: str | None = Field(default=None, min_length=1, max_length=BANNER_TEXT_MAX)
    style: BannerStyle = Field(default_factory=BannerStyle)
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.85, ge=0, le=1)
    width: float = Field(default=0.4, ge=0.05, le=1)
    start_s: float | None = Field(default=None, ge=0)
    end_s: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check(self) -> BannerPlacement:
        if self.kind == BannerKind.IMAGE and not self.image:
            raise ValueError("у баннера-картинки нужен файл")
        if self.kind == BannerKind.TEXT and not self.text:
            raise ValueError("у текстового баннера нужен текст")
        if (self.start_s is None) != (self.end_s is None):
            raise ValueError("отрезок баннера задаётся началом и концом вместе")
        if self.start_s is not None and self.end_s is not None and self.end_s <= self.start_s:
            raise ValueError("конец показа баннера раньше начала")
        return self


# TemplateBody ссылается на BannerPlacement, объявленный ниже.
for _m in (TemplateBody, PublicationTemplate, TemplateSnapshot):
    _m.model_rebuild()


class ClipEdit(_Model):
    """``publish/edits/clip_NN.json``: правка Reel владельцем (data-model.md › ClipEdit)."""

    index: int = Field(ge=1, le=MAX_CLIPS)
    start_s: Seconds
    end_s: Seconds
    snap: bool = True
    banners: list[BannerPlacement] = Field(default_factory=list, max_length=MAX_BANNERS_PER_REEL)
    updated_at: UtcDatetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _check(self) -> ClipEdit:
        length = self.end_s - self.start_s
        if not REEL_MIN_S <= length <= REEL_MAX_S:
            raise ValueError(f"длина Reel {length:.1f} с вне 3 с–15 мин")
        return self

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


class SlotKind(StrEnum):
    DAILY = "daily"
    WEEKDAYS = "weekdays"
    MONTHDAYS = "monthdays"


class ScheduleSlot(_Model):
    """Слот расписания: время и правило дней (data-model.md › ScheduleSlot)."""

    time: str = Field(pattern=_HHMM_RE)
    kind: SlotKind = SlotKind.DAILY
    days: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def _days(self) -> ScheduleSlot:
        if self.kind == SlotKind.DAILY:
            if self.days:
                raise ValueError("у слота «каждый день» дни не задаются")
            return self
        top = 7 if self.kind == SlotKind.WEEKDAYS else 31
        if not self.days or any(not 1 <= d <= top for d in self.days):
            raise ValueError(f"дни слота: от 1 до {top}, хотя бы один")
        self.__dict__["days"] = sorted(set(self.days))
        return self
