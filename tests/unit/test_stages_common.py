from __future__ import annotations

import json
from pathlib import Path

from reelsclipper.errors import SourceRejected, disk_full_message, fmt_duration
from reelsclipper.models import Job, Signals, Stage
from reelsclipper.stages import (
    STAGE_OUTPUTS,
    atomic_move,
    atomic_write_json,
    atomic_write_text,
    commit_tmp,
    read_json,
    relative_outputs,
    required_outputs,
    tmp_target,
)


def _job(tmp_path: Path) -> Job:
    return Job(id="20261129-190512-a1b2c3", url="u", job_dir=tmp_path / "job")


def test_stage_outputs_table_covers_all_stages() -> None:
    assert set(STAGE_OUTPUTS) == set(Stage)
    assert STAGE_OUTPUTS[Stage.DOWNLOAD] == (
        "source/video.mp4",
        "source/info.json",
        "source/source.json",
    )


def test_required_and_relative_outputs(tmp_path: Path) -> None:
    job = _job(tmp_path)
    paths = required_outputs(job, Stage.ANALYZE)
    assert paths[0] == job.job_dir / "analysis/transcript.json"
    job.job_dir.mkdir()
    assert relative_outputs(job, paths) == ["analysis/transcript.json", "analysis/signals.json"]


def test_atomic_writes_leave_no_tmp(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b.json"
    atomic_write_json(target, {"ключ": "значение"})
    assert read_json(target) == {"ключ": "значение"}
    atomic_write_json(target, Signals(speech_ratio=0.5))
    assert read_json(target)["speech_ratio"] == 0.5
    atomic_write_json(target, [1, 2])
    assert json.loads(target.read_text()) == [1, 2]
    atomic_write_text(tmp_path / "r.md", "# Отчёт")
    assert (tmp_path / "r.md").read_text(encoding="utf-8") == "# Отчёт"
    assert not list(tmp_path.rglob("*.tmp"))


def test_atomic_move_and_tmp_target(tmp_path: Path) -> None:
    src = tmp_path / "src.mp4"
    src.write_bytes(b"data")
    dest = atomic_move(src, tmp_path / "clips" / "clip_01_deadbeef.mp4")
    assert dest.read_bytes() == b"data" and not src.exists()

    final = tmp_path / "work" / "clip_01.mp4"
    tmp = tmp_target(final)
    assert tmp.name == "clip_01.tmp.mp4" and not final.exists()
    tmp.write_bytes(b"x")
    commit_tmp(tmp, final)
    assert final.read_bytes() == b"x" and not tmp.exists()


def test_rejection_texts() -> None:
    assert str(SourceRejected.too_short(192)) == "Ролик слишком короткий: 3:12. Нужно от 5 минут."
    assert str(SourceRejected.too_long(13205)) == "Ролик слишком длинный: 3:40:05. Максимум 3 часа."
    assert str(SourceRejected.playlist()).startswith("Это плейлист.")
    assert "прямой эфир" in str(SourceRejected.live())
    assert "входа в аккаунт" in str(SourceRejected.login_required())
    assert str(SourceRejected.geo_blocked()) == "Ролик недоступен в твоём регионе."
    assert str(SourceRejected.not_found()) == "Ролик удалён или ссылка неверная."
    assert disk_full_message("/v").startswith("Закончилось место на диске в /v.")
    assert fmt_duration(59.6) == "1:00"
