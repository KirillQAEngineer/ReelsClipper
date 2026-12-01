"""Скачивание готового Reel и сырого клипа (фича 005, US1, FR-001–FR-004)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from reelsclipper import exports
from reelsclipper.config import Settings
from reelsclipper.store import Store
from tests.publish_helpers import prepared_job


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _with_raw_clip(job_dir: Path, index: int) -> Path:
    clip = job_dir / "clips" / f"clip_{index:02d}_{index:08x}.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(b"raw" * 100)
    return clip


def test_export_reel_and_raw(store: Store, settings: Settings, tmp_path: Path) -> None:
    job = prepared_job(store, settings)
    raw = _with_raw_clip(job.job_dir, 2)
    dest = tmp_path / "Downloads"

    done = exports.export(job, 2, "reel", dest)
    reel = job.job_dir / "publish" / "reel_02_00000002.mp4"
    assert done.path == dest / f"{job.id}_02_reel.mp4"
    assert _sha(done.path) == _sha(reel) and done.size_bytes == reel.stat().st_size

    again = exports.export(job, 2, "reel", dest)
    assert again.path.name == f"{job.id}_02_reel (2).mp4"
    assert _sha(done.path) == _sha(reel)  # первый файл не перезаписан

    raw_done = exports.export(job, 2, "raw", dest)
    assert _sha(raw_done.path) == _sha(raw)
    assert not list(dest.glob("*.part"))
    events = [
        json.loads(line)
        for line in (job.job_dir / "job.log").read_text("utf-8").splitlines()
        if '"export.done"' in line
    ]
    assert [e["variant"] for e in events] == ["reel", "reel", "raw"]


def test_export_errors(store: Store, settings: Settings, tmp_path: Path) -> None:
    job = prepared_job(store, settings)
    with pytest.raises(exports.ExportError, match="ещё не подготовлен"):
        exports.export(job, 7, "reel", tmp_path)
    with pytest.raises(exports.ExportError, match="Файла Reel 1 нет"):
        exports.export(job, 1, "raw", tmp_path)  # сырого клипа на диске нет
    with pytest.raises(exports.ExportError) as err:
        exports.export(job, 1, "gif", tmp_path)  # type: ignore[arg-type]
    assert err.value.status == 400


def test_default_folder_is_downloads(
    store: Store, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exports, "downloads_dir", lambda: tmp_path / "dl")
    job = prepared_job(store, settings)
    assert exports.export(job, 1).path.parent == tmp_path / "dl"
