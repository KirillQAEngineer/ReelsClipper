"""Настройки из окна: запись .env (data-model.md › SettingsPatch, FR-018)."""

from __future__ import annotations

from pathlib import Path

import pytest

from reelsclipper import envfile


def test_updates_existing_and_appends_new_keeping_other_lines(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "# мои настройки\nREELSCLIPPER_PUBLISH_TIMES=18:00\nOTHER=1\n"
        "REELSCLIPPER_IG_ACCESS_TOKEN=secret\n",
        encoding="utf-8",
    )
    envfile.write_patch(env, {"publish_times": ["09:30", "19:00"], "auto_queue": True})
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# мои настройки"
    assert "REELSCLIPPER_PUBLISH_TIMES=09:30,19:00" in lines
    assert "OTHER=1" in lines
    assert "REELSCLIPPER_IG_ACCESS_TOKEN=secret" in lines
    assert lines[-1] == "REELSCLIPPER_AUTO_QUEUE=true"


def test_creates_file_and_quotes_paths_with_spaces(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    envfile.write_patch(env, {"jobs_dir": str(tmp_path / "Мои видео")})
    assert f'REELSCLIPPER_JOBS_DIR="{tmp_path / "Мои видео"}"' in env.read_text("utf-8")


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"publish_times": ["25:00"]}, "publish_times"),
        ({"publish_times": ["09:00", "12:00", "15:00", "18:00"]}, "publish_times"),
        ({"publish_times": []}, "publish_times"),
        ({"timezone": "Europe/Moscow"}, "timezone"),  # окно пояс не пишет (фича 005, R9)
        ({"schedule": '[{"time": "25:00"}]'}, "schedule"),
        ({"whisper_model": "huge"}, "whisper_model"),
        ({"ig_access_token": "x"}, "ig_access_token"),
    ],
)
def test_invalid_patch_is_rejected_and_file_untouched(
    tmp_path: Path, patch: dict[str, object], field: str
) -> None:
    env = tmp_path / ".env"
    env.write_text("REELSCLIPPER_PUBLISH_TIMES=18:00\n", encoding="utf-8")
    with pytest.raises(envfile.SettingsError) as err:
        envfile.write_patch(env, patch)
    assert err.value.field == field
    assert env.read_text(encoding="utf-8") == "REELSCLIPPER_PUBLISH_TIMES=18:00\n"


def test_hashtags_are_normalized_by_settings(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    envfile.write_patch(env, {"hashtags": ["reels", "мотивация"]})
    assert "REELSCLIPPER_HASHTAGS=reels,мотивация" in env.read_text("utf-8")


def test_schedule_written_as_json_and_timezone_dropped(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("REELSCLIPPER_TIMEZONE=Asia/Bangkok\nOTHER=1\n", encoding="utf-8")
    raw = '[{"time": "18:00", "kind": "weekdays", "days": [1, 3]}]'
    envfile.write_patch(env, {"schedule": raw}, drop=(envfile.TIMEZONE_ENV,))
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines == ["OTHER=1", f"REELSCLIPPER_SCHEDULE='{raw}'"]
