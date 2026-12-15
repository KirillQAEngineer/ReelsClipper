"""Один клип в несколько аккаунтов: окно, воркер и CLI (#144)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import services, worker
from reelsclipper.cli import app as cli_app
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import IgAccount, IgAccountType
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW, connect, prepared_job


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> Iterator[dict[str, Any]]:
    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=lambda argv: os.getpid(),
        client_factory=lambda *a, **kw: FakeInstagram(),
        now=lambda: NOW,
        workdir=tmp_path,
    )
    yield {"app": make_app(ctx), "settings": settings}


def _second(store: Store) -> IgAccount:
    return store.upsert_account(
        IgAccount(
            ig_user_id="17841499999999999",
            username="second",
            account_type=IgAccountType.MEDIA_CREATOR,
            token_issued_at=NOW - timedelta(hours=1),
            token_expires_at=NOW + timedelta(days=60),
        )
    )


def test_also_endpoint_validates_and_dedupes(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with Store(gui["settings"].db_path) as s:
        job = prepared_job(s, gui["settings"], (50,))
        first = connect(s, NOW)
        (pub,) = services.queue_add(s, gui["settings"], job, NOW, None, first.id)
        other = _second(s)
    url = f"/api/queue/{pub.id}/also"
    assert call(app, "POST", url, {}).status == 400
    assert call(app, "POST", url, {"account_id": True}).status == 400
    assert call(app, "POST", url, {"account_id": 999}).status == 404
    assert call(app, "POST", url, {"account_id": first.id}).status == 409
    started = call(app, "POST", url, {"account_id": other.id})
    assert started.status == 202 and started.json["worker"]["op"] == "also"
    again = call(app, "POST", url, {"account_id": other.id})
    assert again.json["worker"]["id"] == started.json["worker"]["id"]
    assert call(app, "POST", "/api/queue/999/also", {"account_id": other.id}).status == 422


def test_also_worker_argv_and_not_light() -> None:
    assert worker.cli_args("also", {"pub": 3, "account": 2}, "job") == ["queue", "also", "3", "2"]
    assert "also" not in worker.LIGHT_OPS


def test_cli_also_unknown_publication(cli_env: dict[str, str]) -> None:
    res = CliRunner().invoke(cli_app, ["queue", "also", "999", "@nobody"])
    assert res.exit_code != 0
