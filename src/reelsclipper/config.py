"""Настройки ReelsClipper: переменные ``REELSCLIPPER_*`` и файл ``.env``.

Значения по умолчанию из contracts/cli.md (раздел «Конфигурация»). Пороги длительности
вынесены сюда, чтобы тесты могли ставить маленькие значения (research.md R11).
"""

from __future__ import annotations

import re
from datetime import time
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from platformdirs import user_data_dir, user_videos_dir
from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

APP_NAME = "ReelsClipper"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_PUBLISH_TIMES = 3
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_TAG_RE = re.compile(r"[^\w]+", re.UNICODE)


class ConfigError(ValueError):
    """Неверная настройка, текст понятен владельцу."""


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


def normalize_hashtag(raw: str) -> str:
    """``#Reels Подкаст`` → ``reels_подкаст``: нижний регистр, буквы, цифры и ``_``."""
    tag = _TAG_RE.sub("_", raw.strip().lstrip("#").lower()).strip("_")
    return tag


def _local_timezone_name() -> str:
    """Системный часовой пояс по ``/etc/localtime`` (macOS, Linux) или ``TZ``.

    На Windows имени IANA нет: там нужно задать ``REELSCLIPPER_TIMEZONE``.
    """
    import os

    if os.environ.get("TZ"):
        return os.environ["TZ"]
    link = Path("/etc/localtime")
    if link.is_symlink():
        target = str(link.resolve())
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    return "UTC"


def _default_jobs_dir() -> Path:
    return Path(user_videos_dir()) / APP_NAME


def _default_data_dir() -> Path:
    return Path(user_data_dir("reelsclipper", appauthor=False))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="REELSCLIPPER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    jobs_dir: Path = Field(default_factory=_default_jobs_dir)
    data_dir: Path = Field(default_factory=_default_data_dir)
    whisper_model: str = "small"
    whisper_device: Literal["cpu", "cuda", "auto"] = "auto"
    llm_model: str | None = "qwen2.5:3b"
    ollama_host: str = "http://127.0.0.1:11434"
    notify: bool = True

    # Пороги (секунды). FR-003: исходник 5 мин – 3 ч; FR-008: клип 30–60 с.
    min_source_s: float = 300.0
    max_source_s: float = 10_800.0
    clip_min_s: float = 30.0
    clip_max_s: float = 60.0

    # Публикация (фича 002, data-model.md › Schedule).
    publish_times: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["18:00"])
    # Фича 005 (R8): слоты «время + каждый день / дни недели / числа месяца», JSON-список.
    # Пусто = слоты «каждый день» из publish_times. Часовой пояс только с ПК (R9):
    # timezone остаётся переопределением для тестов и CI, окно его не пишет.
    schedule: str = ""
    timezone: str = Field(default_factory=_local_timezone_name)
    catchup_gap_min: int = Field(default=60, ge=15)
    auto_queue: bool = False
    # Автосторис (#116): через сколько минут после Reel выходит сторис (0 = сразу вместе с
    # Reel) и максимум секунд видео в сторис (лимит API 60; длиннее Reel обрезается).
    story_delay_min: int = Field(default=0, ge=0, le=1440)
    story_max_s: int = Field(default=60, ge=3, le=60)
    # Карусели (B3): сколько каруселей в день на аккаунт (Reels это не касается).
    carousels_per_day: int = Field(default=1, ge=1, le=10)
    hashtags: Annotated[list[str], NoDecode] = Field(default_factory=list)
    ig_api_version: str = Field(default="v23.0", pattern=r"^v\d+\.\d+$")
    ig_access_token: SecretStr | None = None
    # Ключ TMDB для постеров фильмов (фича 004); обычно лежит в keyring, не здесь.
    tmdb_token: SecretStr | None = None
    # Токен бота Telegram для кросспостинга (#109); обычно лежит в keyring, не здесь.
    tg_bot_token: SecretStr | None = None
    # YouTube Shorts (#142): ключи приложения Google и токен обновления; обычно в keyring.
    yt_client_id: str | None = None
    yt_client_secret: SecretStr | None = None
    yt_refresh_token: SecretStr | None = None
    # TikTok (#164): ключи приложения и токен обновления; обычно в keyring.
    tt_client_key: str | None = None
    tt_client_secret: SecretStr | None = None
    tt_refresh_token: SecretStr | None = None
    tt_port: int = Field(default=8421, ge=1024, le=65535)
    # Пресет x264 при вшивании субтитров: medium по умолчанию, быстрее = крупнее файл.
    reel_preset: Literal["ultrafast", "veryfast", "faster", "fast", "medium", "slow"] = "medium"

    @field_validator("llm_model", mode="before")
    @classmethod
    def _empty_llm_means_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("publish_times", mode="before")
    @classmethod
    def _parse_times(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("publish_times")
    @classmethod
    def _valid_times(cls, value: list[str]) -> list[str]:
        if not 1 <= len(value) <= MAX_PUBLISH_TIMES:
            raise ValueError(
                f"REELSCLIPPER_PUBLISH_TIMES: нужно от 1 до {MAX_PUBLISH_TIMES} времён, "
                f"получено {len(value)}"
            )
        normalized = []
        for item in value:
            m = _TIME_RE.match(item.strip())
            if not m:
                raise ValueError(
                    f"REELSCLIPPER_PUBLISH_TIMES: неверное время «{item}», нужно ЧЧ:ММ"
                )
            normalized.append(f"{int(m.group(1)):02d}:{m.group(2)}")
        if len(set(normalized)) != len(normalized):
            raise ValueError("REELSCLIPPER_PUBLISH_TIMES: времена не должны повторяться")
        return sorted(normalized)

    @field_validator("schedule")
    @classmethod
    def _valid_schedule(cls, value: str) -> str:
        if value.strip():
            _schedule_slots(value)
        return value.strip()

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"REELSCLIPPER_TIMEZONE: неизвестный часовой пояс «{value}»") from exc
        return value

    @field_validator("hashtags", mode="before")
    @classmethod
    def _parse_hashtags(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("hashtags")
    @classmethod
    def _normalize_hashtags(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            tag = normalize_hashtag(raw)
            if tag and tag not in out:
                out.append(tag)
        return out

    @field_validator(
        "ig_access_token",
        "tmdb_token",
        "tg_bot_token",
        "yt_client_secret",
        "yt_refresh_token",
        "tt_client_secret",
        "tt_refresh_token",
        mode="before",
    )
    @classmethod
    def _empty_token_means_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ollama_host")
    @classmethod
    def _ollama_must_be_local(cls, value: str) -> str:
        raw = value.strip()
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        if parsed.hostname not in LOCAL_HOSTS:
            raise ValueError(
                f"REELSCLIPPER_OLLAMA_HOST должен быть локальным адресом "
                f"(127.0.0.1, localhost, ::1), получено: {value}. "
                "Текст ролика не должен уходить с ПК."
            )
        return raw

    @model_validator(mode="after")
    def _thresholds_consistent(self) -> Self:
        if not 0 < self.min_source_s < self.max_source_s:
            raise ValueError("Нужно 0 < min_source_s < max_source_s")
        if not 0 < self.clip_min_s <= self.clip_max_s:
            raise ValueError("Нужно 0 < clip_min_s ≤ clip_max_s")
        return self

    # Фича 005 (R10): настройки задачи «свой ролик» (models.job_settings), не из окружения.
    _single_clip: bool = PrivateAttr(default=False)

    @property
    def single_clip(self) -> bool:
        """Задача даёт один Reel: лимит 5–10 клипов не действует (конституция III)."""
        return self._single_clip

    @property
    def db_path(self) -> Path:
        return self.data_dir / "reelsclipper.db"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def slot_times(self) -> list[time]:
        return [time.fromisoformat(t) for t in self.publish_times]

    @property
    def slot_rules(self) -> list[Any]:
        """Слоты расписания (``ScheduleSlot``): из ``schedule`` или ежедневные из времён."""
        if self.schedule:
            return _schedule_slots(self.schedule)
        from reelsclipper.models import ScheduleSlot

        return [ScheduleSlot(time=t) for t in self.publish_times]

    @property
    def publish_lock(self) -> Path:
        return self.data_dir / "publish.lock"

    @property
    def publish_log(self) -> Path:
        return self.data_dir / "publish.log"


def _schedule_slots(raw: str) -> list[Any]:
    import json

    from reelsclipper.models import MAX_SCHEDULE_SLOTS, ScheduleSlot

    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("нужен список слотов")
        slots = [ScheduleSlot.model_validate(item) for item in data]
    except ValueError as exc:
        first = str(exc).splitlines()[0]
        raise ValueError(f"REELSCLIPPER_SCHEDULE: {first}") from None
    if not 1 <= len(slots) <= MAX_SCHEDULE_SLOTS:
        raise ValueError(f"REELSCLIPPER_SCHEDULE: нужно от 1 до {MAX_SCHEDULE_SLOTS} слотов")
    return slots


def load_settings(**overrides: object) -> Settings:
    """Читает настройки; переопределения (например, ``jobs_dir`` из CLI) важнее окружения."""
    clean = {k: v for k, v in overrides.items() if v is not None}
    return Settings(**clean)  # type: ignore[arg-type]
