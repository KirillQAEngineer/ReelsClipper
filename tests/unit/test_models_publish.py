"""Модели фичи 002 (docs/specs/002-instagram-publishing/data-model.md)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from reelsclipper.models import (
    CaptionEntry,
    Captions,
    IgAccount,
    MetadataCheck,
    Publication,
    PublicationStatus,
    PublishAsset,
    ReportClip,
    TextSource,
)

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
FP = "a" * 64


def _asset(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "clip_index": 2,
        "clip_file": "clips/clip_02_0a1b2c3d.mp4",
        "file": "publish/reel_02_9f8e7d6c.mp4",
        "hook": "Почему все бросают спорт",
        "caption": "Главная ошибка новичков. #спорт #мотивация",
        "hashtags": ["спорт", "мотивация"],
        "text_source": "llm",
        "has_subtitles": True,
        "thumb_offset_ms": 1000,
        "cover_preview": "publish/cover_02.jpg",
        "fingerprint": FP,
        "duration_s": 42.5,
        "size_bytes": 20_000_000,
        "metadata_check": MetadataCheck(passed=True, tools=["ffprobe"]),
    }
    return base | kw


def test_publish_asset_valid() -> None:
    a = PublishAsset.model_validate(_asset())
    assert a.text_source is TextSource.LLM


@pytest.mark.parametrize(
    "override",
    [
        {"hook": "раз два три четыре пять шесть семь"},
        {"hook": "x" * 41},
        {"caption": ""},
        {"caption": "a" * 2201},
        {"hashtags": ["#спорт"]},
        {"hashtags": ["Спорт"]},
        {"hashtags": ["спорт", "спорт"]},
        {"hashtags": [f"t{i}" for i in range(31)]},
        {"text_source": "gpt"},
        {"thumb_offset_ms": 42_500},
        {"thumb_offset_ms": -1},
        {"duration_s": 2.0},
        {"duration_s": 901.0},
        {"size_bytes": 300 * 1024 * 1024 + 1},
        {"file": "publish/Секретное название.mp4"},
        {"clip_file": "clips/x.mp4"},
        {"fingerprint": "xyz"},
    ],
)
def test_publish_asset_constraints(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PublishAsset.model_validate(_asset(**override))


def test_empty_hook_allowed() -> None:
    """Фича 004, FR-004a: заголовок необязателен, пробелы схлопываются в пустую строку."""
    assert PublishAsset.model_validate(_asset(hook="   ")).hook == ""
    assert CaptionEntry(index=1, hook="", text="Текст").hook == ""


def test_captions_unique_index_and_get() -> None:
    entry = CaptionEntry(index=1, hook="Хук", text="Текст")
    caps = Captions(clips=[entry])
    assert caps.get(1) == entry
    assert caps.get(2) is None
    assert entry.source is TextSource.TEMPLATE
    assert entry.edited is False
    with pytest.raises(ValidationError):
        Captions(clips=[entry, entry])


def test_ig_account() -> None:
    acc = IgAccount(
        ig_user_id="1784",
        username="kirill",
        account_type="MEDIA_CREATOR",
        token_issued_at=NOW,
        token_expires_at=NOW + timedelta(days=60),
    )
    assert acc.status == "active"
    with pytest.raises(ValidationError):
        IgAccount.model_validate(acc.model_dump() | {"account_type": "PERSONAL"})
    with pytest.raises(ValidationError):
        IgAccount.model_validate(acc.model_dump() | {"token_expires_at": NOW})


def _pub(**kw: Any) -> dict[str, Any]:
    return {"id": 1, "job_id": "20261130-065810-692a89", "clip_index": 1, "slot_at": NOW} | kw


def test_publication_defaults_and_limits() -> None:
    p = Publication.model_validate(_pub())
    assert p.status is PublicationStatus.QUEUED
    assert p.attempts == 0
    with pytest.raises(ValidationError):
        Publication.model_validate(_pub(attempts=4))
    with pytest.raises(ValidationError):
        Publication.model_validate(_pub(clip_index=0))


def test_published_requires_media() -> None:
    with pytest.raises(ValidationError):
        Publication.model_validate(_pub(status="published"))
    p = Publication.model_validate(_pub(status="published", media_id="179", published_at=NOW))
    assert p.media_id == "179"


def test_report_clip_accepts_old_and_new_shape() -> None:
    fields = ReportClip.model_fields
    for name in ("hook", "caption", "text_source", "reel_file", "publication"):
        assert fields[name].default is None
