"""Фикстуры CLI: окружение, подмена адаптеров, CliRunner."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from reelsclipper.stages import Adapters


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Окружение CLI: временные папки, маленькие пороги, без уведомлений."""
    monkeypatch.chdir(tmp_path)
    env = {
        "REELSCLIPPER_JOBS_DIR": str(tmp_path / "jobs"),
        "REELSCLIPPER_DATA_DIR": str(tmp_path / "data"),
        "REELSCLIPPER_NOTIFY": "false",
        "REELSCLIPPER_LLM_MODEL": "fake-llm",
        "REELSCLIPPER_MIN_SOURCE_S": "10",
        "REELSCLIPPER_MAX_SOURCE_S": "600",
        "REELSCLIPPER_CLIP_MIN_S": "3",
        "REELSCLIPPER_CLIP_MAX_S": "6",
        "REELSCLIPPER_REEL_PRESET": "ultrafast",
        "REELSCLIPPER_TIMEZONE": "Europe/Moscow",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


@pytest.fixture
def use_adapters(monkeypatch: pytest.MonkeyPatch) -> Callable[[Adapters], None]:
    def install(adapters: Adapters) -> None:
        monkeypatch.setattr(cli, "make_adapters", lambda settings: adapters)

    return install


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()
