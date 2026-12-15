"""Окно «Помощник» (#174): очередь за тяжёлой работой, история, очистка."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import worker
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.store import Store
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> dict[str, Any]:
    spawned: list[list[str]] = []

    def spawner(argv: list[str]) -> int:
        spawned.append(argv)
        return os.getpid()  # «живой» воркер

    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=spawner,
        now=lambda: NOW,
        workdir=tmp_path,
    )
    return {"app": make_app(ctx), "settings": settings, "spawned": spawned}


def test_empty_state_and_validation(gui: dict[str, Any]) -> None:
    app = gui["app"]
    st = call(app, "GET", "/api/chat").json
    assert st["messages"] == [] and st["pending"] is None and st["model"]
    assert call(app, "POST", "/api/chat", {"question": "  "}).status == 422
    assert call(app, "POST", "/api/chat", {"question": "x" * 1001}).status == 422


def test_ask_spawns_heavy_worker_and_shows_waiting(gui: dict[str, Any]) -> None:
    app = gui["app"]
    r = call(app, "POST", "/api/chat", {"question": "Как включить автоответ?"})
    assert r.status == 202 and r.json["worker"]["op"] == "chat"
    assert gui["spawned"], "воркер запущен"
    run = worker.find_active(gui["settings"].data_dir, "chat")
    assert run is not None and run.heavy is True and run.status == "waiting"
    st = call(app, "GET", "/api/chat").json
    assert st["pending"] == {"question": "Как включить автоответ?", "waiting": True}
    # Пока вопрос обрабатывается, второй не принимается и очистка отказывает.
    assert call(app, "POST", "/api/chat", {"question": "ещё"}).status == 409
    assert call(app, "DELETE", "/api/chat").status == 409
    worker.update(gui["settings"].data_dir, run.id, status="running")
    assert call(app, "GET", "/api/chat").json["pending"]["waiting"] is False


def test_finished_failed_and_history(gui: dict[str, Any]) -> None:
    app, settings = gui["app"], gui["settings"]
    call(app, "POST", "/api/chat", {"question": "вопрос"})
    run = worker.find_active(settings.data_dir, "chat")
    assert run is not None
    worker.update(settings.data_dir, run.id, status="failed", message="Модель не ответила: Ollama")
    st = call(app, "GET", "/api/chat").json
    assert st["pending"] is None and "Ollama" in st["error"]
    with Store(settings.db_path) as s:
        s.chat_add("user", "вопрос", NOW)
        s.chat_add("assistant", "ответ", NOW)
    ok = call(app, "GET", "/api/chat").json
    assert [m["role"] for m in ok["messages"]] == ["user", "assistant"]
    assert call(app, "DELETE", "/api/chat").status == 204
    assert call(app, "GET", "/api/chat").json["messages"] == []


def test_model_off_refuses(gui: dict[str, Any], settings: Settings, tmp_path: Path) -> None:
    off = settings.model_copy(update={"llm_model": None})
    ctx = GuiContext(token=TOKEN, settings_loader=lambda: off, now=lambda: NOW, workdir=tmp_path)
    r = call(make_app(ctx), "POST", "/api/chat", {"question": "привет"})
    assert r.status == 409
