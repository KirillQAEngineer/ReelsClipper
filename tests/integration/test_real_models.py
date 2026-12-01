"""T063: короткий прогон через настоящие faster-whisper, Ollama и YuNet.

В CI не запускается (маркер ``models``). Запуск на ПК владельца:

    uv run pytest -m models -s

Нужны: ffmpeg, запущенный Ollama с моделью из настроек (по умолчанию qwen2.5:3b),
модели Whisper и YuNet в кэше или разовая загрузка при первом запуске.
Свой ролик с речью: ``REELSCLIPPER_TEST_VIDEO=/путь/к/ролику.mp4`` (1–10 минут);
без него берётся синтетический ролик без речи (проверяется путь «без речи»).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from reelsclipper.adapters.faces import YuNetFaces
from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.adapters.llm import OllamaLLM
from reelsclipper.adapters.transcriber import WhisperTranscriber
from reelsclipper.config import Settings, load_settings
from reelsclipper.models import JobReport, JobStatus
from reelsclipper.stages import Adapters
from tests.conftest import SyntheticVideo
from tests.fakes import FakeDownloader
from tests.harness import harness

pytestmark = pytest.mark.models


def _real_settings(settings: Settings) -> Settings:
    """Пороги из тестовых настроек, модели и кэш из настроек владельца."""
    owner = load_settings()
    # Кэш моделей общий, чтобы не качать заново, но база задач своя: иначе тестовая задача
    # с папкой во временном каталоге попадает в настоящий список задач владельца.
    owner.models_dir.mkdir(parents=True, exist_ok=True)
    link = settings.models_dir
    if not link.exists():
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(owner.models_dir, target_is_directory=True)
    return settings.model_copy(
        update={
            "whisper_model": owner.whisper_model,
            "whisper_device": owner.whisper_device,
            "llm_model": owner.llm_model,
            "ollama_host": owner.ollama_host,
            "clip_min_s": 10.0,
            "clip_max_s": 20.0,
        }
    )


def _source(video_factory: Callable[..., SyntheticVideo]) -> tuple[Path, float]:
    custom = os.environ.get("REELSCLIPPER_TEST_VIDEO")
    if custom:
        path = Path(custom).expanduser()
        if not path.is_file():
            pytest.skip(f"REELSCLIPPER_TEST_VIDEO не найден: {path}")
        return path, FFmpeg().stream_info(path).duration_s
    video = video_factory(duration_s=150.0, width=640, height=360, fps=24)
    return video.path, video.duration_s


def test_pipeline_with_real_models(
    settings: Settings, video_factory: Callable[..., SyntheticVideo], tmp_path: Path
) -> None:
    pytest.importorskip("faster_whisper")
    pytest.importorskip("cv2")
    real = _real_settings(settings)
    if not real.llm_model:
        pytest.skip("REELSCLIPPER_LLM_MODEL пуст: локальная LLM выключена")
    llm = OllamaLLM(real.llm_model, real.ollama_host)
    if not llm.available():
        pytest.skip(f"Ollama не отвечает или нет модели {real.llm_model} (ollama pull)")

    path, duration = _source(video_factory)
    real = real.model_copy(update={"max_source_s": max(real.max_source_s, duration + 1)})
    adapters = Adapters(
        downloader=FakeDownloader(path, {"duration": duration}),
        ffmpeg=FFmpeg(),
        transcriber=WhisperTranscriber(
            real.whisper_model, real.whisper_device, real.models_dir / "whisper"
        ),
        llm=llm,
        faces=YuNetFaces(real.models_dir),
        exiftool=None,
    )
    with harness(real, adapters, notify=False) as h:
        h.settings = h.settings.model_copy(update={"llm_model": real.llm_model})
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE, h.lines

        report = JobReport.model_validate_json(
            (job.job_dir / "report.json").read_text(encoding="utf-8"),
            context={"settings": h.settings},
        )
        assert 5 <= report.n_clips <= 10
        assert all(c.metadata_check.passed for c in report.clips)
        clips = sorted((job.job_dir / "clips").glob("clip_*.mp4"))
        assert len(clips) == report.n_clips
        for clip in clips:
            info = FFmpeg().stream_info(clip)
            assert (info.width, info.height) == (1080, 1920)
