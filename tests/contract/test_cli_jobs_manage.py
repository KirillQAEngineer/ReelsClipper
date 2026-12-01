"""Команды ``delete`` и ``metadata`` (доработки фичи 004, contracts/cli.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper.adapters import ffmpeg
from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.store import Store


def _job() -> Any:
    settings = load_settings()
    with Store(settings.db_path) as s:
        job = s.create_job("https://youtu.be/manage1", settings.jobs_dir)
    clip = job.job_dir / "clips" / "clip_01_aaaa.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"\0" * 32)
    (job.job_dir / "source").mkdir()
    (job.job_dir / "source" / "video.mp4").write_bytes(b"\0" * 32)
    (job.job_dir / "source" / "info.json").write_text(json.dumps({"title": "Ролик"}), "utf-8")
    meta = job.job_dir / "work" / "metadata" / "clip_01.json"
    meta.parent.mkdir(parents=True)
    meta.write_text(
        json.dumps(
            {
                "index": 1,
                "file": "clips/clip_01_aaaa.mp4",
                "new_metadata": {"creation_time": "2026-12-01T09:00:01Z", "uid": "u"},
                "metadata_check": {"passed": True, "leaked_fields": [], "tools": ["ffprobe"]},
            }
        ),
        "utf-8",
    )
    return job


def test_metadata_shows_what_changed(
    cli_env: dict[str, str], runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    def probe(self: Any, path: Path) -> dict[str, Any]:
        tags = {"title": "Ролик"} if path.name == "video.mp4" else {"encoder": "Lavf61"}
        return {"format": {"tags": tags}, "streams": []}

    monkeypatch.setattr(ffmpeg.FFmpeg, "probe", probe)
    job = _job()
    res = runner.invoke(app, ["metadata", job.id, "1"])
    assert res.exit_code == 0, res.output
    assert "Клип 1: чисто" in res.output and "убрано" in res.output and "Название" in res.output
    data = json.loads(runner.invoke(app, ["metadata", job.id, "1", "--json"]).output)
    assert data["counts"]["removed"] == 1 and data["counts"]["added"] == 1
    assert runner.invoke(app, ["metadata", job.id, "7"]).exit_code == 2


def test_delete_asks_and_removes(cli_env: dict[str, str], runner: CliRunner) -> None:
    job = _job()
    no = runner.invoke(app, ["delete", job.id], input="n\n")
    assert no.exit_code == 2 and job.job_dir.exists()
    res = runner.invoke(app, ["delete", job.id, "--yes"])
    assert res.exit_code == 0 and f"Задача {job.id} удалена" in res.output
    assert not job.job_dir.exists()
    assert runner.invoke(app, ["delete", job.id, "--yes"]).exit_code == 2
