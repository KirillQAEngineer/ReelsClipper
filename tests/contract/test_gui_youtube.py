"""Вкладка YouTube в HTTP API окна (спека #140, тикет #143)."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import services
from reelsclipper.adapters.youtube import Channel, YouTubeError
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import PublicationStatus, YtStatus
from reelsclipper.secrets import get_yt_account_token, get_yt_credentials
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW, connect, prepared_job

SECRET = "GOCSPX-guiSecretValue123"
REFRESH = "1//guiRefreshToken123456"


class FakeLoginClient:
    def channel(self) -> Channel:
        return Channel("UC9", "Канал из окна")

    def close(self) -> None:
        pass


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> Iterator[dict[str, Any]]:
    settings = settings.model_copy(update={"timezone": "Europe/Moscow"})
    state: dict[str, Any] = {"login_error": None}

    def login(creds: Any) -> str:
        if state["login_error"]:
            raise state["login_error"]
        return REFRESH

    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=lambda argv: os.getpid(),
        client_factory=lambda *a, **kw: FakeInstagram(),
        now=lambda: NOW,
        workdir=tmp_path,
        yt_login=login,
        yt_client=lambda creds: FakeLoginClient(),
    )
    yield {"app": make_app(ctx), "settings": settings, "state": state, "ctx": ctx, "login": login}


def _store(g: dict[str, Any]) -> Store:
    return Store(g["settings"].db_path)


def _wait_login(app: Any, aid: int) -> dict[str, Any]:
    for _ in range(100):
        acc = next(a for a in call(app, "GET", "/api/yt").json["accounts"] if a["id"] == aid)
        if acc["login"] and acc["login"]["status"] != "waiting":
            return acc
        time.sleep(0.02)
    raise AssertionError("вход не завершился")


def test_keys_saved_and_never_returned(gui: dict[str, Any]) -> None:
    app = gui["app"]
    assert call(app, "GET", "/api/yt").json["keys"] is False
    assert call(app, "PUT", "/api/yt/keys", {"client_id": "cid"}).status == 422
    saved = call(app, "PUT", "/api/yt/keys", {"client_id": "cid", "client_secret": SECRET})
    assert saved.status == 200 and saved.json["keys"] is True and SECRET not in saved.body.decode()
    assert get_yt_credentials(gui["settings"])[:2] == ("cid", SECRET)
    assert call(app, "DELETE", "/api/yt/keys").json["keys"] is False


def test_login_requires_keys_and_binds_channel(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
        ig_user = s.get_account().ig_user_id
    assert call(app, "POST", f"/api/ig/{aid}/youtube", {}).status == 409
    call(app, "PUT", "/api/yt/keys", {"client_id": "cid", "client_secret": SECRET})
    assert call(app, "POST", f"/api/ig/{aid}/youtube", {"privacy": "bogus"}).status == 422
    started = call(app, "POST", f"/api/ig/{aid}/youtube", {"privacy": "unlisted"})
    assert started.status == 202
    acc = _wait_login(app, aid)
    assert acc["login"]["status"] == "done" and acc["title"] == "Канал из окна"
    assert acc["privacy"] == "unlisted"
    assert get_yt_account_token(gui["settings"], ig_user) == REFRESH


def test_login_error_is_reported(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
    call(app, "PUT", "/api/yt/keys", {"client_id": "cid", "client_secret": SECRET})
    gui["state"]["login_error"] = YouTubeError("Вход не завершён вовремя", "auth")
    call(app, "POST", f"/api/ig/{aid}/youtube", {})
    acc = _wait_login(app, aid)
    assert acc["login"]["status"] == "error" and "вовремя" in acc["login"]["message"]
    assert acc["channel_id"] is None


def test_privacy_and_unlink(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
        s.set_account_youtube(aid, "UC1", "К", NOW)
    assert call(app, "PUT", f"/api/ig/{aid}/youtube/privacy", {"privacy": "x"}).status == 422
    ok = call(app, "PUT", f"/api/ig/{aid}/youtube/privacy", {"privacy": "private"})
    assert ok.json["accounts"][0]["privacy"] == "private"
    gone = call(app, "DELETE", f"/api/ig/{aid}/youtube")
    assert gone.json["accounts"][0]["channel_id"] is None
    assert call(app, "DELETE", "/api/ig/999/youtube").status == 404


def test_queue_shows_youtube_state_and_resend(gui: dict[str, Any]) -> None:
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
    nochannel = call(app, "POST", f"/api/queue/{pub.id}/youtube")
    assert nochannel.status == 409 and "канала" in nochannel.json["error"]
    with _store(gui) as s:
        s.set_account_youtube(s.get_account().id, "UC1", "К", NOW - timedelta(days=1))
        s.add_yt_post(pub.id, "UC1")
        post = s.get_yt_post(pub.id)
        s.update_yt_post(post.id, status=YtStatus.FAILED, error="сеть")
    rows = call(app, "GET", "/api/queue?all=1").json
    assert rows[0]["youtube"]["status"] == "failed" and rows[0]["youtube"]["error"] == "сеть"
    started = call(app, "POST", f"/api/queue/{pub.id}/youtube")
    assert started.status == 202 and started.json["worker"]["op"] == "yt_send"
    again = call(app, "POST", f"/api/queue/{pub.id}/youtube")
    assert again.json["worker"]["id"] == started.json["worker"]["id"]
    with _store(gui) as s:
        s.update_yt_post(post.id, status=YtStatus.SENT, video_id="abc")
    sent = call(app, "GET", "/api/queue?all=1").json[0]["youtube"]
    assert sent["label"] == "на YouTube" and sent["url"].endswith("/shorts/abc")


def test_unlink_during_login_cancels_it(gui: dict[str, Any]) -> None:
    import threading

    app = gui["app"]
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
        ig_user = s.get_account().ig_user_id
    call(app, "PUT", "/api/yt/keys", {"client_id": "cid", "client_secret": SECRET})
    gate = threading.Event()
    real = gui["login"]

    def slow(creds: Any) -> str:
        gate.wait(5)
        return real(creds)

    gui["ctx"].yt_login = slow
    call(app, "POST", f"/api/ig/{aid}/youtube", {})
    call(app, "DELETE", f"/api/ig/{aid}/youtube")  # отвязка, пока вход ещё идёт
    gate.set()
    time.sleep(0.3)
    acc = call(app, "GET", "/api/yt").json["accounts"][0]
    assert acc["channel_id"] is None and acc["login"] is None
    assert get_yt_account_token(gui["settings"], ig_user) is None
