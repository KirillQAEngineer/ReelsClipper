"""Команда ``doctor`` (T048)."""

from __future__ import annotations

from collections.abc import Callable

from typer.testing import CliRunner

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.cli import app
from reelsclipper.stages import Adapters
from tests.fakes import FakeLLM


class _NoFaces:
    def cached(self) -> bool:
        return False


class _NoExif:
    def available(self) -> bool:
        return False


def test_doctor_ok_without_optional(
    cli_env: dict[str, str], use_adapters: Callable[[Adapters], None], runner: CliRunner
) -> None:
    use_adapters(
        Adapters(
            ffmpeg=FFmpeg(), llm=FakeLLM(is_available=False), faces=_NoFaces(), exiftool=_NoExif()
        )
    )
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "[ok] ffmpeg/ffprobe" in out
    assert "ollama pull fake-llm" in out
    assert "exiftool: не установлен" in out
    assert "Свободно в" in out


def test_doctor_fails_without_ffmpeg(
    cli_env: dict[str, str], use_adapters: Callable[[Adapters], None], runner: CliRunner
) -> None:
    use_adapters(
        Adapters(
            ffmpeg=FFmpeg(ffmpeg="no-such-ffmpeg"),
            llm=FakeLLM(),
            faces=_NoFaces(),
            exiftool=_NoExif(),
        )
    )
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "[!!] ffmpeg/ffprobe не найдены" in result.stdout
    assert "[ok] Ollama" in result.stdout
