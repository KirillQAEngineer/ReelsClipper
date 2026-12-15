"""Вкладка TikTok в HTTP API окна (спека #162, тикет #166)."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import services
from reelsclipper.adapters.tiktok import Login, TikTokError
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import PublicationStatus, TtStatus
from reelsclipper.secrets import get_tt_account_token, get_tt_credentials
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW, connect, prepared_job

SECRET = "guiSecretValue1234567"
REFRESH = "rft.guiRefreshToken123456"


class FakeLoginClient:
    def profile(self) -> tuple[str, str]:
        return "OPEN9", "TikTok из окна"

    def close(self) -> None:
        pass


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> Iterator[dict[str, Any]]:
    settings = settings.model_copy(update={"timezone": "Europe/Moscow"})
    state: dict[str, Any] = {"login_error": None, "modes": []}

    def login(creds: Any, mode: str, port: int) -> Login:
        state["modes"].append(mode)
        if state["login_error"]:
            raise state["login_error"]
        return Login(REFRESH, "OPEN9", "user.info.basic")

    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=lambda argv: os.getpid(),
        client_factory=lambda *a, **kw: FakeInstagram(),
        now=lambda: NOW,
        workdir=tmp_path,
        tt_login=login,
        tt_client=lambda creds, on_refresh=None: FakeLoginClient(),
    )
    yield {"app": make_app(ctx), "settings": settings, "state": state, "ctx": ctx, "login": login}


def _store(g: dict[str, Any]) -> Store:
    return Store(g["settings"].db_path)


def _wait_login(app: Any, aid: int) -> dict[str, Any]:
    for _ in range(100):
        acc = next(a for a in call(app, "GET", "/api/tt").json["accounts"] if a["id"] == aid)
        if acc["login"] and acc["login"]["status"] != "waiting":
            return acc
        time.sleep(0.02)
    raise AssertionError("вход не завершился")


def test_keys_saved_and_never_returned(gui: dict[str, Any]) -> None:
    app = gui["app"]
    state = call(app, "GET", "/api/tt").json
    assert state["keys"] is False and state["redirect_uri"].endswith("/callback/")
    assert call(app, "PUT", "/api/tt/keys", {"client_key": "k"}).status == 422
    saved = call(app, "PUT", "/api/tt/keys", {"client_key": "k", "client_secret": SECRET})
    assert saved.status == 200 and saved.json["keys"] is True and SECRET not in saved.body.decode()
    assert get_tt_credentials(gui["settings"])[:2] == ("k", SECRET)
    assert call(app, "DELETE", "/api/tt/keys").json["keys"] is False


def test_login_requires_keys_and_binds_account(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
        ig_user = s.get_account().ig_user_id
    assert call(app, "POST", f"/api/ig/{aid}/tiktok", {}).status == 409
    call(app, "PUT", "/api/tt/keys", {"client_key": "k", "client_secret": SECRET})
    assert call(app, "POST", f"/api/ig/{aid}/tiktok", {"mode": "bogus"}).status == 422
    assert call(app, "POST", f"/api/ig/{aid}/tiktok", {"privacy": "bogus"}).status == 422
    started = call(app, "POST", f"/api/ig/{aid}/tiktok", {"mode": "direct"})
    assert started.status == 202
    acc = _wait_login(app, aid)
    assert acc["login"]["status"] == "done" and acc["name"] == "TikTok из окна"
    assert acc["mode"] == "direct" and acc["privacy"] == "SELF_ONLY" and acc["total"] == 15
    assert gui["state"]["modes"] == ["direct"]
    assert get_tt_account_token(gui["settings"], ig_user) == REFRESH


def test_login_error_is_reported(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
    call(app, "PUT", "/api/tt/keys", {"client_key": "k", "client_secret": SECRET})
    gui["state"]["login_error"] = TikTokError("Вход не завершён вовремя", "auth")
    call(app, "POST", f"/api/ig/{aid}/tiktok", {})
    acc = _wait_login(app, aid)
    assert acc["login"]["status"] == "error" and "вовремя" in acc["login"]["message"]
    assert acc["open_id"] is None


def test_mode_and_unlink(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
    assert call(app, "PUT", f"/api/ig/{aid}/tiktok/mode", {"mode": "direct"}).status == 422
    with _store(gui) as s:
        s.set_account_tiktok(aid, "OPEN1", "К", NOW)
    assert call(app, "PUT", f"/api/ig/{aid}/tiktok/mode", {"mode": "x"}).status == 422
    ok = call(app, "PUT", f"/api/ig/{aid}/tiktok/mode", {"mode": "direct", "privacy": "SELF_ONLY"})
    assert ok.json["accounts"][0]["mode"] == "direct"
    gone = call(app, "DELETE", f"/api/ig/{aid}/tiktok")
    assert gone.json["accounts"][0]["open_id"] is None
    assert call(app, "DELETE", "/api/ig/999/tiktok").status == 404


def test_queue_shows_tiktok_state_and_resend(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"], (50,))
        connect(s, NOW)
        (pub,) = services.queue_add(s, gui["settings"], job, NOW)
        s.update_publication(
            pub.id,
            status=PublicationStatus.PUBLISHED,
            media_id="1",
            published_at=NOW,
            permalink="https://x/y",
        )
    nolink = call(app, "POST", f"/api/queue/{pub.id}/tiktok")
    assert nolink.status == 409 and "нет TikTok" in nolink.json["error"]
    with _store(gui) as s:
        s.set_account_tiktok(s.get_account().id, "OPEN1", "К", NOW - timedelta(days=1))
        s.add_tt_post(pub.id, "OPEN1", "draft")
        post = s.get_tt_post(pub.id)
        s.update_tt_post(post.id, status=TtStatus.FAILED, error="сеть")
    rows = call(app, "GET", "/api/queue?all=1").json
    assert rows[0]["tiktok"]["status"] == "failed" and rows[0]["tiktok"]["error"] == "сеть"
    started = call(app, "POST", f"/api/queue/{pub.id}/tiktok")
    assert started.status == 202 and started.json["worker"]["op"] == "tt_send"
    again = call(app, "POST", f"/api/queue/{pub.id}/tiktok")
    assert again.json["worker"]["id"] == started.json["worker"]["id"]
    with _store(gui) as s:
        s.update_tt_post(post.id, status=TtStatus.SENT)
    sent = call(app, "GET", "/api/queue?all=1").json[0]["tiktok"]
    assert sent["label"] == "в TikTok" and sent["mode"] == "draft"


def test_unlink_during_login_cancels_it(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
        ig_user = s.get_account().ig_user_id
    call(app, "PUT", "/api/tt/keys", {"client_key": "k", "client_secret": SECRET})
    gate = threading.Event()
    real = gui["login"]

    def slow(creds: Any, mode: str, port: int) -> Login:
        gate.wait(5)
        return real(creds, mode, port)

    gui["ctx"].tt_login = slow
    call(app, "POST", f"/api/ig/{aid}/tiktok", {})
    call(app, "DELETE", f"/api/ig/{aid}/tiktok")  # отвязка, пока вход ещё идёт
    gate.set()
    time.sleep(0.3)
    acc = call(app, "GET", "/api/tt").json["accounts"][0]
    assert acc["open_id"] is None and acc["login"] is None
    assert get_tt_account_token(gui["settings"], ig_user) is None
