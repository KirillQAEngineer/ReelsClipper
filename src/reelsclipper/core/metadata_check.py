"""Сверка метаданных клипа с исходником (FR-016, FR-017, FR-019, research.md R8).

Работает с уже прочитанными данными: JSON ffprobe, ``info.json`` yt-dlp, JSON exiftool и
байты файла клипа (кусками), поэтому тестируется без ffmpeg.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from reelsclipper.models import MetadataCheck

NEUTRAL_VALUES = frozenset(
    {
        "und",
        "eng",
        "rus",
        "VideoHandler",
        "SoundHandler",
        "isom",
        "mp42",
        "avc1",
        "iso2",
        "mp41",
        "isomiso2avc1mp41",
        "512",
        "0",
        "1",
    }
)
# Служебные теги, значения которых пишет сам ffmpeg и которые не несут данных исходника.
NEUTRAL_KEYS = frozenset(
    {
        "encoder",
        "major_brand",
        "minor_version",
        "compatible_brands",
        "language",
        "handler_name",
        "vendor_id",
    }
)
DEVICE_KEYS = ("location", "com.apple.quicktime.", "make", "model", "gps")
INFO_FIELDS = ("title", "id", "uploader", "channel", "webpage_url", "uploader_id", "channel_id")
MIN_TAG_LEN = 3
MIN_BYTES_LEN = 4


@dataclass(frozen=True)
class ProbeTags:
    """Теги и признаки файла из ffprobe ``-show_format -show_streams -show_chapters``."""

    tags: dict[str, str]
    chapters: int
    attached_pic: bool
    creation_time: str | None

    @classmethod
    def from_ffprobe(cls, probe: Mapping[str, Any]) -> ProbeTags:
        tags: dict[str, str] = {}
        fmt_tags = (probe.get("format") or {}).get("tags") or {}
        for k, v in fmt_tags.items():
            tags[f"format:{k}"] = str(v)
        attached = False
        for i, stream in enumerate(probe.get("streams") or []):
            for k, v in (stream.get("tags") or {}).items():
                tags[f"stream{i}:{k}"] = str(v)
            if (stream.get("disposition") or {}).get("attached_pic"):
                attached = True
        chapters = probe.get("chapters") or []
        for i, ch in enumerate(chapters):
            for k, v in (ch.get("tags") or {}).items():
                tags[f"chapter{i}:{k}"] = str(v)
        creation = fmt_tags.get("creation_time")
        return cls(tags, len(chapters), attached, str(creation) if creation else None)


def _key_name(key: str) -> str:
    return key.split(":", 1)[-1].split("-", 1)[0].lower()


def sensitive_values(source: ProbeTags, info: Mapping[str, Any]) -> dict[str, str]:
    """Значения исходника, которые не должны встретиться в клипе: ``{значение: имя поля}``."""
    values: dict[str, str] = {}
    for key, value in source.tags.items():
        name = _key_name(key)
        if name in NEUTRAL_KEYS or name == "creation_time":
            continue
        v = value.strip()
        if len(v) >= MIN_TAG_LEN and v not in NEUTRAL_VALUES:
            values.setdefault(v, name)
    for name in INFO_FIELDS:
        raw = info.get(name)
        if isinstance(raw, str) and len(raw.strip()) >= MIN_TAG_LEN:
            values.setdefault(raw.strip(), name)
    return values


def byte_needles(
    info: Mapping[str, Any], extra: Mapping[str, str] | None = None
) -> dict[bytes, str]:
    """Строки из ``info.json`` и теги исходника ``{значение: имя}`` в UTF-8 и UTF-16."""
    needles: dict[bytes, str] = {}
    pairs = [(info.get(f), f) for f in INFO_FIELDS] + list((extra or {}).items())
    for value, name in pairs:
        if not isinstance(value, str) or len(value.strip()) < MIN_BYTES_LEN:
            continue
        v = value.strip()
        for enc in ("utf-8", "utf-16-le", "utf-16-be"):
            needles.setdefault(v.encode(enc), name)
    return needles


def find_in_chunks(chunks: Iterable[bytes], needles: Mapping[bytes, str]) -> set[str]:
    """Поиск строк в потоке байтов с учётом разрыва строки между кусками."""
    found: set[str] = set()
    if not needles:
        return found
    overlap = max(len(n) for n in needles) - 1
    tail = b""
    for chunk in chunks:
        data = tail + chunk
        for needle, name in needles.items():
            if name not in found and needle in data:
                found.add(name)
        tail = data[-overlap:] if overlap > 0 else b""
    return found


@dataclass
class ClipFacts:
    probe: ProbeTags
    uid: str
    creation_time: str
    found_in_bytes: set[str] = field(default_factory=set)
    exiftool: Mapping[str, Any] | None = None


def check_clip(
    source: ProbeTags,
    info: Mapping[str, Any],
    clip: ClipFacts,
    others: Iterable[tuple[str, str]] = (),
) -> MetadataCheck:
    """Проверка одного клипа. ``others``: ``(creation_time, uid)`` уже готовых клипов."""
    leaked: list[str] = []
    secrets = sensitive_values(source, info)
    clip_values = {k: v.strip() for k, v in clip.probe.tags.items()}
    for key, value in clip_values.items():
        name = _key_name(key)
        if any(name.startswith(d) or d in key.lower() for d in DEVICE_KEYS):
            leaked.append(f"тег: {name}")
            continue
        for secret, field_name in secrets.items():
            if secret == value or (len(secret) >= MIN_BYTES_LEN and secret in value):
                leaked.append(f"тег: {field_name}")
                break
    if clip.probe.chapters:
        leaked.append("главы")
    if clip.probe.attached_pic:
        leaked.append("обложка")
    if clip.probe.creation_time is None:
        leaked.append("creation_time: нет нового значения")
    elif source.creation_time and clip.probe.creation_time == source.creation_time:
        leaked.append("creation_time")
    other_times = {t for t, _ in others}
    other_uids = {u for _, u in others}
    if clip.creation_time in other_times:
        leaked.append("creation_time: повтор")
    if clip.uid in other_uids:
        leaked.append("uid: повтор")
    leaked.extend(f"байты: {name}" for name in sorted(clip.found_in_bytes))

    tools = ["ffprobe", "bytes"]
    if clip.exiftool is not None:
        tools.append("exiftool")
        for key, value in clip.exiftool.items():
            low = key.lower()
            if "gps" in low or low.endswith(("make", "model")):
                leaked.append(f"exiftool: {key}")
                continue
            if isinstance(value, str):
                for secret, field_name in secrets.items():
                    if len(secret) >= MIN_BYTES_LEN and secret in value:
                        leaked.append(f"exiftool: {field_name}")
                        break

    unique = list(dict.fromkeys(leaked))
    return MetadataCheck(passed=not unique, leaked_fields=unique, tools=tools)
