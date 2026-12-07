"""Сжатие Reel под лимит Telegram на настоящем ffmpeg (issue #109, тикет 3/4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from reelsclipper.adapters.ffmpeg import FFmpeg, FFmpegError
from tests.conftest import make_synthetic_video


def test_compress_fits_target_and_drops_metadata(tmp_path: Path) -> None:
    src = make_synthetic_video(
        tmp_path / "clip.mp4", duration_s=4.0, width=270, height=480, chapters=False, cover=False
    ).path
    ff = FFmpeg()
    target = 300 * 1024
    out = ff.compress_to_size(src, tmp_path / "tg.mp4", 4.0, target)
    assert 0 < out.stat().st_size <= target
    info = ff.probe(out)
    assert info["streams"][0]["codec_name"] == "h264"
    assert not info["format"].get("tags", {}).get("title")


def test_too_long_to_compress_raises(tmp_path: Path) -> None:
    src = make_synthetic_video(
        tmp_path / "clip.mp4", duration_s=2.0, width=270, height=480, chapters=False, cover=False
    ).path
    with pytest.raises(FFmpegError, match="не сжать"):
        FFmpeg().compress_to_size(src, tmp_path / "tg.mp4", 36000.0, 48 * 1024 * 1024)
