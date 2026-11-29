"""Командная строка ``reelsclipper`` (contracts/cli.md)."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path
from typing import NoReturn

import typer
from pydantic import ValidationError
from rich.console import Console

from reelsclipper import __version__
from reelsclipper.config import Settings, load_settings
from reelsclipper.models import JobMode
from reelsclipper.pipeline import Pipeline, PipelineError, fmt_elapsed
from reelsclipper.stages import Adapters
from reelsclipper.store import Store

app = typer.Typer(
    name="reelsclipper",
    help="Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК.",
    no_args_is_help=True,
    add_completion=False,
)

EXIT_OK = 0
EXIT_STAGE = 1
EXIT_ARGS = 2
EXIT_WAITING = 3
EXIT_REJECTED = 4
EXIT_INTERRUPTED = 130


def make_adapters(settings: Settings) -> Adapters:
    """Настоящие инструменты. Тесты подменяют эту функцию фейками."""
    from reelsclipper.adapters.downloader import YtDlpDownloader
    from reelsclipper.adapters.exiftool import ExifTool
    from reelsclipper.adapters.faces import YuNetFaces
    from reelsclipper.adapters.ffmpeg import FFmpeg
    from reelsclipper.adapters.llm import OllamaLLM
    from reelsclipper.adapters.transcriber import WhisperTranscriber

    return Adapters(
        downloader=YtDlpDownloader(),
        ffmpeg=FFmpeg(),
        transcriber=WhisperTranscriber(
            settings.whisper_model, settings.whisper_device, settings.models_dir / "whisper"
        ),
        llm=OllamaLLM(settings.llm_model, settings.ollama_host) if settings.llm_model else None,
        faces=YuNetFaces(settings.models_dir),
        exiftool=ExifTool(),
    )


def _err(message: str) -> None:
    sys.stderr.write(" ".join(message.split()) + "\n")
    sys.stderr.flush()


def _fail(message: str, code: int) -> NoReturn:
    _err(message)
    raise typer.Exit(code)


def _settings(**overrides: object) -> Settings:
    try:
        return load_settings(**overrides)
    except ValidationError as exc:
        first = exc.errors()[0]
        _fail(f"Неверная настройка: {first.get('msg', exc)}", EXIT_ARGS)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version, is_eager=True, help="Показать версию."
    ),
) -> None:
    """Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК."""


@app.command()
def run(
    url: str = typer.Argument(..., help="Ссылка на один записанный ролик."),
    new: bool = typer.Option(False, "--new", help="Всегда новая задача для той же ссылки."),
    jobs_dir: Path | None = typer.Option(None, "--jobs-dir", help="Папка для задач."),
) -> None:
    """Создать задачу и пройти все этапы: от ссылки до готовых клипов."""
    settings = _settings(jobs_dir=jobs_dir)
    adapters = make_adapters(settings)
    if adapters.ffmpeg is not None and not adapters.ffmpeg.available():
        _fail("Не найден ffmpeg. Установи его и проверь окружение: reelsclipper doctor", 1)
    console = Console(highlight=False, soft_wrap=True)
    started = time.monotonic()
    with Store(settings.db_path) as store:
        job = store.create_job(url, settings.jobs_dir, JobMode.AUTO)
        pipeline = Pipeline(store, settings, adapters, progress=console.print)
        try:
            job = pipeline.run(job)
        except PipelineError as exc:
            _fail(str(exc), exc.exit_code)
        except KeyboardInterrupt:
            _fail("Прервано. Запусти ту же команду, чтобы продолжить.", EXIT_INTERRUPTED)
    clips = job.job_dir / "clips"
    console.print(f"Готово за {fmt_elapsed(time.monotonic() - started)}. Клипы: {clips}")


@app.command()
def doctor() -> None:
    """Проверить окружение: ffmpeg, Ollama и модель, кэш моделей, exiftool, место на диске."""
    settings = _settings()
    adapters = make_adapters(settings)
    ok = True

    def line(mark: str, text: str) -> None:
        typer.echo(f"[{mark}] {text}")

    version = adapters.ffmpeg.version() if adapters.ffmpeg is not None else None
    if version:
        line("ok", f"ffmpeg/ffprobe: {version}")
    else:
        ok = False
        line("!!", "ffmpeg/ffprobe не найдены: установи ffmpeg (обязательно)")

    if not settings.llm_model:
        line("--", "LLM отключена (REELSCLIPPER_LLM_MODEL пусто): оценка только эвристикой")
    elif adapters.llm is not None and adapters.llm.available():
        line("ok", f"Ollama {settings.ollama_host}: модель {settings.llm_model} есть")
    else:
        line(
            "--",
            f"Ollama или модель недоступны: запусти Ollama и выполни "
            f"`ollama pull {settings.llm_model}` (без неё оценка только эвристикой)",
        )

    whisper_dir = settings.models_dir / "whisper"
    has_whisper = whisper_dir.exists() and any(whisper_dir.iterdir())
    line(
        "ok" if has_whisper else "--",
        f"Whisper {settings.whisper_model}: "
        + ("в кэше" if has_whisper else "скачается при первом запуске"),
    )
    faces_cached = adapters.faces is not None and adapters.faces.cached()
    line(
        "ok" if faces_cached else "--",
        "YuNet (лица): " + ("в кэше" if faces_cached else "скачается при первом запуске"),
    )
    has_exif = adapters.exiftool is not None and adapters.exiftool.available()
    line(
        "ok" if has_exif else "--",
        "exiftool: " + ("есть" if has_exif else "не установлен (необязательно)"),
    )
    target = settings.jobs_dir
    while not target.exists() and target.parent != target:
        target = target.parent
    free_gb = shutil.disk_usage(target).free / 1e9
    line("ok" if free_gb >= 5 else "--", f"Свободно в {settings.jobs_dir}: {free_gb:.1f} ГБ")
    raise typer.Exit(EXIT_OK if ok else EXIT_STAGE)
