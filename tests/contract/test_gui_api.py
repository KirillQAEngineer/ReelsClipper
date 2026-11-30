"""HTTP API окна без окна и без сервера (contracts/gui-api.md)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import services
from reelsclipper.config import Settings
from reelsclipper.errors import IgAuthError
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.models import (
    CaptionEntry,
    Captions,
    JobMode,
    JobStatus,
    PublicationStatus,
)
from reelsclipper.stages import atomic_write_json
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, MemoryKeyring
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW, SECRET_TOKEN, connect, prepared_job


@pytest.fixture
def gui(settings: Settings, tmp_path: Path) -> dict[str, Any]:
    settings = settings.model_copy(update={"timezone": "Europe/Moscow"})
    spawned: list[list[str]] = []
    ig = FakeInstagram()
    opened: list[Path] = []
    stopped: list[str] = []

    def spawner(argv: list[str]) -> int:
        spawned.append(argv)
        return os.getpid()  # «живой» воркер

    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        spawner=spawner,
        client_factory=lambda *a, **kw: ig,
        now=lambda: NOW,
        opener=opened.append,
        workdir=tmp_path,
        stop_worker=lambda data_dir, run: stopped.append(run.id) or True,
    )
    return {
        "app": make_app(ctx),
        "settings": settings,
        "spawned": spawned,
        "ig": ig,
        "opened": opened,
        "ctx": ctx,
        "stopped": stopped,
    }


def _store(g: dict[str, Any]) -> Store:
    return Store(g["settings"].db_path)


# --- защита ----------------------------------------------------------------------------


def test_api_requires_session_token(gui: dict[str, Any]) -> None:
    assert call(gui["app"], "GET", "/api/state", token=None).status == 403
    assert call(gui["app"], "GET", "/api/state", token="wrong").status == 403
    r = call(gui["app"], "GET", "/api/state")
    assert r.status == 200
    assert set(r.json) >= {"busy", "workers", "jobs", "account", "scheduler", "warnings"}


def test_writes_require_json(gui: dict[str, Any]) -> None:
    r = call(
        gui["app"],
        "POST",
        "/api/jobs",
        {"url": "https://youtu.be/x"},
        content_type="application/x-www-form-urlencoded",
    )
    assert r.status == 400


def test_index_embeds_token(gui: dict[str, Any]) -> None:
    r = call(gui["app"], "GET", "/", token=None)
    assert r.status == 200
    assert f'content="{TOKEN}"' in r.body.decode("utf-8")


def test_static_allowlist_serves_icon(gui: dict[str, Any]) -> None:
    for name in ("app.js", "app.css", "icon.png"):
        assert call(gui["app"], "GET", f"/static/{name}", token=None).status == 200
    assert call(gui["app"], "GET", "/static/server.py", token=None).status == 404


# --- задачи (US1) ----------------------------------------------------------------------


def test_create_job_validates_url_and_spawns_worker(gui: dict[str, Any]) -> None:
    bad = call(gui["app"], "POST", "/api/jobs", {"url": "не ссылка"})
    assert bad.status == 400 and bad.json["field"] == "url"
    r = call(gui["app"], "POST", "/api/jobs", {"url": "https://youtu.be/abc", "pick": True})
    assert r.status == 202
    assert r.json["worker"]["op"] == "run"
    assert gui["spawned"] and gui["spawned"][0][1:3] == ["-m", "reelsclipper.worker"]
    state = call(gui["app"], "GET", "/api/state").json
    assert state["busy"] is True
    assert state["workers"][0]["status"] == "waiting"


def test_job_detail_and_list(gui: dict[str, Any]) -> None:
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
    assert call(gui["app"], "GET", "/api/jobs/20990101-000000-aaaaaa").status == 404
    d = call(gui["app"], "GET", f"/api/jobs/{job.id}").json
    assert d["id"] == job.id
    assert d["stages"][0]["stage"] == "download"
    assert d["reels"] is None  # captions.json ещё нет
    jobs = call(gui["app"], "GET", "/api/jobs").json
    assert jobs[0]["id"] == job.id


def test_media_serves_only_job_files_with_range(gui: dict[str, Any]) -> None:
    with _store(gui) as s:
        job = s.create_job("https://youtu.be/m", gui["settings"].jobs_dir)
    clip = job.job_dir / "clips" / "clip_01_00000001.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(bytes(range(256)) * 4)
    secret = job.job_dir.parent / "secret.txt"
    secret.write_text("нельзя", encoding="utf-8")
    url = f"/media/{job.id}/clips/clip_01_00000001.mp4"
    assert call(gui["app"], "GET", url, token=None).status == 403
    full = call(gui["app"], "GET", f"{url}?t={TOKEN}", token=None)
    assert full.status == 200 and len(full.body) == 1024
    part = call(gui["app"], "GET", f"{url}?t={TOKEN}", token=None, headers={"Range": "bytes=0-9"})
    assert part.status == 206 and part.body == bytes(range(10))
    escape = call(gui["app"], "GET", f"/media/{job.id}/../secret.txt?t={TOKEN}", token=None)
    assert escape.status == 404


def test_resume_interrupted_job_and_refuse_busy(gui: dict[str, Any]) -> None:
    with _store(gui) as s:
        job = s.create_job("https://youtu.be/r", gui["settings"].jobs_dir)
        s.update_job(job.id, status=JobStatus.RUNNING)
    state = call(gui["app"], "GET", "/api/state").json
    assert state["jobs"][0]["status"] == "interrupted"  # блокировку никто не держит
    first = call(gui["app"], "POST", f"/api/jobs/{job.id}/resume")
    assert first.status == 202 and first.json["worker"]["op"] == "resume"
    again = call(gui["app"], "POST", f"/api/jobs/{job.id}/resume")
    assert again.status == 409


def test_reveal_opens_job_folder(gui: dict[str, Any]) -> None:
    with _store(gui) as s:
        job = s.create_job("https://youtu.be/f", gui["settings"].jobs_dir)
    assert call(gui["app"], "POST", f"/api/jobs/{job.id}/reveal").status == 204
    assert gui["opened"] == [job.job_dir]


# --- ручной выбор (US3) ----------------------------------------------------------------


def _candidates(job_dir: Path, n: int = 8) -> None:
    items = [
        {
            "rank": i,
            "id": f"c{i}",
            "start_s": 10.0 * i,
            "end_s": 10.0 * i + 5,
            "score": 90 - i,
            "reason": f"Причина {i}",
            "text": f"Текст {i}",
            "confidence": "high",
            "selected": False,
        }
        for i in range(1, n + 1)
    ]
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "candidates.json").write_text(
        json.dumps({"job_id": "x", "n_clips": 5, "mode": "pick", "candidates": items[::-1]}),
        encoding="utf-8",
    )


def test_candidates_sorted_and_pick_validated(gui: dict[str, Any]) -> None:
    with _store(gui) as s:
        job = s.create_job("https://youtu.be/p", gui["settings"].jobs_dir, JobMode.PICK)
        s.update_job(job.id, status=JobStatus.RUNNING)
        s.update_job(job.id, status=JobStatus.WAITING_SELECTION)
    assert call(gui["app"], "GET", f"/api/jobs/{job.id}/candidates").status == 404
    _candidates(job.job_dir)
    data = call(gui["app"], "GET", f"/api/jobs/{job.id}/candidates").json
    assert [c["rank"] for c in data["candidates"]] == list(range(1, 9))
    assert data["min"] == 5 and data["max"] == 10
    few = call(gui["app"], "POST", f"/api/jobs/{job.id}/pick", {"select": [1, 2, 3, 4]})
    assert few.status == 422 and few.json["field"] == "select"
    out = call(gui["app"], "POST", f"/api/jobs/{job.id}/pick", {"select": [1, 2, 3, 4, 99]})
    assert out.status == 422
    ok = call(gui["app"], "POST", f"/api/jobs/{job.id}/pick", {"select": [1, 3, 5, 7, 8]})
    assert ok.status == 202 and ok.json["worker"]["op"] == "pick"


# --- публикации (US2) ------------------------------------------------------------------


def _captions(job_dir: Path, n: int = 3) -> None:
    caps = Captions(
        clips=[
            CaptionEntry(index=i, hook=f"Хук номер {i}", text=f"Описание {i}", hashtags=["reels"])
            for i in range(1, n + 1)
        ]
    )
    atomic_write_json(job_dir / "publish" / "captions.json", caps)


def test_queue_flow(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        connect(s, NOW)
    added = call(app, "POST", f"/api/jobs/{job.id}/queue")
    assert added.status == 200 and len(added.json["added"]) == 3
    assert call(app, "POST", f"/api/jobs/{job.id}/queue").status == 409
    plan = call(app, "GET", "/api/queue").json
    assert plan[0]["hook"] == "Хук номер 2"  # лучшая оценка первой
    assert plan[0]["when_local"] == "01.12 18:00"
    pid = plan[0]["id"]
    bad = call(app, "POST", f"/api/queue/{pid}/move", {"when": "вчера"})
    assert bad.status == 422 and bad.json["field"] == "when"
    moved = call(app, "POST", f"/api/queue/{pid}/move", {"when": "05.12 10:00"})
    assert moved.status == 200 and moved.json["when_local"] == "05.12 10:00"
    removed = call(app, "POST", f"/api/queue/{pid}/remove")
    assert removed.json["status"] == "removed"
    assert len(call(app, "GET", "/api/queue").json) == 2
    assert len(call(app, "GET", "/api/queue?all=1").json) == 3
    assert call(app, "POST", f"/api/queue/{pid}/restore").json["status"] == "queued"
    assert call(app, "POST", f"/api/queue/{pid}/retry").status == 422  # не падала


def test_publish_now_needs_account_and_is_deduplicated(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        connect(s, NOW)
        pubs = services.queue_add(s, gui["settings"], job, NOW)
        s.set_account_status(s.get_account().status.__class__("revoked"))  # type: ignore[union-attr]
    pid = pubs[0].id
    no_account = call(app, "POST", f"/api/queue/{pid}/now")
    assert no_account.status == 409
    with _store(gui) as s:
        connect(s, NOW)
    first = call(app, "POST", f"/api/queue/{pid}/now")
    second = call(app, "POST", f"/api/queue/{pid}/now")
    assert first.status == second.status == 202
    assert first.json["worker"]["id"] == second.json["worker"]["id"]
    assert len(gui["spawned"]) == 1


def test_caption_edit_validates_and_rebuilds_one_clip(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        _captions(job.job_dir)
        pubs = services.queue_add(s, gui["settings"], job, NOW)
        published = next(p for p in pubs if p.clip_index == 3)
        s.update_publication(
            published.id, status=PublicationStatus.PUBLISHED, media_id="1", published_at=NOW
        )
    long_hook = call(
        app,
        "PUT",
        f"/api/jobs/{job.id}/clips/1/caption",
        {"hook": "раз два три четыре пять шесть семь"},
    )
    assert long_hook.status == 422 and long_hook.json["field"] == "hook"
    done = call(app, "PUT", f"/api/jobs/{job.id}/clips/3/caption", {"hook": "Новый"})
    assert done.status == 409
    ok = call(
        app,
        "PUT",
        f"/api/jobs/{job.id}/clips/1/caption",
        {"hook": "Новый хук", "text": "Новый текст", "tags": ["#Спорт", "бег"]},
    )
    assert ok.status == 202 and ok.json["worker"]["op"] == "caption"
    saved = json.loads((job.job_dir / "publish" / "captions.json").read_text("utf-8"))
    entry = saved["clips"][0]
    assert entry["hook"] == "Новый хук" and entry["edited"] is True
    assert entry["hashtags"] == ["спорт", "бег"]
    reels = call(app, "GET", f"/api/jobs/{job.id}").json["reels"]
    assert reels[0]["source"] == "owner" and reels[2]["publication"]["status"] == "published"


# --- Instagram (US2) -------------------------------------------------------------------


def test_ig_login_keeps_token_out_of_responses(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app = gui["app"]
    assert call(app, "POST", "/api/ig/login", {"token": "  "}).status == 422
    gui["ig"].account_type = "PERSONAL"
    personal = call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    assert personal.status == 422 and "личный" in personal.json["error"]
    gui["ig"].account_type = "MEDIA_CREATOR"
    gui["ig"].auth_error = IgAuthError("Invalid OAuth access token", 190)
    bad = call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    assert bad.status == 401
    gui["ig"].auth_error = None
    ok = call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    assert ok.status == 200 and ok.json["username"] == "kirill_reels"
    assert SECRET_TOKEN.encode() not in ok.body
    info = call(app, "GET", "/api/ig")
    assert info.json["quota"] == {"used": 0, "total": 100}
    assert SECRET_TOKEN.encode() not in info.body
    assert SECRET_TOKEN.encode() not in call(app, "GET", "/api/state").body
    memory_keyring.data.clear()
    lost = call(app, "GET", "/api/ig").json
    assert lost["quota"] is None and "reelsclipper" not in lost["problem"]
    out = call(app, "POST", "/api/ig/logout")
    assert out.status == 200
    assert call(app, "GET", "/api/ig").json["account"]["status"] == "revoked"


def test_scheduler_toggle(gui: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[bool] = []
    monkeypatch.setattr(services.osscheduler, "install", lambda plan: installed.append(True))
    monkeypatch.setattr(services.osscheduler, "uninstall", lambda plan: installed.clear())
    monkeypatch.setattr(services.osscheduler, "installed", lambda plan: bool(installed))
    monkeypatch.setattr(services.osscheduler, "platform_kind", lambda platform=None: "launchd")
    on = call(gui["app"], "POST", "/api/scheduler", {"enabled": True})
    assert on.status == 200 and on.json["installed"] is True
    assert call(gui["app"], "GET", "/api/state").json["scheduler"]["installed"] is True
    off = call(gui["app"], "POST", "/api/scheduler", {"enabled": False})
    assert off.json["installed"] is False


# --- настройки (US4) -------------------------------------------------------------------


def test_settings_roundtrip(gui: dict[str, Any], tmp_path: Path) -> None:
    app = gui["app"]
    got = call(app, "GET", "/api/settings").json
    assert got["values"]["publish_times"] == ["18:00"]
    bad = call(app, "PUT", "/api/settings", {"publish_times": ["9:99"]})
    assert bad.status == 422 and bad.json["field"] == "publish_times"
    assert not (tmp_path / ".env").exists()
    ok = call(app, "PUT", "/api/settings", {"publish_times": ["09:00", "19:30"]})
    assert ok.status == 200
    assert "REELSCLIPPER_PUBLISH_TIMES=09:00,19:30" in (tmp_path / ".env").read_text("utf-8")


def test_doctor_lists_checks_with_instagram_and_scheduler(
    gui: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from reelsclipper.stages import Adapters
    from tests.fakes import FakeLLM

    class FF:
        def version(self) -> str:
            return "7.0"

        def has_filter(self, name: str) -> bool:
            return True

    gui["ctx"].adapters_factory = lambda s: Adapters(
        downloader=None,
        ffmpeg=FF(),
        transcriber=None,
        llm=FakeLLM(is_available=False),
        faces=None,
        exiftool=None,
    )
    monkeypatch.setattr(services.osscheduler, "installed", lambda plan: False)
    checks = {c["name"]: c for c in call(gui["app"], "GET", "/api/doctor").json}
    assert checks["ffmpeg"]["status"] == "ok"
    assert checks["llm"]["status"] == "warn" and "ollama pull" in checks["llm"]["text"]
    assert checks["instagram"]["status"] == "warn"
    assert checks["scheduler"]["status"] == "warn"


def test_ig_login_with_facebook_token_and_account_id(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    from reelsclipper.adapters.instagram import IgAccountNotFound

    app = gui["app"]
    ig = gui["ig"]
    bad = call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN, "ig_user_id": "abc"})
    assert bad.status == 422 and bad.json["field"] == "ig_user_id"
    ig.fail["me"] = IgAccountNotFound("Не удалось определить аккаунт Instagram по ключу: укажи ID")
    ask = call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    assert ask.status == 422 and ask.json["field"] == "ig_user_id"
    ig.expires_in = 0
    ok = call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN, "ig_user_id": "1784"})
    assert ok.status == 200
    assert ok.json["account"]["expires_local"] == "бессрочно"
    assert SECRET_TOKEN.encode() not in ok.body


def test_publication_progress_error_text_and_cancel(gui: dict[str, Any]) -> None:
    from datetime import timedelta

    from reelsclipper.publisher import write_progress

    app, settings = gui["app"], gui["settings"]
    with _store(gui) as s:
        job = prepared_job(s, settings)
        connect(s, NOW)
        pubs = services.queue_add(s, settings, job, NOW)
        pid = pubs[0].id
        s.update_publication(
            pid,
            status=PublicationStatus.UPLOADING,
            attempts=1,
            error="Instagram ответил HTTP 503",
            next_attempt_at=NOW + timedelta(minutes=1),
        )
    write_progress(settings.data_dir, pid, "uploading", 6 * 2**20, 12 * 2**20)
    row = next(r for r in call(app, "GET", "/api/queue").json if r["id"] == pid)
    assert row["progress"]["label"] == "Загрузка видео в Instagram"
    assert row["progress"]["percent"] == 50
    assert "временно недоступен (код 503)" in row["error_text"]
    assert row["retry_local"] and row["max_attempts"] == 3
    # «Повторить сейчас» на ждущей повтора публикации запускает воркер.
    assert call(app, "POST", f"/api/queue/{pid}/now").status == 202
    # Отмена останавливает воркер и возвращает Reel в план.
    cancel = call(app, "POST", f"/api/queue/{pid}/cancel")
    assert cancel.status == 200, cancel.json
    assert cancel.json["status"] == "queued" and cancel.json["progress"] is None
    assert len(gui["stopped"]) == 1
    assert call(app, "POST", f"/api/queue/{pid}/cancel").status in (409, 422)
    with _store(gui) as s:
        s.update_publication(pid, status=PublicationStatus.PUBLISHING)
    assert call(app, "POST", f"/api/queue/{pid}/cancel").status == 409
