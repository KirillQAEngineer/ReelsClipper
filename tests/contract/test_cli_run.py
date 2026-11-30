"""Контракт команды ``run``: вывод, коды выхода, тексты отказа (contracts/cli.md, T024)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.errors import SourceRejected
from reelsclipper.stages import Adapters
from tests.conftest import SyntheticVideo
from tests.harness import make_adapters

URL = "https://youtu.be/fakeVideo42"


def test_run_success_prints_progress_and_clips_path(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
) -> None:
    use_adapters(make_adapters(video_factory(duration_s=60.0, fps=24)))
    result = runner.invoke(app, ["run", URL])
    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert [ln[:5] for ln in lines[:7]] == [f"[{k}/7]" for k in range(1, 8)]
    assert lines[0].startswith("[1/7] Загрузка ........ готово (")
    assert lines[2].startswith("[3/7] Выбор моментов .. готово (5 из 8 кандидатов)")
    last = lines[-1]
    assert last.startswith("Готово за ")
    clips = Path(last.split("Клипы: ", 1)[1])
    assert clips.name == "clips" and clips.parent.parent == Path(cli_env["REELSCLIPPER_JOBS_DIR"])
    assert len(list(clips.glob("clip_*.mp4"))) == 5
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("info", "reject", "message"),
    [
        ({"duration": 192.0}, None, "Ролик слишком короткий: 3:12. Нужно от 5 минут."),
        ({"duration": 13205.0}, None, "Ролик слишком длинный: 3:40:05. Максимум 3 часа."),
        (
            {"_type": "playlist"},
            None,
            "Это плейлист. Дай ссылку на один записанный ролик.",
        ),
        (
            {"is_live": True},
            None,
            "Это прямой эфир, он ещё не записан. Дай ссылку на один записанный ролик.",
        ),
        (
            {"live_status": "is_upcoming"},
            None,
            "Это прямой эфир, он ещё не записан. Дай ссылку на один записанный ролик.",
        ),
        (
            {},
            SourceRejected.login_required(),
            "Ролик требует входа в аккаунт (приватный или 18+), такие не поддерживаются.",
        ),
        ({}, SourceRejected.geo_blocked(), "Ролик недоступен в твоём регионе."),
        ({}, SourceRejected.not_found(), "Ролик удалён или ссылка неверная."),
    ],
)
def test_run_rejections_exit_4(
    cli_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    landscape_video: SyntheticVideo,
    info: dict[str, object],
    reject: SourceRejected | None,
    message: str,
) -> None:
    # Боевые пороги 5 мин – 3 ч: проверка до загрузки.
    monkeypatch.delenv("REELSCLIPPER_MIN_SOURCE_S")
    monkeypatch.delenv("REELSCLIPPER_MAX_SOURCE_S")
    adapters = make_adapters(landscape_video, reject=reject)
    adapters.downloader.info.update(info)
    use_adapters(adapters)
    result = runner.invoke(app, ["run", URL])
    assert result.exit_code == 4
    assert result.stderr.strip() == message
    assert adapters.downloader.downloads == 0


def test_run_stage_error_exit_1_one_phrase(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
) -> None:
    adapters = make_adapters(video_factory(duration_s=60.0, fps=24))

    def broken(wav: Path, language: object = None) -> None:
        raise RuntimeError("модель Whisper не загрузилась\nTraceback: ...")

    adapters.transcriber.transcribe = broken
    use_adapters(adapters)
    result = runner.invoke(app, ["run", URL])
    assert result.exit_code == 1
    err = result.stderr.strip()
    assert "\n" not in err
    assert err == "Ошибка этапа анализ: модель Whisper не загрузилась"
    assert result.stdout.startswith("[1/7] Загрузка")


def test_run_bad_config_exit_2(
    cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    monkeypatch.setenv("REELSCLIPPER_OLLAMA_HOST", "http://8.8.8.8:11434")
    result = runner.invoke(app, ["run", URL])
    assert result.exit_code == 2
    assert "локальным адресом" in result.stderr


def test_version(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0 and result.stdout.strip() == "0.1.0"
