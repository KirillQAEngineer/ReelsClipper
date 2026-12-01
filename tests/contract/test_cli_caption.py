"""T017: контракт команд caption и stage prepare (contracts/cli.md фичи 002)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.models import PublicationStatus
from reelsclipper.stages import Adapters
from reelsclipper.stages.prepare import load_asset, load_captions
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.fakes import FakeCaptionLLM
from tests.harness import make_adapters

URL = "https://youtu.be/fakeVideo42"


@pytest.fixture
def adapters(
    use_adapters: Callable[[Adapters], None], video_factory: Callable[..., SyntheticVideo]
) -> Adapters:
    a = make_adapters(video_factory(duration_s=40.0, fps=24), llm=FakeCaptionLLM())
    use_adapters(a)
    return a


def test_caption_show_and_edit(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    assert runner.invoke(app, ["run", URL]).exit_code == 0
    shown = runner.invoke(app, ["caption", "last", "2"])
    assert shown.exit_code == 0
    assert "Клип 2 (текст: LLM)" in shown.stdout
    assert "Хук: Главная ошибка новичков" in shown.stdout

    edited = runner.invoke(
        app, ["caption", "last", "2", "--text", "Моё описание.", "--tags", "Спорт, #бег"]
    )
    assert edited.exit_code == 0, edited.output
    assert "Клип 2 (текст: твой)" in edited.stdout
    assert "Свои хэштеги: #спорт #бег" in edited.stdout
    with Store(load_settings().db_path) as store:
        job = store.last_job()
        assert job is not None
        entry = load_captions(job).get(2)
        assert entry is not None and entry.edited and entry.text == "Моё описание."
        asset = load_asset(job, 2)
        assert asset is not None and asset.caption.startswith("Моё описание.")
        assert "Моё описание." in (job.job_dir / "report.md").read_text(encoding="utf-8")


def test_caption_rejects_bad_values(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    assert runner.invoke(app, ["run", URL]).exit_code == 0
    too_long = runner.invoke(
        app, ["caption", "last", "1", "--hook", "раз два три четыре пять шесть семь"]
    )
    assert too_long.exit_code == 2
    assert "хук до 6 слов" in too_long.stderr
    assert runner.invoke(app, ["caption", "last", "9"]).exit_code == 2


def test_caption_on_published_clip(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    assert runner.invoke(app, ["run", URL]).exit_code == 0
    with Store(load_settings().db_path) as store:
        job = store.last_job()
        assert job is not None
        (pub,) = store.add_publications(job.id, [(3, datetime(2026, 12, 1, tzinfo=UTC))])
        store.update_publication(
            pub.id,
            status=PublicationStatus.PUBLISHED,
            media_id="1",
            published_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
    result = runner.invoke(app, ["caption", "last", "3", "--text", "Поздно."])
    assert result.exit_code == 2
    assert "Клип 3 уже опубликован, правка не применится." in result.stderr


def test_caption_before_prepare(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    assert runner.invoke(app, ["run", URL]).exit_code == 0
    with Store(load_settings().db_path) as store:
        job = store.last_job()
        assert job is not None
        (job.job_dir / "publish" / "captions.json").unlink()
    result = runner.invoke(app, ["caption", "last", "1"])
    assert result.exit_code == 2 and "Сначала подготовь задачу" in result.stderr


def test_stage_prepare_on_done_job_refreshes_report(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    assert runner.invoke(app, ["run", URL]).exit_code == 0
    result = runner.invoke(app, ["stage", "prepare", "last", "--force"])
    assert result.exit_code == 0, result.output
    assert "[6/7] Подготовка" in result.stdout and "[7/7] Отчёт" in result.stdout
    status = runner.invoke(app, ["status", "last"])
    assert ": done" in status.stdout.splitlines()[0]
