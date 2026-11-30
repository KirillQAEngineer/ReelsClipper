"""T027: требования Instagram к Reels до загрузки (research.md R10, FR-020)."""

from __future__ import annotations

from typing import Any

from reelsclipper.core.reels_limits import publish_problems, reel_problems


def _probe(**kw: Any) -> dict[str, Any]:
    video = {
        "codec_type": "video",
        "codec_name": "h264",
        "width": 1080,
        "height": 1920,
        "avg_frame_rate": "30/1",
    }
    audio = {"codec_type": "audio", "codec_name": "aac"}
    video |= kw.pop("video", {})
    audio |= kw.pop("audio", {})
    fmt = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "42.0"} | kw.pop("fmt", {})
    return {"format": fmt, "streams": [video, audio]}


def test_good_reel() -> None:
    assert reel_problems(_probe(), 20_000_000) == []
    assert publish_problems(_probe(), 20_000_000, "Описание #reels") == []


def test_each_violation_is_one_phrase() -> None:
    assert reel_problems(_probe(fmt={"duration": "2.0"}), 1) == [
        "длина 2.0 с, а нужно от 3 с до 15 мин"
    ]
    assert reel_problems(_probe(fmt={"duration": "901"}), 1)[0].startswith("длина 901.0 с")
    assert reel_problems(_probe(), 301 * 1024 * 1024)[0].startswith("файл")
    assert reel_problems(_probe(video={"codec_name": "vp9"}), 1) == [
        "видеокодек vp9, нужен H.264 или HEVC"
    ]
    assert reel_problems(_probe(video={"width": 2160}), 1) == ["ширина 2160 px, можно до 1920"]
    assert reel_problems(_probe(video={"avg_frame_rate": "15/1"}), 1) == [
        "частота кадров 15, нужно 23–60"
    ]
    assert reel_problems(_probe(audio={"codec_name": "opus"}), 1) == ["аудиокодек opus, нужен AAC"]
    assert reel_problems(_probe(fmt={"format_name": "matroska,webm"}), 1) == [
        "нужен файл MP4 или MOV"
    ]
    assert reel_problems(
        {"format": {"format_name": "mp4", "duration": "10"}, "streams": []}, 1
    ) == ["в файле нет видео"]
    assert publish_problems(_probe(), 1, "a" * 2201) == ["описание длиннее 2200 символов"]
