"""Обновление в HTTP API окна (этап 3, A6, issue #153)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import updater
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW


class FakeGit:
    def __init__(self) -> None:
        self.behind = 2
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if args[0] == "uv":
            return subprocess.CompletedProcess(args, 0, "", "")
        sub = args[1]
        out = {
            "rev-parse": "true" if "--is-inside-work-tree" in args else "main",
            "fetch": "",
            "rev-list": str(self.behind),
            "log": "новое 2\nновое 1" if self.behind else "",
            "status": "",
            "pull": "",
        }[sub]
        if sub == "pull":
            self.behind = 0
        return subprocess.CompletedProcess(args, 0, out, "")


@pytest.fixture
def gui(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(updater.shutil, "which", lambda name: "uv")
    fake = FakeGit()
    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        now=lambda: NOW,
        workdir=tmp_path,
        update_dir=tmp_path,
        update_run=fake,
    )
    return {"app": make_app(ctx), "fake": fake, "settings": settings}


def test_update_flow(gui: dict[str, Any]) -> None:
    app = gui["app"]
    first = call(app, "GET", "/api/update").json
    assert first["state"] == "unavailable" and first["stale"] is True  # ещё не проверялось

    checked = call(app, "POST", "/api/update/check").json
    assert checked["state"] == "behind" and checked["behind"] == 2
    assert checked["commits"] == ["новое 2", "новое 1"] and checked["stale"] is False

    cached = call(app, "GET", "/api/update").json
    assert cached["state"] == "behind" and cached["stale"] is False

    done = call(app, "POST", "/api/update/apply").json
    assert done["state"] == "up_to_date" and done["restart"] is True
    again = call(app, "POST", "/api/update/apply").json
    assert again["restart"] is False


def test_update_apply_refused_gives_409_and_needs_token(gui: dict[str, Any]) -> None:
    from reelsclipper.locks import try_lock
    from reelsclipper.worker import heavy_lock_path

    app = gui["app"]
    with try_lock(heavy_lock_path(gui["settings"].data_dir)) as got:
        assert got
        resp = call(app, "POST", "/api/update/apply")
    assert resp.status == 409 and "тяжёлая работа" in resp.json["error"]
    assert call(app, "GET", "/api/update", token="wrong").status == 403
