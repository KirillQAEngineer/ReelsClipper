"""Стоп-кадр обложки перед Reel на настоящем ffmpeg (фича 004, R11, T041)."""

from __future__ import annotations

import shutil
from pathlib import Path

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.assets import FONT_FILE
from reelsclipper.core.subtitles import build_ass
from reelsclipper.models import CoverStyle
from tests.conftest import make_synthetic_video


def _workdir(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "fonts").mkdir(parents=True)
    shutil.copyfile(FONT_FILE, work / "fonts" / FONT_FILE.name)
    (work / "clip.ass").write_text(build_ass([], "Заголовок", "Montserrat ExtraBold"), "utf-8")
    return work


def test_still_prepended_with_shifted_audio(tmp_path: Path) -> None:
    src = make_synthetic_video(
        tmp_path / "clip.mp4", duration_s=4.0, width=270, height=480, chapters=False, cover=False
    ).path
    ff = FFmpeg()
    work = _workdir(tmp_path)
    still = ff.render_cover(src, 3.0, "clip.ass", work, tmp_path / "still.jpg")
    assert still.read_bytes()[:2] == b"\xff\xd8"
    out = ff.burn_ass(
        src,
        "clip.ass",
        work,
        tmp_path / "reel.mp4",
        12.0,
        "ultrafast",
        still=still,
        size=(270, 480),
    )
    plain = ff.burn_ass(src, "clip.ass", work, tmp_path / "plain.mp4", 12.0, "ultrafast")
    info, base = ff.stream_info(out), ff.stream_info(plain)
    assert (info.width, info.height) == (270, 480) and info.has_audio
    assert abs(info.duration_s - base.duration_s - 0.5) < 0.15
    video_s, audio_s = ff.stream_durations(out)
    assert audio_s is not None and abs(video_s - audio_s) < 0.15
    tags = (ff.probe(out).get("format") or {}).get("tags") or {}
    assert "title" not in tags and "comment" not in tags


def test_still_without_audio(tmp_path: Path) -> None:
    src = make_synthetic_video(
        tmp_path / "clip.mp4", duration_s=3.0, width=270, height=480, chapters=False, cover=False
    ).path
    ff = FFmpeg()
    work = _workdir(tmp_path)
    still = ff.render_cover(src, 1.0, "clip.ass", work, tmp_path / "still.jpg")
    out = ff.burn_ass(
        src,
        "clip.ass",
        work,
        tmp_path / "reel.mp4",
        12.0,
        "ultrafast",
        still=still,
        size=(270, 480),
        has_audio=False,
    )
    assert ff.stream_info(out).duration_s > 3.3
    assert CoverStyle().thumb_offset_ms == 1000
