"""Сжатие Reel под лимит Telegram на настоящем ffmpeg (issue #109, тикет 3/4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from reelsclipper.adapters.ffmpeg import FFmpeg, FFmpegError
from tests.conftest import make_synthetic_video


def test_compress_fits_target_and_keeps_clean_metadata(tmp_path: Path) -> None:
    raw = make_synthetic_video(
        tmp_path / "clip.mp4", duration_s=4.0, width=270, height=480, chapters=False, cover=False
    ).path
    ff = FFmpeg()
    reel = ff.remux_clean(
        raw, tmp_path / "reel.mp4", creation_time="2026-01-01T00:00:00Z", uid="u1"
    )
    target = 300 * 1024
    out = ff.compress_to_size(reel, tmp_path / "tg.mp4", 4.0, target)
    assert 0 < out.stat().st_size <= target
    a, b = ff.probe(reel), ff.probe(out)
    assert b["streams"][0]["codec_name"] == "h264"
    # Все поля метаданных копии совпадают с Reel: ни «encoder», ни следов исходника (принцип IV).
    assert b["format"].get("tags") == a["format"].get("tags")
    assert [s.get("tags") for s in b["streams"]] == [s.get("tags") for s in a["streams"]]


def test_too_long_to_compress_raises(tmp_path: Path) -> None:
    src = make_synthetic_video(
        tmp_path / "clip.mp4", duration_s=2.0, width=270, height=480, chapters=False, cover=False
    ).path
    with pytest.raises(FFmpegError, match="не сжать"):
        FFmpeg().compress_to_size(src, tmp_path / "tg.mp4", 36000.0, 48 * 1024 * 1024)
