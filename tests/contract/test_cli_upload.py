"""Контракт команды ``upload`` (фича 005, US5, T054, contracts/cli.md › Свой ролик)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.models import JobKind, PublicationStatus
from reelsclipper.stages import Adapters
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.harness import make_adapters


def test_upload_processes_one_reel_and_queues(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
) -> None:
    video = video_factory(width=320, height=180, duration_s=5.0)
    use_adapters(make_adapters(video))
    result = runner.invoke(app, ["upload", str(video.path), "--queue"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Внимание: Ролик не 9:16" in out
    assert "[3/7] Выбор моментов .. готово (1 из 1 кандидатов)" in out
    assert "Готово за " in out
    with Store(load_settings().db_path) as store:
        (job,) = store.list_jobs()
        assert job.kind == JobKind.UPLOAD
        assert len(list((job.job_dir / "clips").glob("clip_*.mp4"))) == 1
        (pub,) = store.job_publications(job.id)
        assert pub.status == PublicationStatus.QUEUED and not pub.fixed
    # Повтор resume готовой задачи не ставит Reel второй раз.
    again = runner.invoke(app, ["resume", job.id])
    assert again.exit_code == 0, again.output
    with Store(load_settings().db_path) as store:
        assert len(store.job_publications(job.id)) == 1


def test_upload_rejects_before_processing(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
    tmp_path: Path,
) -> None:
    use_adapters(make_adapters(video_factory(duration_s=2.0)))
    short = video_factory(duration_s=2.0)
    r = runner.invoke(app, ["upload", str(short.path)])
    assert r.exit_code == 4
    assert "короче 3 с" in r.stderr
    text = tmp_path / "notes.txt"
    text.write_text("не видео\n" * 50, encoding="utf-8")
    r = runner.invoke(app, ["upload", str(text)])
    assert r.exit_code == 4 and "не видео" in r.stderr
    r = runner.invoke(app, ["upload", str(tmp_path / "нет.mp4")])
    assert r.exit_code == 2 and "Файл не найден" in r.stderr
    with Store(load_settings().db_path) as store:
        assert store.list_jobs() == []


def test_upload_argument_errors(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
) -> None:
    video = video_factory(width=180, height=320, duration_s=4.0)
    use_adapters(make_adapters(video))
    r = runner.invoke(app, ["upload", str(video.path), "--queue", "--publish-now"])
    assert r.exit_code == 2 and "Выбери одно" in r.stderr
    r = runner.invoke(app, ["upload"])
    assert r.exit_code == 2 and "Укажи файл" in r.stderr
    r = runner.invoke(app, ["upload", str(video.path), "--at", "когда-нибудь"])
    assert r.exit_code == 2 and "Не понял время" in r.stderr


def test_add_folder_makes_one_job_per_video(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    runner: CliRunner,
    video_factory: Callable[..., SyntheticVideo],
    tmp_path: Path,
) -> None:
    import shutil

    video = video_factory(width=320, height=180, duration_s=5.0)
    use_adapters(make_adapters(video))
    folder = tmp_path / "pack"
    folder.mkdir()
    other = video_factory(width=320, height=180, duration_s=6.0)
    shutil.copy(video.path, folder / "one.mp4")
    shutil.copy(other.path, folder / "two.mp4")
    (folder / "notes.txt").write_text("не видео\n" * 20, encoding="utf-8")
    result = runner.invoke(app, ["queue", "add-folder", str(folder)])
    assert result.exit_code == 0, result.output
    assert "Пропущен notes.txt: Это не видео" in result.stdout
    assert "Задач создано: 2, пропущено: 1." in result.stdout
    with Store(load_settings().db_path) as store:
        jobs = store.list_jobs()
        assert len(jobs) == 2 and all(j.kind == JobKind.UPLOAD for j in jobs)
        for job in jobs:
            (pub,) = store.job_publications(job.id)
            assert pub.status == PublicationStatus.QUEUED
    again = runner.invoke(app, ["queue", "add-folder", str(folder)])
    assert again.exit_code == 0 and "Дубль" in again.stdout  # тот же пакет второй раз
    assert "Задач создано: 0" in again.stdout
    missing = runner.invoke(app, ["queue", "add-folder", str(tmp_path / "nope")])
    assert missing.exit_code == 2
