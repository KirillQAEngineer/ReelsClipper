"""Вкладка Telegram в HTTP API окна (issue #109, тикет 4/4)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import services
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import PublicationStatus, TgStatus
from reelsclipper.secrets import get_tg_token
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW, connect, prepared_job
from tests.unit.test_telegram import CHAT, _resolve_handler, admin_update, client_for, ok
from tests.unit.test_telegram import TOKEN as TG_TOKEN


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> Iterator[dict[str, Any]]:
    settings = settings.model_copy(update={"timezone": "Europe/Moscow"})
    spawned: list[list[str]] = []
    sent: list[dict[str, Any]] = []
    state: dict[str, Any] = {"handler": None}

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "sendMessage":
            sent.append(params)
            return ok({"message_id": 9})
        if method == "getUpdates":
            return ok([admin_update(CHAT)])
        if method == "getMe":
            return ok({"id": 7, "username": "clipbot"})
        return _resolve_handler({"status": "administrator", "can_post_messages": True})(
            method, params
        )

    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=lambda argv: spawned.append(argv) or os.getpid(),
        client_factory=lambda *a, **kw: FakeInstagram(),
        now=lambda: NOW,
        workdir=tmp_path,
        tg_factory=lambda token: client_for(state["handler"] or handler),
    )
    yield {
        "app": make_app(ctx),
        "settings": settings,
        "spawned": spawned,
        "sent": sent,
        "state": state,
    }


def _store(g: dict[str, Any]) -> Store:
    return Store(g["settings"].db_path)


def test_token_flow_validates_then_stores(gui: dict[str, Any]) -> None:
    app = gui["app"]
    assert call(app, "GET", "/api/tg").json == {"configured": False, "accounts": []}
    gui["state"]["handler"] = lambda m, p: (401, {"ok": False, "description": "Unauthorized"})
    bad = call(app, "PUT", "/api/tg", {"token": TG_TOKEN})
    assert bad.status == 422 and bad.json["field"] == "token" and TG_TOKEN not in bad.body.decode()
    assert get_tg_token(gui["settings"]) is None
    gui["state"]["handler"] = None
    good = call(app, "PUT", "/api/tg", {"token": TG_TOKEN})
    assert good.status == 200 and good.json["bot"] == "clipbot" and good.json["configured"]
    assert TG_TOKEN not in good.body.decode()
    assert get_tg_token(gui["settings"]) == TG_TOKEN
    assert call(app, "DELETE", "/api/tg").json["configured"] is False


def test_channels_link_test_unlink(gui: dict[str, Any]) -> None:
    app = gui["app"]
    assert call(app, "GET", "/api/tg/channels").status == 409  # токена ещё нет
    call(app, "PUT", "/api/tg", {"token": TG_TOKEN})
    with _store(gui) as s:
        connect(s, NOW)
        aid = s.get_account().id
    found = call(app, "GET", "/api/tg/channels").json
    assert found["bot"] == "clipbot" and found["channels"][0]["chat_id"] == "-1001"
    assert call(app, "POST", f"/api/ig/{aid}/telegram", {}).status == 422
    linked = call(app, "POST", f"/api/ig/{aid}/telegram", {"channel": "@kino"})
    assert linked.status == 200 and linked.json["accounts"][0]["chat_id"] == "-1001"
    assert call(app, "POST", f"/api/ig/{aid}/telegram/test").json == {"sent": True}
    assert gui["sent"] and gui["sent"][0]["chat_id"] == "-1001"
    ig = call(app, "GET", "/api/ig").json
    assert ig["accounts"][0]["telegram"]["title"].startswith("Кино")
    unlinked = call(app, "DELETE", f"/api/ig/{aid}/telegram")
    assert unlinked.json["accounts"][0]["chat_id"] is None
    assert call(app, "POST", "/api/ig/999/telegram", {"channel": "@x"}).status == 404


def test_queue_shows_telegram_state_and_resend(gui: dict[str, Any]) -> None:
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
    nochannel = call(app, "POST", f"/api/queue/{pub.id}/telegram")
    assert nochannel.status == 409 and "канала" in nochannel.json["error"]
    with _store(gui) as s:
        s.set_account_telegram(s.get_account().id, "-1001", "Кино", NOW - timedelta(days=1))
        s.add_tg_post(pub.id, "-1001")
        post = s.get_tg_post(pub.id)
        s.update_tg_post(post.id, status=TgStatus.FAILED, error="нет прав")
    rows = call(app, "GET", "/api/queue?all=1").json
    assert rows[0]["telegram"]["status"] == "failed" and rows[0]["telegram"]["error"] == "нет прав"
    started = call(app, "POST", f"/api/queue/{pub.id}/telegram")
    assert started.status == 202 and started.json["worker"]["op"] == "tg_send"
    again = call(app, "POST", f"/api/queue/{pub.id}/telegram")
    assert again.json["worker"]["id"] == started.json["worker"]["id"]  # без дублей
    with _store(gui) as s:
        s.update_tg_post(post.id, status=TgStatus.SENT)
    sent = call(app, "GET", "/api/queue?all=1").json[0]["telegram"]
    assert sent["status"] == "sent" and sent["label"] == "отправлен"


def test_owner_notifications_flow(gui: dict[str, Any]) -> None:
    app = gui["app"]
    call(app, "PUT", "/api/tg", {"token": TG_TOKEN})
    gui["state"]["handler"] = None

    def private(method: str, params: dict[str, Any]) -> Any:
        if method == "getUpdates":
            return ok(
                [
                    {
                        "update_id": 1,
                        "message": {
                            "text": "/start",
                            "chat": {"id": 555, "type": "private", "first_name": "Кирилл"},
                        },
                    }
                ]
            )
        if method == "sendMessage":
            gui["sent"].append(params)
            return ok({"message_id": 3})
        return ok({"id": 7, "username": "clipbot"})

    gui["state"]["handler"] = private
    assert call(app, "GET", "/api/tg/owner").json["linked"] is False
    chats = call(app, "POST", "/api/tg/owner/chats", {}).json["chats"]
    assert chats == [{"chat_id": "555", "title": "Кирилл"}]
    bad = call(app, "PUT", "/api/tg/owner", {"chat_id": "999"})
    assert bad.status == 422
    ok_ = call(app, "PUT", "/api/tg/owner", {"chat_id": "555"})
    assert ok_.json["linked"] and gui["sent"]
    toggled = call(app, "PUT", "/api/tg/owner/events", {"event": "job", "enabled": False})
    assert [e["enabled"] for e in toggled.json["events"] if e["id"] == "job"] == [False]
    assert call(app, "PUT", "/api/tg/owner/events", {"event": "zzz", "enabled": True}).status == 422
    assert call(app, "POST", "/api/tg/owner/test", {}).json == {"sent": True}
    assert call(app, "DELETE", "/api/tg/owner").json["linked"] is False
