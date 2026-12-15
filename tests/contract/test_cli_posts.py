"""Команды карусели и фото-сторис (этап 3, B3, #154)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.models import PostStatus
from reelsclipper.store import Store
from tests.cli_fixtures import cli_env as cli_env
from tests.cli_fixtures import runner as runner
from tests.publish_helpers import connect


@pytest.fixture
def photos(tmp_path: Path) -> list[Path]:
    out = []
    for name in ("a.jpg", "b.png"):
        p = tmp_path / name
        p.write_bytes(b"x")
        out.append(p)
    return out


def _connect() -> None:
    settings = load_settings()
    with Store(settings.db_path) as store:
        connect(store)


def test_add_list_retry_remove(
    cli_env: dict[str, str], runner: CliRunner, photos: list[Path]
) -> None:
    _connect()
    res = runner.invoke(
        app,
        [
            "queue",
            "add-carousel",
            *map(str, photos),
            "--caption",
            "{Да|Нет}",
            "--at",
            "01.01.2027 18:00",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Карусель 1" in res.output and "01.01 18:00" in res.output

    listing = runner.invoke(app, ["posts"])
    assert (
        "карусель" in listing.output and "queued" in listing.output and "файлов 2" in listing.output
    )

    one = runner.invoke(app, ["queue", "add-carousel", str(photos[0])])
    assert one.exit_code == 2 and "от 2 до 10" in one.output

    story = runner.invoke(app, ["queue", "add-photo-story", str(photos[0])])
    assert story.exit_code == 0 and "Фото-сторис 2" in story.output

    assert runner.invoke(app, ["posts", "retry", "1"]).exit_code == 5  # не упавший
    now = runner.invoke(app, ["posts", "now", "1"])
    assert now.exit_code == 0

    settings = load_settings()
    with Store(settings.db_path) as store:
        store.update_post(1, status=PostStatus.FAILED, error="x")
    assert runner.invoke(app, ["posts", "retry", "1"]).exit_code == 0

    assert runner.invoke(app, ["posts", "remove", "1"]).exit_code == 0
    with Store(settings.db_path) as store:
        assert [p.id for p in store.list_posts()] == [2]
    assert runner.invoke(app, ["posts", "retry", "99"]).exit_code == 2


def test_unknown_account_and_bad_time(
    cli_env: dict[str, str], runner: CliRunner, photos: list[Path]
) -> None:
    _connect()
    bad = runner.invoke(app, ["queue", "add-carousel", *map(str, photos), "--account", "@nobody"])
    assert bad.exit_code == 2
    when = runner.invoke(app, ["queue", "add-carousel", *map(str, photos), "--at", "вчера"])
    assert when.exit_code == 2
