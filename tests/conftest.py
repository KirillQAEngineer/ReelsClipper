"""Общие фикстуры: синтетические ролики ffmpeg, временные папки, маленькие пороги (R11)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from reelsclipper.config import Settings
from reelsclipper.store import Store
from tests.fakes import MemoryKeyring

pytest_plugins = ["tests.cli_fixtures"]

# Метаданные, которые синтетический исходник несёт и которые не должны попасть в клипы.
SOURCE_TAGS = {
    "title": "Секретное название исходника",
    "comment": "Исходный комментарий автора",
    "artist": "Канал Автора Исходника",
    "creation_time": "2021-05-04T03:02:01.000000Z",
    "location": "+55.7558+037.6173/",
}


@dataclass(frozen=True)
class SyntheticVideo:
    path: Path
    duration_s: float
    width: int
    height: int
    fps: int
    has_speech_audio: bool


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe не установлены")


def make_synthetic_video(
    dest: Path,
    *,
    duration_s: float = 20.0,
    width: int = 320,
    height: int = 240,
    fps: int = 12,
    silent: bool = False,
    tags: dict[str, str] | None = None,
    chapters: bool = True,
    cover: bool = True,
) -> SyntheticVideo:
    """Ролик ``testsrc2`` + ``sine`` (или тишина) с тегами, главами и обложкой."""
    _require_ffmpeg()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tags = SOURCE_TAGS if tags is None else tags
    audio = (
        "anullsrc=channel_layout=mono:sample_rate=48000"
        if silent
        else "sine=frequency=440:sample_rate=48000"
    )
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate={fps}:duration={duration_s}",
        "-f",
        "lavfi",
        "-t",
        str(duration_s),
        "-i",
        audio,
    ]
    inputs = 2
    meta_idx = cover_idx = None
    if chapters:
        meta = dest.with_suffix(".ffmeta")
        half = int(duration_s * 500)
        end = int(duration_s * 1000)
        meta.write_text(
            ";FFMETADATA1\n"
            f"[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND={half}\ntitle=Глава исходника один\n"
            f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={half}\nEND={end}\ntitle=Глава исходника два\n",
            encoding="utf-8",
        )
        cmd += ["-f", "ffmetadata", "-i", str(meta)]
        meta_idx = inputs
        inputs += 1
    if cover:
        cover_img = dest.with_suffix(".cover.jpg")
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=red:size=64x64",
                "-frames:v",
                "1",
                str(cover_img),
            ],
            check=True,
        )
        cmd += ["-i", str(cover_img)]
        cover_idx = inputs
        inputs += 1
    cmd += ["-map", "0:v", "-map", "1:a"]
    if cover_idx is not None:
        cmd += ["-map", f"{cover_idx}:v", "-c:v:1", "copy", "-disposition:v:1", "attached_pic"]
    if meta_idx is not None:
        cmd += ["-map_chapters", str(meta_idx)]
    cmd += [
        "-c:v:0",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt:v:0",
        "yuv420p",
        "-c:a",
        "aac",
        "-ac",
        "1",
    ]
    for key, value in tags.items():
        cmd += ["-metadata", f"{key}={value}"]
    cmd += [str(dest)]
    subprocess.run(cmd, check=True)
    return SyntheticVideo(dest, duration_s, width, height, fps, not silent)


@pytest.fixture(scope="session")
def video_factory(
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[..., SyntheticVideo]:
    """Фабрика с кэшем на сессию: одинаковые параметры дают один и тот же файл."""
    root = tmp_path_factory.mktemp("videos")
    cache: dict[tuple[object, ...], SyntheticVideo] = {}

    def factory(**kwargs: object) -> SyntheticVideo:
        key = tuple(sorted(kwargs.items()))
        if key not in cache:
            cache[key] = make_synthetic_video(root / f"v{len(cache)}.mp4", **kwargs)  # type: ignore[arg-type]
        return cache[key]

    return factory


@pytest.fixture
def landscape_video(video_factory: Callable[..., SyntheticVideo]) -> SyntheticVideo:
    return video_factory(width=320, height=240)


@pytest.fixture
def portrait_video(video_factory: Callable[..., SyntheticVideo]) -> SyntheticVideo:
    return video_factory(width=180, height=320)


@pytest.fixture
def silent_video(video_factory: Callable[..., SyntheticVideo]) -> SyntheticVideo:
    return video_factory(silent=True)


@pytest.fixture
def jobs_dir(tmp_path: Path) -> Path:
    path = tmp_path / "jobs"
    path.mkdir()
    return path


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    return path


@pytest.fixture
def settings(jobs_dir: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Настройки с маленькими порогами: прогон конвейера на синтетике занимает секунды."""
    for var in (
        "REELSCLIPPER_JOBS_DIR",
        "REELSCLIPPER_DATA_DIR",
        "REELSCLIPPER_LLM_MODEL",
        "REELSCLIPPER_OLLAMA_HOST",
        "REELSCLIPPER_NOTIFY",
    ):
        monkeypatch.delenv(var, raising=False)
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        jobs_dir=jobs_dir,
        data_dir=data_dir,
        notify=False,
        min_source_s=10.0,
        max_source_s=600.0,
        clip_min_s=3.0,
        clip_max_s=6.0,
        reel_preset="ultrafast",
    )


@pytest.fixture
def store(settings: Settings) -> Iterator[Store]:
    with Store(settings.db_path) as s:
        yield s


@pytest.fixture(autouse=True)
def memory_keyring(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MemoryKeyring]:
    """Каждый тест со своим хранилищем секретов в памяти и без токена в окружении.

    Боевой тест Instagram (маркер ``instagram``) работает с настоящим хранилищем.
    """
    import keyring

    if request.node.get_closest_marker("instagram"):
        yield MemoryKeyring(available=False)
        return

    monkeypatch.delenv("REELSCLIPPER_IG_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("REELSCLIPPER_TMDB_TOKEN", raising=False)
    monkeypatch.delenv("REELSCLIPPER_TG_BOT_TOKEN", raising=False)
    for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.delenv(f"REELSCLIPPER_YT_{name}", raising=False)
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)
