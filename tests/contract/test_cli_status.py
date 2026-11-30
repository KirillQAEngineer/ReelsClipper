"""Контракт команд status, jobs, stage (contracts/cli.md, T058)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.stages import Adapters
from tests.conftest import SyntheticVideo
from tests.harness import make_adapters

URL = "https://youtu.be/fakeVideo42"


@pytest.fixture
def adapters(
    use_adapters: Callable[[Adapters], None], video_factory: Callable[..., SyntheticVideo]
) -> Adapters:
    a = make_adapters(video_factory(duration_s=60.0, fps=24))
    use_adapters(a)
    return a


def test_status_of_failed_job(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    def broken(wav: object, language: object = None) -> None:
        raise RuntimeError("Whisper упал")

    adapters.transcriber.transcribe = broken
    assert runner.invoke(app, ["run", URL]).exit_code == 1

    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    out = result.stdout
    assert ": failed" in out.splitlines()[0]
    assert "Загрузка" in out and "done" in out
    assert "Текущий этап: Анализ" in out
    assert "Причина: Ошибка этапа анализ: Whisper упал" in out

    data = json.loads(runner.invoke(app, ["status", "last", "--json"]).stdout)
    assert data["status"] == "failed" and data["current_stage"] == "analyze"
    assert [s["stage"] for s in data["stages"]] == [
        "download",
        "analyze",
        "select",
        "render",
        "metadata",
        "prepare",
        "report",
    ]
    assert data["stages"][0]["status"] == "done" and data["stages"][0]["started_at"]
    assert data["stages"][1]["error"].startswith("Ошибка этапа анализ")


def test_jobs_list_and_limit(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    assert runner.invoke(app, ["jobs"]).stdout.strip() == "Задач ещё нет"
    for _ in range(2):
        runner.invoke(app, ["run", URL, "--new"])
    out = runner.invoke(app, ["jobs"]).stdout
    assert out.count(" done ") + out.count("│ done") >= 2
    assert "fakeVideo42" in out
    limited = runner.invoke(app, ["jobs", "--limit", "1"]).stdout
    assert limited.count("youtu.be") == 1


def test_stage_requires_previous_and_force(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    def broken(wav: object, language: object = None) -> None:
        raise RuntimeError("стоп")

    real = adapters.transcriber.transcribe
    adapters.transcriber.transcribe = broken
    runner.invoke(app, ["run", URL])

    result = runner.invoke(app, ["stage", "select", "last"])
    assert result.exit_code == 2
    assert "Сначала нужен этап «анализ»" in result.stderr

    adapters.transcriber.transcribe = real
    ok = runner.invoke(app, ["stage", "analyze", "last"])
    assert ok.exit_code == 0, ok.output
    assert ok.stdout.startswith("[2/7] Анализ")

    again = runner.invoke(app, ["stage", "analyze", "last"])
    assert again.exit_code == 0 and "уже готов" in again.stdout

    status = json.loads(runner.invoke(app, ["status", "--json"]).stdout)
    assert status["stages"][1]["status"] == "done"

    assert runner.invoke(app, ["run", URL]).exit_code == 0
    forced = runner.invoke(app, ["stage", "select", "last", "--force"])
    assert forced.exit_code == 0, forced.output
    status = json.loads(runner.invoke(app, ["status", "--json"]).stdout)
    by_stage = {s["stage"]: s["status"] for s in status["stages"]}
    assert by_stage["select"] == "done"
    assert by_stage["render"] == by_stage["metadata"] == by_stage["report"] == "pending"


def test_stage_unknown_name(cli_env: dict[str, str], runner: CliRunner) -> None:
    result = runner.invoke(app, ["stage", "publish", "last"])
    assert result.exit_code == 2
