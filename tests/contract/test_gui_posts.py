"""Карусели и фото-сторис в HTTP API окна (этап 3, B3, #155)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import posts
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import PostStatus
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.gui_client import TOKEN, call
from tests.publish_helpers import GOOD_PROBE, NOW, connect


class ProbeFF:
    def probe(self, path: Path) -> dict[str, Any]:
        return {**GOOD_PROBE, "format": {**GOOD_PROBE["format"], "duration": "12"}}


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> Iterator[dict[str, Any]]:
    settings = settings.model_copy(update={"timezone": "Europe/Moscow"})
    with Store(settings.db_path) as store:
        connect(store)
    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=lambda argv: os.getpid(),
        client_factory=lambda *a, **kw: FakeInstagram(),
        now=lambda: NOW,
        workdir=tmp_path,
        ffmpeg_factory=ProbeFF,
    )
    yield {"app": make_app(ctx), "settings": settings}


def upload(app: Any, name: str, data: bytes = b"x") -> Any:
    return call(
        app,
        "POST",
        "/api/posts/files",
        data,
        headers={"X-Filename": name},
        content_type="application/octet-stream",
    )


def test_create_list_and_actions(gui: dict[str, Any]) -> None:
    app = gui["app"]
    a, b = upload(app, "a.jpg"), upload(app, "b.mp4")
    assert a.status == 201 and a.json["kind"] == "photo" and b.json["kind"] == "video"

    made = call(
        app,
        "POST",
        "/api/posts",
        {"kind": "carousel", "files": [a.json["file_id"], b.json["file_id"]], "caption": "Привет"},
    )
    assert made.status == 201, made.body
    post = made.json
    assert post["status"] == "queued" and len(post["items"]) == 2 and post["account"]
    # временные файлы убраны, пост хранит свои копии
    assert not list(posts.staging_dir(gui["settings"]).glob("*"))

    listing = call(app, "GET", "/api/posts").json
    assert [p["id"] for p in listing["posts"]] == [post["id"]]
    assert listing["limits"] == {"min": 2, "max": 10}

    assert call(app, "POST", f"/api/posts/{post['id']}/now").status == 200
    assert call(app, "POST", f"/api/posts/{post['id']}/retry").status == 409  # не упавший
    with Store(gui["settings"].db_path) as store:
        store.update_post(post["id"], status=PostStatus.FAILED, error="сеть")
    assert call(app, "POST", f"/api/posts/{post['id']}/retry").json["status"] == "queued"
    assert call(app, "DELETE", f"/api/posts/{post['id']}").status == 204
    assert call(app, "GET", "/api/posts").json["posts"] == []
    assert call(app, "DELETE", "/api/posts/999").status == 404


def test_validation_errors(gui: dict[str, Any]) -> None:
    app = gui["app"]
    assert upload(app, "doc.txt").status == 422
    one = upload(app, "a.jpg").json["file_id"]
    few = call(app, "POST", "/api/posts", {"kind": "carousel", "files": [one]})
    assert few.status == 422 and "от 2 до 10" in few.json["error"]
    assert call(app, "POST", "/api/posts", {"kind": "reel", "files": []}).status == 400
    assert call(app, "POST", "/api/posts", {"kind": "carousel", "files": ["../x"]}).status == 422
    story = call(app, "POST", "/api/posts", {"kind": "photo_story", "files": [one]})
    assert story.status == 201 and story.json["kind"] == "photo_story"
    bad_time = call(
        app, "POST", "/api/posts", {"kind": "photo_story", "files": [one], "at": "вчера"}
    )
    assert bad_time.status in (400, 422)
    assert call(app, "GET", "/api/posts", token="wrong").status == 403


def test_stage_cleanup_removes_only_old_files(gui: dict[str, Any]) -> None:
    app, settings = gui["app"], gui["settings"]
    fresh = upload(app, "a.jpg").json["file_id"]
    old = upload(app, "b.jpg").json["file_id"]
    path = posts.staged_path(settings, old)
    os.utime(path, (1, 1))
    assert posts.cleanup_staging(settings) == 1
    assert posts.staged_path(settings, fresh).exists()
    with pytest.raises(posts.PostError):
        posts.staged_path(settings, old)
