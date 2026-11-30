from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from reelsclipper.config import Settings, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in list(__import__("os").environ):
        if var.startswith("REELSCLIPPER_"):
            monkeypatch.delenv(var)
    monkeypatch.chdir(tmp_path)  # чтобы не подхватить чужой .env


def test_defaults_match_contract() -> None:
    s = Settings()
    assert s.jobs_dir.name == "ReelsClipper"
    assert s.whisper_model == "small"
    assert s.whisper_device == "auto"
    assert s.llm_model == "qwen2.5:3b"
    assert s.ollama_host == "http://127.0.0.1:11434"
    assert s.notify is True
    assert (s.min_source_s, s.max_source_s, s.clip_min_s, s.clip_max_s) == (
        300,
        10_800,
        30,
        60,
    )
    assert s.db_path == s.data_dir / "reelsclipper.db"
    assert s.models_dir == s.data_dir / "models"


def test_reads_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REELSCLIPPER_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("REELSCLIPPER_WHISPER_MODEL", "medium")
    monkeypatch.setenv("REELSCLIPPER_WHISPER_DEVICE", "cuda")
    monkeypatch.setenv("REELSCLIPPER_NOTIFY", "false")
    s = Settings()
    assert s.jobs_dir == tmp_path / "jobs"
    assert s.whisper_model == "medium"
    assert s.whisper_device == "cuda"
    assert s.notify is False


def test_reads_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "REELSCLIPPER_LLM_MODEL=qwen2.5:7b\nREELSCLIPPER_DATA_DIR=/tmp/rc-data\n",
        encoding="utf-8",
    )
    s = Settings()
    assert s.llm_model == "qwen2.5:7b"
    assert s.data_dir == Path("/tmp/rc-data")


def test_env_beats_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("REELSCLIPPER_WHISPER_MODEL=tiny\n", encoding="utf-8")
    monkeypatch.setenv("REELSCLIPPER_WHISPER_MODEL", "base")
    assert Settings().whisper_model == "base"


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_llm_model_means_no_llm(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("REELSCLIPPER_LLM_MODEL", value)
    assert Settings().llm_model is None


@pytest.mark.parametrize(
    "host",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "http://[::1]:11434",
        "localhost:11434",
    ],
)
def test_local_ollama_accepted(host: str) -> None:
    assert Settings(ollama_host=host).ollama_host == host


@pytest.mark.parametrize(
    "host",
    [
        "http://192.168.1.10:11434",
        "https://api.example.com",
        "http://10.0.0.1",
        "http://localhost.evil.com:11434",
    ],
)
def test_remote_ollama_rejected(host: str) -> None:
    with pytest.raises(ValidationError, match="локальным адресом"):
        Settings(ollama_host=host)


def test_remote_ollama_rejected_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_OLLAMA_HOST", "http://8.8.8.8:11434")
    with pytest.raises(ValidationError):
        Settings()


def test_thresholds_overridable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_MIN_SOURCE_S", "10")
    monkeypatch.setenv("REELSCLIPPER_CLIP_MIN_S", "3")
    s = Settings(max_source_s=100, clip_max_s=6)
    assert (s.min_source_s, s.max_source_s, s.clip_min_s, s.clip_max_s) == (10, 100, 3, 6)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_source_s": 500, "max_source_s": 400},
        {"clip_min_s": 70, "clip_max_s": 60},
        {"clip_min_s": 0},
    ],
)
def test_inconsistent_thresholds_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        Settings(**kwargs)  # type: ignore[arg-type]


def test_load_settings_overrides_ignore_none(tmp_path: Path) -> None:
    s = load_settings(jobs_dir=tmp_path, whisper_model=None)
    assert s.jobs_dir == tmp_path
    assert s.whisper_model == "small"


# --- Публикация (фича 002, data-model.md › Schedule) -------------------------------


def test_publish_defaults() -> None:
    s = Settings()
    assert s.publish_times == ["18:00"]
    assert s.catchup_gap_min == 60
    assert s.auto_queue is False
    assert s.hashtags == []
    assert s.ig_api_version == "v23.0"
    assert s.ig_access_token is None
    assert s.tz.key == s.timezone
    assert s.publish_lock == s.data_dir / "publish.lock"


def test_publish_times_parsed_and_sorted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_PUBLISH_TIMES", "20:30, 9:05")
    s = Settings()
    assert s.publish_times == ["09:05", "20:30"]
    assert [t.hour for t in s.slot_times] == [9, 20]


@pytest.mark.parametrize(
    "value",
    ["8:00,9:00,10:00,11:00", "18:00,18:00", "25:00", "18-00", ""],
)
def test_publish_times_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("REELSCLIPPER_PUBLISH_TIMES", value)
    with pytest.raises(ValidationError):
        Settings()


def test_catchup_gap_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_CATCHUP_GAP_MIN", "10")
    with pytest.raises(ValidationError):
        Settings()


def test_hashtags_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_HASHTAGS", "#Reels, Подкаст ,reels, мой тег")
    assert Settings().hashtags == ["reels", "подкаст", "мой_тег"]


def test_unknown_timezone_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_TIMEZONE", "Mars/Olympus")
    with pytest.raises(ValidationError):
        Settings()


def test_token_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_IG_ACCESS_TOKEN", "IGAAsecret123")
    s = Settings()
    assert s.ig_access_token is not None
    assert s.ig_access_token.get_secret_value() == "IGAAsecret123"
    assert "IGAAsecret123" not in repr(s)
