"""Дашборд аккаунтов и прогрев: окно и CLI (#184, #185)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import dashboard
from reelsclipper.cli import app as cli_app
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import IgAccount, IgAccountType, PublicationStatus
from reelsclipper.publisher import queue_job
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


def _second(store: Store, days: int = 60) -> IgAccount:
    return store.upsert_account(
        IgAccount(
            ig_user_id="17841499999999999",
            username="second",
            account_type=IgAccountType.MEDIA_CREATOR,
            token_issued_at=NOW - timedelta(hours=1),
            token_expires_at=NOW + timedelta(days=days),
        )
    )


def test_empty_dashboard(gui: dict[str, Any]) -> None:
    r = call(gui["app"], "GET", "/api/dashboard")
    assert r.status == 200 and r.json["accounts"] == []


def test_dashboard_rows_sorted_by_health_with_queue_and_meta_limit(gui: dict[str, Any]) -> None:
    s = gui["settings"]
    with Store(s.db_path) as store:
        connect(store)
        weak = _second(store, days=3)  # токен скоро истечёт: warn
        queue_job(store, s, prepared_job(store, s, (90, 80)), NOW, account_id=weak.id)
    data = call(gui["app"], "GET", "/api/dashboard").json
    names = [a["username"] for a in data["accounts"]]
    assert names == ["second", "kirill_reels"]  # проблемный выше
    second = data["accounts"][0]
    assert second["level"] == "warn"
    assert second["queue"]["queued"] == 2 and second["queue"]["next_slot_at"]
    assert second["meta_limit"]["total"] == 50 and second["meta_limit"]["used"] == 0
    assert second["analytics"]["reels"] == 0 and second["analytics"]["views"] is None
    assert second["warmup"] is None
    assert data["totals"]["accounts"] == 2 and data["totals"]["attention"] == 1
    assert data["totals"]["queued"] == 2


def test_meta_limit_warns_when_plan_is_close_to_50() -> None:
    assert dashboard._meta_limit(10, 5)["level"] == "ok"
    assert dashboard._meta_limit(30, 15)["level"] == "warn"
    assert dashboard._meta_limit(40, 11)["level"] == "bad"


def test_analytics_from_saved_stats(gui: dict[str, Any]) -> None:
    s = gui["settings"]
    with Store(s.db_path) as store:
        connect(store)
        queue_job(store, s, prepared_job(store, s, (90,)), NOW)
        (pub,) = store.list_publications()
        store.update_publication(
            pub.id,
            status=PublicationStatus.PUBLISHED,
            media_id="m1",
            published_at=NOW - timedelta(days=1),
        )
        store.save_media_stats({"m1": {"likes": 7, "comments": 2, "views": 120}}, NOW)
    a = call(gui["app"], "GET", "/api/dashboard").json["accounts"][0]["analytics"]
    assert a["reels"] == 1 and a["views"] == 120 and a["avg_views"] == 120
    assert a["likes"] == 7 and a["comments"] == 2


def test_warmup_api_start_validate_stop(gui: dict[str, Any]) -> None:
    s = gui["settings"]
    with Store(s.db_path) as store:
        acc = connect(store)
    bad = call(gui["app"], "PUT", f"/api/ig/{acc.id}/warmup", {"start": 1, "target": 99, "days": 7})
    assert bad.status == 400
    junk = call(gui["app"], "PUT", f"/api/ig/{acc.id}/warmup", {"start": "x"})
    assert junk.status == 400
    assert (
        call(gui["app"], "PUT", "/api/ig/999/warmup", {"start": 1, "target": 2, "days": 3}).status
        == 404
    )
    ok = call(gui["app"], "PUT", f"/api/ig/{acc.id}/warmup", {"start": 1, "target": 3, "days": 3})
    assert ok.status == 200
    w = ok.json["warmup"]
    assert (
        w["cap_today"] == 1
        and w["target"] == 3
        and [d["cap"] for d in w["next_days"]][:3] == [1, 2, 3]
    )
    gone = call(gui["app"], "DELETE", f"/api/ig/{acc.id}/warmup")
    assert gone.status == 200 and gone.json["warmup"] is None


def test_cli_warmup_and_dashboard(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REELSCLIPPER_DATA_DIR", str(settings.data_dir))
    with Store(settings.db_path) as store:
        connect(store)
    runner = CliRunner()
    out = runner.invoke(
        cli_app, ["warmup", "start", "--start", "1", "--target", "2", "--days", "4"]
    )
    assert out.exit_code == 0 and "прогрев запущен" in out.output
    bad = runner.invoke(cli_app, ["warmup", "start", "--target", "40"])
    assert bad.exit_code == 2
    st = runner.invoke(cli_app, ["warmup", "status"])
    assert st.exit_code == 0 and "из 4" in st.output
    dash = runner.invoke(cli_app, ["dashboard"])
    assert dash.exit_code == 0 and "@kirill_reels" in dash.output and "лимит Meta" in dash.output
    stop = runner.invoke(cli_app, ["warmup", "stop"])
    assert "остановлен" in stop.output
