"""Контракт режима выбора: run --pick и pick (contracts/cli.md, T050)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.config import Settings
from reelsclipper.models import JobStatus
from reelsclipper.stages import Adapters
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.harness import make_adapters

URL = "https://youtu.be/fakeVideo42"


@pytest.fixture
def waiting_job(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
) -> str:
    use_adapters(make_adapters(video_factory(duration_s=60.0, fps=24)))
    result = runner.invoke(app, ["run", URL, "--pick"])
    assert result.exit_code == 3, result.output
    assert "Задача ждёт выбора моментов: reelsclipper pick" in result.stdout
    assert "[3/6]" not in result.stdout  # этап выбора не завершён
    with Store(Path(cli_env["REELSCLIPPER_DATA_DIR"]) / "reelsclipper.db") as store:
        job = store.last_job()
        assert job is not None and job.status == JobStatus.WAITING_SELECTION
        return job.id


def _jobs_dir(env: dict[str, str]) -> Path:
    return Path(env["REELSCLIPPER_JOBS_DIR"])


def _selected_ids(env: dict[str, str], job_id: str) -> list[str]:
    report = json.loads((_jobs_dir(env) / job_id / "report.json").read_text(encoding="utf-8"))
    return sorted(c["candidate_id"] for c in report["clips"])


def test_pick_select(cli_env: dict[str, str], runner: CliRunner, waiting_job: str) -> None:
    result = runner.invoke(app, ["pick", waiting_job, "--select", "1,3,5-8"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip().splitlines()[-1].endswith("clips")
    assert _selected_ids(cli_env, waiting_job) == sorted(f"c{i}" for i in (1, 3, 5, 6, 7, 8))


def test_pick_too_few_exit_2(cli_env: dict[str, str], runner: CliRunner, waiting_job: str) -> None:
    result = runner.invoke(app, ["pick", "last", "--select", "1,2,3"])
    assert result.exit_code == 2
    assert result.stderr.strip() == "Нужно выбрать от 5 до 10 клипов, выбрано: 3"
    assert not (_jobs_dir(cli_env) / waiting_job / "work" / "render").exists()


def test_pick_bad_syntax_exit_2(runner: CliRunner, waiting_job: str) -> None:
    result = runner.invoke(app, ["pick", waiting_job, "--select", "1,x"])
    assert result.exit_code == 2 and "Пример: 1,3,5-8" in result.stderr


def test_pick_default(cli_env: dict[str, str], runner: CliRunner, waiting_job: str) -> None:
    result = runner.invoke(app, ["pick", waiting_job, "--default"])
    assert result.exit_code == 0, result.output
    assert _selected_ids(cli_env, waiting_job) == sorted(f"c{i}" for i in range(1, 6))


def test_pick_from_file(cli_env: dict[str, str], runner: CliRunner, waiting_job: str) -> None:
    path = _jobs_dir(cli_env) / waiting_job / "candidates.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for c in data["candidates"]:
        c["selected"] = c["rank"] in (2, 4, 6, 7, 8)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(app, ["pick", str(path.parent), "--from-file"])
    assert result.exit_code == 0, result.output
    assert _selected_ids(cli_env, waiting_job) == ["c2", "c4", "c6", "c7", "c8"]


def test_pick_interactive_table_sorted(
    cli_env: dict[str, str], runner: CliRunner, waiting_job: str
) -> None:
    result = runner.invoke(app, ["pick", waiting_job], input="2-7\n")
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Кандидаты" in out and "Оценка" in out
    data = json.loads(
        (_jobs_dir(cli_env) / waiting_job / "candidates.json").read_text(encoding="utf-8")
    )
    scores = [c["score"] for c in sorted(data["candidates"], key=lambda c: c["rank"])]
    assert scores == sorted(scores, reverse=True)
    assert _selected_ids(cli_env, waiting_job) == sorted(f"c{i}" for i in range(2, 8))


def test_pick_interactive_enter_means_default(
    cli_env: dict[str, str], runner: CliRunner, waiting_job: str
) -> None:
    result = runner.invoke(app, ["pick", waiting_job], input="\n")
    assert result.exit_code == 0, result.output
    assert _selected_ids(cli_env, waiting_job) == sorted(f"c{i}" for i in range(1, 6))


def test_rerun_waiting_job_keeps_waiting(
    cli_env: dict[str, str], runner: CliRunner, waiting_job: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Без интерактивного терминала повторный показ снова завершается кодом 3.
    from reelsclipper import cli

    monkeypatch.setattr(cli, "_is_interactive", lambda: False)
    settings = Settings()
    with Store(settings.db_path) as store:
        job = store.get_job(waiting_job)
        with pytest.raises(cli.typer.Exit) as exc:
            cli._drive(
                store, settings, cli.make_adapters(settings), job, cli.Console(), interactive=False
            )
    assert exc.value.exit_code == 3


def test_pick_unknown_job(cli_env: dict[str, str], runner: CliRunner) -> None:
    result = runner.invoke(app, ["pick", "20200101-000000-000000", "--default"])
    assert result.exit_code == 2 and "Задача не найдена" in result.stderr


def test_pick_conflicting_flags(cli_env: dict[str, str], runner: CliRunner) -> None:
    result = runner.invoke(app, ["pick", "last", "--default", "--from-file"])
    assert result.exit_code == 2
