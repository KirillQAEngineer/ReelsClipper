"""CLI ``trim`` (фича 005, US2, contracts/cli.md › Обрезка): аргументы и коды выхода.

Пересборку на настоящем видео проверяет ``tests/integration/test_trim_rebuild.py``;
здесь ``edits.apply`` подменён, чтобы проверить разбор границ и вывод.
"""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import edits
from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.models import PublicationStatus
from reelsclipper.store import Store
from tests.publish_helpers import NOW, trimmable_job


@pytest.fixture
def applied(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_apply(store, settings, adapters, job, index, bounds, *, snap=True, progress=None):  # type: ignore[no-untyped-def]
        calls.append({"index": index, "bounds": bounds, "snap": snap})
        if progress:
            progress(f"Клип {index}: нарезка и 9:16")
        if bounds is None:
            return edits.auto_segment(job, settings, index)
        return edits.Segment(bounds.start_s, bounds.end_s)

    monkeypatch.setattr(edits, "apply", fake_apply)
    monkeypatch.setattr("reelsclipper.cli.make_adapters", lambda settings: None)
    return calls


def _job() -> Any:
    settings = load_settings()
    with Store(settings.db_path) as s:
        return trimmable_job(s, settings)


def test_trim_shift_and_absolute(
    cli_env: dict[str, str], runner: CliRunner, applied: list[dict[str, Any]]
) -> None:
    job = _job()
    res = runner.invoke(app, ["trim", job.id, "2", "--shift-end", "+2.5", "--shift-start", "-1"])
    assert res.exit_code == 0, res.output
    b = applied[-1]["bounds"]
    # Начало 14.0 в паузе остаётся, конец 22.5 посреди слова прилипает к концу фразы.
    assert (b.start_s, b.end_s) == (14.0, 22.05) and applied[-1]["snap"] is True
    assert "Reel 2: 0:14.00–0:22.05, длина" in res.output
    assert "Внимание:" in res.output  # вне обычных 3–6 с тестовых настроек
    assert "Готово: Reel 2" in res.output

    exact = runner.invoke(app, ["trim", job.id, "2", "--end", "22.5", "--exact"])
    assert exact.exit_code == 0, exact.output
    assert applied[-1]["bounds"].end_s == 22.5 and applied[-1]["snap"] is False

    reset = runner.invoke(app, ["trim", job.id, "2", "--reset"])
    assert reset.exit_code == 0 and applied[-1]["bounds"] is None
    assert "Отрезок системы возвращён" in reset.output


def test_trim_errors(
    cli_env: dict[str, str], runner: CliRunner, applied: list[dict[str, Any]]
) -> None:
    job = _job()
    assert runner.invoke(app, ["trim", job.id, "2"]).exit_code == 2
    assert (
        runner.invoke(app, ["trim", job.id, "2", "--end", "30", "--shift-end", "1"]).exit_code == 2
    )
    assert runner.invoke(app, ["trim", job.id, "2", "--reset", "--end", "30"]).exit_code == 2
    short = runner.invoke(app, ["trim", job.id, "2", "--end", "16", "--exact"])
    assert short.exit_code == 4 and "от 3 с до 15 мин" in short.output
    settings = load_settings()
    with Store(settings.db_path) as s:
        (pub,) = s.add_publications(job.id, [(1, NOW), (3, NOW)])[:1]
        s.update_publication(pub.id, status=PublicationStatus.UPLOADING)
        p3 = next(p for p in s.job_publications(job.id) if p.clip_index == 3)
        s.update_publication(
            p3.id, status=PublicationStatus.PUBLISHED, media_id="m", published_at=NOW
        )
    busy = runner.invoke(app, ["trim", job.id, "1", "--shift-end", "1"])
    assert busy.exit_code == 5 and "публикуется" in busy.output
    done = runner.invoke(app, ["trim", job.id, "3", "--shift-end", "1"])
    assert done.exit_code == 4 and "опубликован" in done.output
    assert not applied
