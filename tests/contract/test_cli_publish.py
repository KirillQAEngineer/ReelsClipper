"""Контракт команд ig, queue и publish --due (contracts/cli.md фичи 002)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from reelsclipper.config import Settings, load_settings
from reelsclipper.errors import IgAuthError
from reelsclipper.models import IgAccountStatus, PublicationStatus
from reelsclipper.publisher import publish_lock
from reelsclipper.stages import Adapters
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, MemoryKeyring
from tests.publish_helpers import GOOD_PROBE, NOW, SECRET_TOKEN, connect, prepared_job

S = PublicationStatus
SLOT1 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


class _Probe:
    def probe(self, path: Path) -> dict[str, Any]:
        return GOOD_PROBE


@pytest.fixture
def ig(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> FakeInstagram:
    fake = FakeInstagram()
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: fake)
    monkeypatch.setattr(cli, "make_adapters", lambda settings: Adapters(ffmpeg=_Probe()))
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    return fake


@pytest.fixture
def cfg(cli_env: dict[str, str]) -> Settings:
    return load_settings()


@pytest.fixture
def db(cfg: Settings) -> Iterator[Store]:
    with Store(cfg.db_path) as s:
        yield s


def _run(runner: CliRunner, *args: str, input: str | None = None) -> Any:
    return runner.invoke(cli.app, list(args), input=input)


# --- ig ---------------------------------------------------------------------------------


def test_ig_login_hidden_prompt_stores_token(
    runner: CliRunner,
    ig: FakeInstagram,
    db: Store,
    memory_keyring: MemoryKeyring,
) -> None:
    result = _run(runner, "ig", "login", input=SECRET_TOKEN + "\n")
    assert result.exit_code == 0, result.output
    assert "Подключён @kirill_reels (Creator), доступ до 30.01.2027" in result.output
    assert SECRET_TOKEN not in result.output
    account = db.get_account()
    assert account is not None and account.ig_user_id == ig.user_id
    # Фича 005: у каждого аккаунта свой ключ в хранилище.
    assert memory_keyring.data[("reelsclipper", f"instagram:{ig.user_id}")] == SECRET_TOKEN


def test_ig_login_rejects_personal_account(runner: CliRunner, ig: FakeInstagram) -> None:
    ig.account_type = "PERSONAL"
    result = _run(runner, "ig", "login", "--token", SECRET_TOKEN)
    assert result.exit_code == 2
    assert "Аккаунт @kirill_reels личный. Переключи его на Business или Creator" in result.output


def test_ig_login_bad_token(runner: CliRunner, ig: FakeInstagram) -> None:
    ig.auth_error = IgAuthError("Invalid OAuth access token", 190)
    result = _run(runner, "ig", "login", "--token", SECRET_TOKEN)
    assert result.exit_code == 5
    assert "Токен не подошёл" in result.output


def test_ig_login_resumes_paused_queue(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
) -> None:
    job = prepared_job(db, cfg)
    assert _run(runner, "queue", "add", job.id).exit_code == 0
    for p in db.list_publications():
        db.update_publication(p.id, status=S.PAUSED)
    result = _run(runner, "ig", "login", "--token", SECRET_TOKEN)
    assert result.exit_code == 0
    assert "Очередь снята с паузы: 3 публикаций." in result.output
    assert {p.status for p in db.list_publications()} == {S.QUEUED}


def test_ig_status_codes(
    runner: CliRunner,
    ig: FakeInstagram,
    db: Store,
) -> None:
    result = _run(runner, "ig", "status")
    assert result.exit_code == 5 and "Instagram не подключён" in result.output
    assert _run(runner, "ig", "login", "--token", SECRET_TOKEN).exit_code == 0
    result = _run(runner, "ig", "status")
    assert result.exit_code == 0, result.output
    assert "Квота за сутки: 0 из 100" in result.output
    ig.auth_error = IgAuthError("нет права", 10)
    assert _run(runner, "ig", "status").exit_code == 5


def test_ig_logout_pauses(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
    memory_keyring: MemoryKeyring,
) -> None:
    assert _run(runner, "ig", "login", "--token", SECRET_TOKEN).exit_code == 0
    job = prepared_job(db, cfg)
    _run(runner, "queue", "add", job.id)
    result = _run(runner, "ig", "logout")
    assert result.exit_code == 0 and "Очередь на паузе: 3 публикаций." in result.output
    assert not memory_keyring.data
    account = db.get_account()
    assert account is not None and account.status == IgAccountStatus.REVOKED
    assert _run(runner, "ig", "status").exit_code == 5


# --- queue ------------------------------------------------------------------------------


def test_queue_add_list_and_repeat(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
) -> None:
    job = prepared_job(db, cfg)
    result = _run(runner, "queue", "add", job.id)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].startswith("№   Когда (местное)")
    assert "01.12 18:00" in lines[1] and job.id in lines[1] and "в очереди" in lines[1]
    assert "Хук номер 2" in lines[1]

    assert lines[-1] == "Автозапуск публикации не установлен: reelsclipper scheduler install"

    again = _run(runner, "queue", "add", job.id)
    assert again.exit_code == 0 and again.output.strip() == "Задача уже в очереди."

    listed = _run(runner, "queue")
    assert listed.exit_code == 0 and len(listed.output.splitlines()) == 4
    data = json.loads(_run(runner, "queue", "list", "--json").output)
    assert [d["clip_index"] for d in data] == [2, 3, 1]


def test_queue_add_unprepared_job(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
) -> None:
    job = db.create_job("https://youtu.be/x", cfg.jobs_dir)
    result = _run(runner, "queue", "add", job.id)
    assert result.exit_code == 2
    assert f"Сначала подготовь задачу: reelsclipper stage prepare {job.id}" in result.output


@pytest.mark.parametrize(
    ("when", "expected"),
    [("05.12 19:30", "05.12 19:30"), ("2026-12-06 10:00", "06.12 10:00"), ("+2d", "03.12 15:00")],
)
def test_queue_move_formats(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
    when: str,
    expected: str,
) -> None:
    job = prepared_job(db, cfg, (90,))
    _run(runner, "queue", "add", job.id)
    (pub,) = db.list_publications()
    result = _run(runner, "queue", "move", str(pub.id), *when.split())
    assert result.exit_code == 0, result.output
    assert f"перенесена на {expected}" in result.output


def test_queue_move_rejects_past_and_garbage(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
) -> None:
    job = prepared_job(db, cfg, (90,))
    _run(runner, "queue", "add", job.id)
    (pub,) = db.list_publications()
    past = _run(runner, "queue", "move", str(pub.id), "2026-11-01", "10:00")
    assert past.exit_code == 2 and "в прошлое" in past.output
    assert _run(runner, "queue", "move", str(pub.id), "завтра").exit_code == 2
    assert _run(runner, "queue", "move", "999", "+1d").exit_code == 2


def test_queue_remove_restore_retry(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
) -> None:
    job = prepared_job(db, cfg)
    _run(runner, "queue", "add", job.id)
    first = db.list_publications()[0]
    assert _run(runner, "queue", "remove", str(first.id)).exit_code == 0
    assert db.get_publication(first.id).status == S.REMOVED
    assert len(_run(runner, "queue").output.splitlines()) == 3
    assert _run(runner, "queue", "retry", str(first.id)).exit_code == 2
    result = _run(runner, "queue", "restore", str(first.id))
    assert result.exit_code == 0 and "04.12 18:00" in result.output  # в конец плана
    assert _run(runner, "queue", "restore", str(first.id)).exit_code == 2

    db.update_publication(first.id, status=S.FAILED, error="упало", attempts=3)
    assert _run(runner, "queue", "retry", str(first.id)).exit_code == 0
    pub = db.get_publication(first.id)
    assert pub.status == S.QUEUED and pub.attempts == 0 and pub.error is None


def test_queue_now_publishes_and_published_is_frozen(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
) -> None:
    job = prepared_job(db, cfg)
    _run(runner, "queue", "add", job.id)
    last = db.list_publications()[-1]
    result = _run(runner, "queue", "now", str(last.id))
    assert result.exit_code == 5  # аккаунт не подключён
    connect(db)
    import keyring

    keyring.set_password("reelsclipper", "instagram", SECRET_TOKEN)
    result = _run(runner, "queue", "now", str(last.id))
    assert result.exit_code == 0, result.output
    assert "Опубликовано: https://www.instagram.com/reel/" in result.output
    assert ig.published_count == 1
    others = [p for p in db.list_publications() if p.id != last.id]
    assert all(p.status == S.QUEUED for p in others)  # остальной план не сдвинут
    for cmd in (("remove",), ("move", "+1d"), ("now",)):
        assert _run(runner, "queue", cmd[0], str(last.id), *cmd[1:]).exit_code == 2


def test_queue_now_retries_transient_upload_error_itself(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """503 при загрузке: «сейчас» повторяет сам, без автопубликации (приёмка 003)."""
    from reelsclipper import cli
    from reelsclipper.errors import IgTransientError

    job = prepared_job(db, cfg)
    _run(runner, "queue", "add", job.id)
    pub = db.list_publications()[0]
    connect(db)
    import keyring

    keyring.set_password("reelsclipper", "instagram", SECRET_TOKEN)
    slept: list[float] = []
    monkeypatch.setattr(cli, "_sleep", slept.append)
    ig.fail["upload"] = IgTransientError("Instagram ответил HTTP 503")
    result = _run(runner, "queue", "now", str(pub.id))
    assert result.exit_code == 0, result.output
    assert "повтор в" in result.output and "Опубликовано:" in result.output
    assert slept == [60.0]
    assert ig.published_count == 1
    assert db.get_publication(pub.id).status == S.PUBLISHED


def test_queue_now_on_publication_waiting_for_retry(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Публикация застряла в «загрузке» с повтором: «сейчас» повторяет сразу."""
    from reelsclipper import cli
    from reelsclipper.errors import IgTransientError

    job = prepared_job(db, cfg)
    _run(runner, "queue", "add", job.id)
    pub = db.list_publications()[0]
    connect(db)
    import keyring

    keyring.set_password("reelsclipper", "instagram", SECRET_TOKEN)
    monkeypatch.setattr(cli, "_sleep", lambda s: None)
    # Как было на Mac: сбой загрузки, а повторять некому (автопубликация выключена).
    monkeypatch.setattr(cli, "NOW_RETRIES", 0)
    ig.fail["upload"] = IgTransientError("Instagram ответил HTTP 503")
    assert _run(runner, "queue", "now", str(pub.id)).exit_code == 1
    stuck = db.get_publication(pub.id)
    assert stuck.status == S.UPLOADING and stuck.next_attempt_at is not None
    monkeypatch.setattr(cli, "NOW_RETRIES", 2)
    result = _run(runner, "queue", "now", str(pub.id))
    assert result.exit_code == 0, result.output
    assert db.get_publication(pub.id).status == S.PUBLISHED
    assert ig.published_count == 1


# --- publish ----------------------------------------------------------------------------


def test_publish_due_runs_and_respects_lock(
    runner: CliRunner,
    ig: FakeInstagram,
    cfg: Settings,
    db: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import keyring

    job = prepared_job(db, cfg, (90,))
    _run(runner, "queue", "add", job.id)
    connect(db)
    keyring.set_password("reelsclipper", "instagram", SECRET_TOKEN)

    assert _run(runner, "publish", "--due").exit_code == 0
    assert ig.published_count == 0  # слот ещё не наступил

    monkeypatch.setattr(cli, "_now", lambda: SLOT1 + timedelta(minutes=1))
    with publish_lock(cfg.publish_lock) as held:
        assert held
        busy = _run(runner, "publish", "--due")
        assert busy.exit_code == 0 and busy.output == ""
    assert ig.published_count == 0

    result = _run(runner, "publish", "--due")
    assert result.exit_code == 0 and result.output == ""
    assert ig.published_count == 1
    log = (cfg.data_dir / "publish.log").read_text(encoding="utf-8")
    assert "publish.done" in log and SECRET_TOKEN not in log


def test_publish_without_due_flag(runner: CliRunner, ig: FakeInstagram) -> None:
    assert _run(runner, "publish").exit_code == 2


def test_publish_due_without_db_is_silent(runner: CliRunner, ig: FakeInstagram) -> None:
    result = _run(runner, "publish", "--due")
    assert result.exit_code == 0 and result.output == ""


def test_queue_add_clips_and_publish_flag(
    runner: CliRunner, ig: FakeInstagram, cfg: Settings, db: Store
) -> None:
    """Фича 004, US6: ``queue add --clips`` и отметка ``caption --no-publish``."""
    from reelsclipper.models import CaptionEntry, Captions
    from reelsclipper.stages import atomic_write_json

    job = prepared_job(db, cfg)
    caps = Captions(clips=[CaptionEntry(index=i, hook=f"Хук {i}", text="Текст") for i in (1, 2, 3)])
    atomic_write_json(job.job_dir / "publish" / "captions.json", caps)
    res = _run(runner, "caption", job.id, "2", "--no-publish")
    assert res.exit_code == 0 and "не публикуется" in res.output
    assert _run(runner, "queue", "add", job.id, "--clips", "7").exit_code != 0
    assert _run(runner, "queue", "add", job.id, "--clips", "3").exit_code == 0
    assert [p.clip_index for p in db.job_publications(job.id)] == [3]
    assert _run(runner, "queue", "add", job.id).exit_code == 0
    assert sorted(p.clip_index for p in db.job_publications(job.id)) == [1, 3]


def test_ig_login_moves_default_templates_to_account(
    runner: CliRunner, ig: FakeInstagram, cfg: Settings, db: Store
) -> None:
    """Фича 004, US5: шаблоны до подключения переходят к первому аккаунту, задачи тоже."""
    from reelsclipper import templates

    templates.ensure_templates(db, cfg)
    templates.save(db, cfg, {"name": "Подкаст"})
    job = db.create_job("https://youtu.be/x", cfg.jobs_dir)
    assert job.account_key == "default"
    assert _run(runner, "ig", "login", "--token", SECRET_TOKEN).exit_code == 0
    key = f"ig:{ig.user_id}"
    names = sorted(t.name for t in db.list_templates(key))
    assert names == ["Подкаст", "Стандартный"] and db.list_templates("default") == []
    assert db.get_job(job.id).account_key == key
    assert db.default_template(key).name == "Стандартный"
    # Повторный вход не дублирует и не теряет шаблоны.
    assert _run(runner, "ig", "login", "--token", SECRET_TOKEN).exit_code == 0
    assert len(db.list_templates(key)) == 2
