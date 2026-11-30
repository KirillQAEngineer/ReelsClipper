"""Требования Instagram к Reels, проверяемые до загрузки (research.md R10, FR-020)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from reelsclipper.core.caption import caption_problems
from reelsclipper.models import REEL_MAX_BYTES, REEL_MAX_S, REEL_MIN_S

MAX_WIDTH = 1920
FPS_RANGE = (23.0, 60.0)
VIDEO_CODECS = frozenset({"h264", "hevc"})
AUDIO_CODECS = frozenset({"aac"})


def _fps(rate: str | None) -> float:
    if not rate or "/" not in rate:
        return float(rate or 0)
    num, den = rate.split("/", 1)
    return float(num) / float(den) if float(den) else 0.0


def reel_problems(probe: Mapping[str, Any], size_bytes: int) -> list[str]:
    """Нарушения требований к файлу по JSON ffprobe; пусто, если файл подходит."""
    problems: list[str] = []
    fmt = probe.get("format", {})
    streams = probe.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if "mp4" not in str(fmt.get("format_name", "")) and "mov" not in str(
        fmt.get("format_name", "")
    ):
        problems.append("нужен файл MP4 или MOV")
    duration = float(fmt.get("duration") or 0)
    if not REEL_MIN_S <= duration <= REEL_MAX_S:
        problems.append(f"длина {duration:.1f} с, а нужно от 3 с до 15 мин")
    if size_bytes > REEL_MAX_BYTES:
        problems.append(f"файл {size_bytes / 1e6:.0f} МБ, а можно до 300 МБ")
    if video is None:
        problems.append("в файле нет видео")
    else:
        if video.get("codec_name") not in VIDEO_CODECS:
            problems.append(f"видеокодек {video.get('codec_name')}, нужен H.264 или HEVC")
        if int(video.get("width") or 0) > MAX_WIDTH:
            problems.append(f"ширина {video.get('width')} px, можно до {MAX_WIDTH}")
        fps = _fps(video.get("avg_frame_rate") or video.get("r_frame_rate"))
        if not FPS_RANGE[0] - 0.5 <= fps <= FPS_RANGE[1] + 0.5:
            problems.append(f"частота кадров {fps:.0f}, нужно 23–60")
    if audio is not None and audio.get("codec_name") not in AUDIO_CODECS:
        problems.append(f"аудиокодек {audio.get('codec_name')}, нужен AAC")
    return problems


def publish_problems(probe: Mapping[str, Any], size_bytes: int, caption: str) -> list[str]:
    return [*reel_problems(probe, size_bytes), *caption_problems(caption)]
