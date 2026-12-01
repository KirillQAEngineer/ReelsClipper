"""CLI ``export`` (фича 005, contracts/cli.md › Скачивание)."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.store import Store
from tests.publish_helpers import prepared_job


def test_export_cli(cli_env: dict[str, str], runner: CliRunner, tmp_path: Path) -> None:
    settings = load_settings()
    with Store(settings.db_path) as s:
        job = prepared_job(s, settings)
    dest = tmp_path / "out"
    res = runner.invoke(app, ["export", job.id, "1", "--to", str(dest)])
    assert res.exit_code == 0, res.output
    assert "Сохранено:" in res.output and (dest / f"{job.id}_01_reel.mp4").is_file()
    missing = runner.invoke(app, ["export", job.id, "1", "--raw", "--to", str(dest)])
    assert missing.exit_code == 1 and "нет на диске" in missing.output
