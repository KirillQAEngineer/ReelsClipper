"""Настройки ReelsClipper: переменные ``REELSCLIPPER_*`` и файл ``.env``.

Значения по умолчанию из contracts/cli.md (раздел «Конфигурация»). Пороги длительности
вынесены сюда, чтобы тесты могли ставить маленькие значения (research.md R11).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlparse

from platformdirs import user_data_dir, user_videos_dir
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_NAME = "ReelsClipper"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ConfigError(ValueError):
    """Неверная настройка, текст понятен владельцу."""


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

    @field_validator("llm_model", mode="before")
    @classmethod
    def _empty_llm_means_none(cls, value: object) -> object:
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

    @property
    def db_path(self) -> Path:
        return self.data_dir / "reelsclipper.db"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"


def load_settings(**overrides: object) -> Settings:
    """Читает настройки; переопределения (например, ``jobs_dir`` из CLI) важнее окружения."""
    clean = {k: v for k, v in overrides.items() if v is not None}
    return Settings(**clean)  # type: ignore[arg-type]
