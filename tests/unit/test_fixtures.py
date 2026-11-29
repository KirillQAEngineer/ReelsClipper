"""Проверка самих фикстур и фейков: на них стоят интеграционные тесты историй."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import reelsclipper.core
from reelsclipper.errors import SourceRejected
from tests.conftest import SOURCE_TAGS, SyntheticVideo
from tests.fakes import FakeDownloader, FakeLLM, FakeTranscriber


def _probe(path: Path) -> dict[str, object]:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    data: dict[str, object] = json.loads(out)
    return data


def test_core_package_importable() -> None:
    assert reelsclipper.core.__doc__


def test_landscape_video_has_source_metadata(landscape_video: SyntheticVideo) -> None:
    info = _probe(landscape_video.path)
    tags = info["format"]["tags"]  # type: ignore[index]
    assert tags["title"] == SOURCE_TAGS["title"]
    assert tags["comment"] == SOURCE_TAGS["comment"]
    assert len(info["chapters"]) == 2  # type: ignore[arg-type]
    streams = info["streams"]
    assert any(s.get("disposition", {}).get("attached_pic") for s in streams)  # type: ignore[union-attr]
    video = next(s for s in streams if s["codec_type"] == "video")  # type: ignore[union-attr,index]
    assert (video["width"], video["height"]) == (320, 240)
    assert abs(float(info["format"]["duration"]) - 20) < 0.5  # type: ignore[index]


def test_portrait_and_silent_variants(
    portrait_video: SyntheticVideo, silent_video: SyntheticVideo
) -> None:
    v = next(s for s in _probe(portrait_video.path)["streams"] if s["codec_type"] == "video")  # type: ignore[union-attr,index]
    assert v["height"] > v["width"]
    assert silent_video.has_speech_audio is False
    assert silent_video.path.exists()


def test_video_factory_caches(video_factory) -> None:  # type: ignore[no-untyped-def]
    assert video_factory(duration_s=12.0) is video_factory(duration_s=12.0)


def test_fake_downloader(tmp_path: Path, landscape_video: SyntheticVideo) -> None:
    dl = FakeDownloader(landscape_video.path, {"duration": 20.0})
    info = dl.probe("https://youtu.be/x")
    assert info["title"] and dl.source_key == "youtube:fakeVideo42"
    out = dl.info | dl.download("https://youtu.be/x", tmp_path / "source" / "video.mp4")
    assert (tmp_path / "source/video.mp4").stat().st_size > 0
    assert out["webpage_url"].startswith("https://")
    assert (dl.probes, dl.downloads) == (1, 1)

    rejecting = FakeDownloader(landscape_video.path, reject=SourceRejected.playlist())
    with pytest.raises(SourceRejected, match="плейлист"):
        rejecting.probe("https://youtube.com/playlist?list=1")

    broken = FakeDownloader(landscape_video.path, fail_on_download=OSError("обрыв"))
    with pytest.raises(OSError):
        broken.download("u", tmp_path / "x.mp4")


def test_fake_transcriber_words_inside_phrases(tmp_path: Path) -> None:
    tr = FakeTranscriber([(0.0, 2.0, "Привет всем, это тест."), (2.5, 4.0, "Как дела?")])
    transcript = tr.transcribe(tmp_path / "a.wav")
    assert transcript.language == "ru"
    seg = transcript.segments[0]
    assert len(seg.words) == 4
    assert seg.words[0].start == 0.0 and seg.words[-1].end <= 2.0
    assert all(a.end <= b.start for a, b in zip(seg.words, seg.words[1:], strict=False))


def test_fake_llm_deterministic_and_unavailable() -> None:
    llm = FakeLLM()
    a = llm.score("Неожиданная концовка!")
    b = llm.score("Неожиданная концовка!")
    assert a == b and a is not None and 40 <= a.score <= 99 and a.hook and a.complete
    assert llm.calls == 2
    off = FakeLLM(is_available=False)
    assert off.available() is False and off.score("x") is None
