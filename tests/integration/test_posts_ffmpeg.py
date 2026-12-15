"""Приведение пунктов каруселей к формату настоящим ffmpeg (этап 3, B3, #154)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from reelsclipper.adapters.ffmpeg import FFmpeg

ff = FFmpeg()
pytestmark = pytest.mark.skipif(not ff.available(), reason="нет ffmpeg")


def _make(cmd: list[str]) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *cmd], check=True)


def _streams(path: Path) -> tuple[dict[str, object], dict[str, object]]:
    info = ff.probe(path)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    return info, video


def test_photo_becomes_5s_video_4x5_with_silent_audio_and_no_metadata(tmp_path: Path) -> None:
    photo = tmp_path / "wide.png"
    _make(["-f", "lavfi", "-i", "color=c=red:s=800x400", "-frames:v", "1", str(photo)])
    out = ff.fit_media(photo, tmp_path / "out.mp4", width=1080, height=1350, photo_seconds=5)
    info, video = _streams(out)
    assert (video["width"], video["height"]) == (1080, 1350)
    assert 4.5 <= float(info["format"]["duration"]) <= 5.6
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    tags = info["format"].get("tags", {})
    assert not {"title", "comment", "encoder", "creation_time"} & set(tags)


def test_video_is_fitted_and_trimmed(tmp_path: Path) -> None:
    src = tmp_path / "land.mp4"
    _make(
        [
            "-f", "lavfi", "-i", "testsrc=s=640x360:r=25:d=8",
            "-f", "lavfi", "-i", "sine=d=8",
            "-shortest", "-pix_fmt", "yuv420p", str(src),
        ]
    )  # fmt: skip
    out = ff.fit_media(src, tmp_path / "out.mp4", width=1080, height=1920, max_seconds=4)
    info, video = _streams(out)
    assert (video["width"], video["height"]) == (1080, 1920)
    assert 3.5 <= float(info["format"]["duration"]) <= 4.6
