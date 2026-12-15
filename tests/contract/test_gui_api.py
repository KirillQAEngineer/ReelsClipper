"""HTTP API окна без окна и без сервера (contracts/gui-api.md)."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import services
from reelsclipper.config import Settings
from reelsclipper.errors import IgAuthError, IgError, IgTransientError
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
from tests.publish_helpers import NOW, SECRET_TOKEN, connect, prepared_job, trimmable_job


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


def test_queue_exact_time(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        connect(s, NOW)
    call(app, "POST", f"/api/jobs/{job.id}/queue")
    plan = call(app, "GET", "/api/queue").json
    assert plan[0]["fixed"] is False
    pid, other = plan[0]["id"], plan[1]
    fixed = call(app, "POST", f"/api/queue/{pid}/at", {"at": "2026-12-05T10:00"})
    assert fixed.status == 200 and fixed.json["fixed"] and fixed.json["when_local"] == "05.12 10:00"
    taken = call(app, "POST", f"/api/queue/{pid}/at", {"at": "2026-12-02T18:00"})
    assert taken.status == 422 and other["when_local"] == "02.12 18:00"
    past = call(app, "POST", f"/api/queue/{pid}/at", {"at": "2026-11-30T10:00"})
    assert past.status == 422 and past.json["field"] == "at"
    assert call(app, "POST", f"/api/queue/{pid}/at", {}).status == 400
    back = call(app, "POST", f"/api/queue/{pid}/at", {"slot": True})
    assert back.status == 200 and back.json["fixed"] is False
    assert call(app, "GET", "/api/state").json["tz"]["name"] == "Europe/Moscow"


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
    (tmp_path / ".env").write_text("REELSCLIPPER_TIMEZONE=Asia/Bangkok\n", encoding="utf-8")
    got = call(app, "GET", "/api/settings").json
    assert "publish_times" not in got["values"] and "timezone" not in got["values"]
    assert got["tz"] == {"name": "Europe/Moscow", "offset": "UTC+03:00"}
    bad = call(app, "PUT", "/api/settings", {"whisper_model": "huge"})
    assert bad.status == 422 and bad.json["field"] == "whisper_model"
    ignored = call(app, "PUT", "/api/settings", {"publish_times": ["09:00"], "notify": True})
    assert ignored.status == 200
    text = (tmp_path / ".env").read_text("utf-8")
    assert "REELSCLIPPER_NOTIFY=true" in text
    assert "PUBLISH_TIMES" not in text and "TIMEZONE" not in text  # пояс только с ПК


def test_schedule_api(gui: dict[str, Any], tmp_path: Path) -> None:
    app = gui["app"]
    got = call(app, "GET", "/api/schedule").json
    assert got["slots"] == [{"time": "18:00", "kind": "daily", "days": []}]
    assert got["tz"]["name"] == "Europe/Moscow" and len(got["upcoming"]) == 14
    slots = [
        {"time": "18:00", "kind": "weekdays", "days": [3, 1]},
        {"time": "12:00", "kind": "monthdays", "days": [31]},
    ]
    put = call(app, "PUT", "/api/schedule", {"slots": slots})
    assert put.status == 200, put.json
    assert put.json["slots"][0]["days"] == [1, 3]
    assert put.json["upcoming"][:2] == ["02.12 18:00", "07.12 18:00"]
    assert any("31" in w for w in put.json["warnings"])
    assert "REELSCLIPPER_SCHEDULE=" in (tmp_path / ".env").read_text("utf-8")
    bad = call(app, "PUT", "/api/schedule", {"slots": [slots[0], {"time": "25:00"}]})
    assert bad.status == 422 and bad.json["field"] == "slots.2"
    assert call(app, "PUT", "/api/schedule", {"slots": []}).status == 422
    assert call(app, "PUT", "/api/schedule", {}).status == 400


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


# --- шаблоны (фича 004) ------------------------------------------------------------------


def test_templates_crud(gui: dict[str, Any]) -> None:
    app = gui["app"]
    lst = call(app, "GET", "/api/templates").json
    assert lst["account_key"] == "default"
    std = lst["accounts"][0]["templates"][0]
    assert std["name"] == "Стандартный" and std["is_default"] and std["warnings"] == []

    bad = call(app, "POST", "/api/templates", {"name": "X", "caption_formula": "{txt}"})
    assert bad.status == 422 and bad.json["field"] == "caption_formula"
    dup = call(app, "POST", "/api/templates", {"name": "Стандартный"})
    assert dup.status == 409 and dup.json["field"] == "name"

    r = call(
        app,
        "POST",
        "/api/templates",
        {"name": "Подкаст", "caption_formula": "Только свой текст", "hashtags": ["подкаст"]},
    )
    assert r.status == 201
    tid = r.json["id"]
    assert {w["field"] for w in r.json["warnings"]} == {"caption_formula", "hashtags"}

    up = call(app, "PUT", f"/api/templates/{tid}", {"caption_formula": "{text}\n\n{hashtags}"})
    assert up.status == 200 and up.json["version"] == 2 and up.json["warnings"] == []
    assert call(app, "PUT", f"/api/templates/{tid}", {"cover": {"size": "XXL"}}).status == 422

    cp = call(app, "POST", f"/api/templates/{tid}/copy", {})
    assert cp.status == 201 and cp.json["name"] == "Подкаст (копия)"
    assert call(app, "POST", f"/api/templates/{tid}/default").json["is_default"] is True
    assert call(app, "DELETE", f"/api/templates/{cp.json['id']}").status == 204
    assert call(app, "DELETE", f"/api/templates/{tid}").status == 204  # основной тоже можно
    left = call(app, "GET", "/api/templates").json["accounts"][0]["templates"]
    assert [t["name"] for t in left] == ["Стандартный"] and left[0]["is_default"]
    assert call(app, "DELETE", f"/api/templates/{left[0]['id']}").status == 409
    assert call(app, "GET", f"/api/templates/{cp.json['id']}").status == 404


def test_job_template_choice_and_apply(gui: dict[str, Any]) -> None:
    app = gui["app"]
    tid = call(app, "POST", "/api/templates", {"name": "CTA"}).json["id"]
    r = call(app, "POST", "/api/jobs", {"url": "https://youtu.be/abc", "template_id": tid})
    assert r.status == 202
    from reelsclipper import worker

    def last_args() -> list[str]:
        run = worker.list_runs(gui["settings"].data_dir)[0]
        return worker.cli_args(run.op, run.args, run.job_id)

    assert last_args()[-2:] == ["--template", str(tid)]

    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        from reelsclipper.models import Stage, StageStatus

        (job.job_dir / "clips").mkdir(exist_ok=True)
        s.set_stage(job.id, Stage.METADATA, StageStatus.DONE, outputs=["clips"])
    d = call(app, "GET", f"/api/jobs/{job.id}").json
    assert d["template"]["name"] == "Стандартный"
    assert {c["name"] for c in d["template"]["choices"]} == {"Стандартный", "CTA"}

    r = call(app, "POST", f"/api/jobs/{job.id}/template", {"template_id": tid})
    assert r.status == 200 and r.json["template"]["name"] == "CTA"
    r = call(app, "POST", f"/api/jobs/{job.id}/template", {"apply": True})
    assert r.status == 202 and r.json["worker"]["op"] == "template"
    assert last_args() == ["templates", "apply", job.id, "--template", str(tid)]


def test_templates_preview_renders_cover(gui: dict[str, Any]) -> None:
    import shutil

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg не установлен")
    app = gui["app"]
    draft = {
        "caption_formula": "Смотри: {text}\n\n{hashtags}",
        "hashtags": ["demo"],
        "hook_formula": "{hook}",
        "cover": {"size": "XL", "backdrop": "outline", "position": "center"},
    }
    r = call(app, "POST", "/api/templates/preview", {"template": draft})
    assert r.status == 200, r.body
    assert r.json["caption"].startswith("Смотри: ") and "#demo" in r.json["caption"]
    assert r.json["counts"]["chars"] == len(r.json["caption"]) and r.json["problems"] == []
    url = r.json["cover"]
    assert url.startswith("/preview/cover_") and f"t={TOKEN}" in url
    name = url.split("?")[0].rsplit("/", 1)[1]
    img = call(app, "GET", f"/preview/{name}?t={TOKEN}")
    assert img.status == 200 and img.body[:2] == b"\xff\xd8"
    assert call(app, "GET", f"/preview/{name}?t=wrong").status == 403
    assert call(app, "GET", f"/preview/..%2Fsettings.toml?t={TOKEN}").status == 404

    bad = call(app, "POST", "/api/templates/preview", {"template": {"caption_formula": "{txt}"}})
    assert bad.status == 200 and bad.json["cover"] is None
    assert bad.json["problems"][0]["field"] == "caption_formula"


def test_queue_only_checked_reels(gui: dict[str, Any]) -> None:
    """Фича 004, US6: отметка «Публиковать» без пересборки, в очередь только выбранные."""
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        connect(s, NOW)
    _captions(job.job_dir)
    off = call(app, "PUT", f"/api/jobs/{job.id}/clips/2/caption", {"publish": False})
    assert off.status == 200 and off.json["caption"]["publish"] is False
    assert off.json["caption"]["edited"] is False and gui["spawned"] == []
    reels = call(app, "GET", f"/api/jobs/{job.id}").json["reels"]
    assert [r["publish"] for r in reels] == [True, False, True]

    bad = call(app, "POST", f"/api/jobs/{job.id}/queue", {"clips": ["1"]})
    assert bad.status == 400 and bad.json["field"] == "clips"
    assert call(app, "POST", f"/api/jobs/{job.id}/queue", {"clips": [9]}).status == 409
    added = call(app, "POST", f"/api/jobs/{job.id}/queue", {"clips": [3]})
    assert [p["clip"] for p in added.json["added"]] == [3]
    rest = call(app, "POST", f"/api/jobs/{job.id}/queue")  # отмеченные: 1 (3 уже в очереди)
    assert [p["clip"] for p in rest.json["added"]] == [1]
    assert call(app, "POST", f"/api/jobs/{job.id}/queue").status == 409


def test_empty_hook_is_accepted(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
    _captions(job.job_dir)
    r = call(app, "PUT", f"/api/jobs/{job.id}/clips/1/caption", {"hook": ""})
    assert r.status == 202 and r.json["caption"]["hook"] == ""


def test_cover_options_and_choice(gui: dict[str, Any]) -> None:
    """Фича 004, US7: варианты обложки, выбор варианта или своего момента."""
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
    _captions(job.job_dir)
    covers = job.job_dir / "publish" / "covers"
    covers.mkdir()
    opts = [
        {"k": 0, "at_s": 1.0, "source": "template", "preview": "publish/covers/clip_01_0.jpg"},
        {"k": 1, "at_s": 12.5, "source": "auto", "preview": "publish/covers/clip_01_1.jpg"},
    ]
    (covers / "index.json").write_text(
        json.dumps({"1": {"key": "x", "duration_s": 30.0, "options": opts}}), "utf-8"
    )
    got = call(app, "GET", f"/api/jobs/{job.id}/clips/1/covers").json
    assert got["selected_at_s"] is None and len(got["options"]) == 2
    assert got["options"][1]["preview"].startswith(f"/media/{job.id}/publish/covers/")
    assert call(app, "GET", f"/api/jobs/{job.id}/clips/9/covers").status == 404

    r = call(app, "POST", f"/api/jobs/{job.id}/clips/1/cover", {"option": 1})
    assert r.status == 202 and r.json["caption"]["cover_at_s"] == 12.5
    assert r.json["worker"]["op"] == "caption"
    bad = call(app, "POST", f"/api/jobs/{job.id}/clips/1/cover", {"option": 7})
    assert bad.status in (409, 422)
    out = call(app, "POST", f"/api/jobs/{job.id}/clips/1/cover", {"at_s": 99})
    assert out.status in (409, 422)
    assert call(app, "POST", f"/api/jobs/{job.id}/clips/1/cover", {"at_s": "x"}).status == 400
    assert call(app, "POST", f"/api/jobs/{job.id}/clips/1/cover/preview", {}).status == 400


def test_film_flow_and_tmdb_key(gui: dict[str, Any], tmp_path: Path) -> None:
    """Фича 004, US8: тип контента, фильм вручную, свой постер, ключ TMDB без вывода."""
    import base64

    import cv2
    import numpy as np

    from reelsclipper.secrets import get_tmdb_key

    app, ctx = gui["app"], gui["ctx"]
    bad = call(app, "POST", "/api/jobs", {"url": "https://youtu.be/abc", "content_type": "series"})
    assert bad.status == 400
    r = call(app, "POST", "/api/jobs", {"url": "https://youtu.be/abc", "content_type": "film"})
    assert r.status == 202
    assert "--content" in gui["spawned"][-1] or r.json["worker"]["op"] == "run"

    with _store(gui) as s:
        job = s.create_job("https://youtu.be/f", gui["settings"].jobs_dir)
    assert call(app, "PUT", f"/api/jobs/{job.id}/content", {"content_type": "x"}).status == 400
    ct = call(app, "PUT", f"/api/jobs/{job.id}/content", {"content_type": "film"})
    assert ct.json == {"content_type": "film"}
    assert call(app, "GET", f"/api/jobs/{job.id}").json["content_type"] == "film"

    no_key = call(app, "GET", f"/api/jobs/{job.id}/film/search?q=Брат")
    assert no_key.status == 412 and no_key.json["field"] == "tmdb"
    film = call(app, "PUT", f"/api/jobs/{job.id}/film", {"title": "Брат", "year": 1997})
    assert film.status == 200 and film.json["source"] == "manual"
    assert call(app, "PUT", f"/api/jobs/{job.id}/film", {"title": " "}).status == 422

    ok_img = cv2.imencode(".png", np.full((900, 600, 3), 80, np.uint8))[1].tobytes()
    up = call(
        app,
        "POST",
        f"/api/jobs/{job.id}/posters/file",
        {"name": "p.png", "data": base64.b64encode(ok_img).decode()},
    )
    assert up.status == 201 and up.json["source"] == "own" and up.json["url"]
    assert up.json["cover"]  # обложка с названием поверх постера
    small = cv2.imencode(".png", np.zeros((100, 100, 3), np.uint8))[1].tobytes()
    tiny = call(
        app,
        "POST",
        f"/api/jobs/{job.id}/posters/file",
        {"name": "s.png", "data": base64.b64encode(small).decode()},
    )
    assert tiny.status == 422
    lst = call(app, "GET", f"/api/jobs/{job.id}/posters").json
    assert [p["k"] for p in lst["posters"]] == [0] and lst["selected"] is None
    chosen = call(app, "POST", f"/api/jobs/{job.id}/poster", {"k": 0})
    assert chosen.status == 200 and chosen.json["worker"] is None  # ещё не подготовлена
    assert call(app, "POST", f"/api/jobs/{job.id}/poster", {"k": 5}).status == 422

    class Client:
        def __init__(self, key: str) -> None:
            self.key = key

        def check(self) -> None:
            if self.key.startswith("bad"):
                raise RuntimeError("Ключ TMDB не подошёл")

        def close(self) -> None:
            pass

    ctx.tmdb_factory = Client
    assert call(app, "GET", "/api/tmdb").json == {"configured": False}
    nope = call(app, "PUT", "/api/tmdb", {"key": "bad-key-0123456789"})
    assert nope.status == 422 and "bad-key" not in nope.body.decode()
    good = call(app, "PUT", "/api/tmdb", {"key": "0123456789abcdef0123456789abcdef"})
    assert good.json == {"configured": True} and get_tmdb_key() is not None
    assert "0123456789abcdef" not in call(app, "GET", "/api/tmdb").body.decode()
    assert call(app, "DELETE", "/api/tmdb").json == {"configured": False}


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


# --- доработки после приёмки 004 ---------------------------------------------------------


def _meta_record(job: Any, index: int = 1, leaked: list[str] | None = None) -> Path:
    """Клип и запись этапа metadata, как после фичи 001."""
    clip = job.job_dir / "clips" / f"clip_{index:02d}_{index:08x}.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(b"\0" * 64)
    (job.job_dir / "source").mkdir(exist_ok=True)
    (job.job_dir / "source" / "video.mp4").write_bytes(b"\0" * 64)
    (job.job_dir / "source" / "info.json").write_text(
        json.dumps({"title": "Исходный ролик", "uploader": "Канал", "id": "abc123"}), "utf-8"
    )
    rec = {
        "index": index,
        "candidate_id": "c1",
        "file": f"clips/{clip.name}",
        "new_metadata": {
            "creation_time": "2026-12-01T09:00:01Z",
            "uid": "12345678-1234-5678-1234-567812345678",
        },
        "metadata_check": {
            "passed": not leaked,
            "leaked_fields": leaked or [],
            "tools": ["ffprobe"],
        },
    }
    path = job.job_dir / "work" / "metadata" / f"clip_{index:02d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), "utf-8")
    return clip


class _ProbeFF:
    """ffprobe: у исходника теги площадки, у клипа только новые."""

    def probe(self, path: Path) -> dict[str, Any]:
        if path.name == "video.mp4":
            return {
                "format": {
                    "tags": {
                        "title": "Исходный ролик",
                        "artist": "Канал",
                        "encoder": "Lavf60",
                        "creation_time": "2020-01-01T00:00:00Z",
                    }
                },
                "streams": [{"tags": {"handler_name": "ISO Media file produced by Google Inc."}}],
                "chapters": [{"tags": {"title": "Глава 1"}}],
            }
        return {
            "format": {"tags": {"encoder": "Lavf61", "creation_time": "2026-12-01T09:00:01Z"}},
            "streams": [{"tags": {"handler_name": "VideoHandler"}}],
        }


def test_clip_metadata_changes(gui: dict[str, Any]) -> None:
    app, ctx = gui["app"], gui["ctx"]
    ctx.ffmpeg_factory = _ProbeFF
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
    assert call(app, "GET", f"/api/jobs/{job.id}/clips/1/metadata").status == 404
    _meta_record(job)
    m = call(app, "GET", f"/api/jobs/{job.id}/clips/1/metadata").json
    assert m["passed"] is True and m["chapters"] == {"before": 1, "after": 0}
    states = {r["key"]: r["state"] for r in m["rows"]}
    assert states["format:title"] == "removed" and states["format:artist"] == "removed"
    assert states["format:encoder"] == "replaced" and states["format:creation_time"] == "replaced"
    assert m["rows"][0]["state"] == "removed"  # убранное первым
    assert m["counts"]["removed"] >= 3
    assert {r["field"]: r["in_clip"] for r in m["source"]} == {
        "title": False,
        "id": False,
        "uploader": False,
    }
    _meta_record(job, leaked=["title"])
    leak = call(app, "GET", f"/api/jobs/{job.id}/clips/1/metadata").json
    assert leak["passed"] is False and leak["leaked"] == ["title"]


def test_failed_run_is_visible_and_can_be_dismissed(gui: dict[str, Any]) -> None:
    from reelsclipper import worker

    app, settings = gui["app"], gui["settings"]
    run = worker.write(
        settings.data_dir,
        worker.WorkerRun(
            id="20261201-160119-fe476f",
            op="run",
            args={"url": "https://youtu.be/short"},
            status="failed",
            exit_code=4,
            message="Ролик слишком короткий: 2:34. Нужно от 5 минут.",
        ),
    )
    worker.log_path(settings.data_dir, run.id).write_text("$ reelsclipper run\nкоротко\n", "utf-8")
    state = call(app, "GET", "/api/state").json
    w = next(x for x in state["workers"] if x["id"] == run.id)
    assert w["status"] == "failed" and w["job_id"] is None
    assert w["url"] == "https://youtu.be/short" and "короткий" in w["message"]
    assert call(app, "DELETE", f"/api/workers/{run.id}").status == 204
    assert worker.read(settings.data_dir, run.id) is None
    assert not worker.log_path(settings.data_dir, run.id).exists()
    assert call(app, "DELETE", f"/api/workers/{run.id}").status == 404


def test_delete_job_stops_work_and_removes_everything(gui: dict[str, Any]) -> None:
    from reelsclipper import worker

    app, settings = gui["app"], gui["settings"]
    with _store(gui) as s:
        job = prepared_job(s, settings)
        connect(s, NOW)
    call(app, "POST", f"/api/jobs/{job.id}/queue")
    live = worker.write(
        settings.data_dir,
        worker.WorkerRun(id="w1", op="prepare", job_id=job.id, status="running", pid=os.getpid()),
    )
    fresh = worker.write(
        settings.data_dir,
        worker.WorkerRun(
            id="w2", op="run", args={"url": job.url}, status="running", pid=os.getpid()
        ),
    )
    with _store(gui) as s:
        pub = s.job_publications(job.id)[0]
        s.update_publication(pub.id, status=PublicationStatus.UPLOADING)
    busy = call(app, "DELETE", f"/api/jobs/{job.id}")
    assert busy.status == 409 and "загружается" in busy.json["error"]
    with _store(gui) as s:
        s.update_publication(
            pub.id, status=PublicationStatus.PUBLISHED, media_id="m1", published_at=NOW
        )
    r = call(app, "DELETE", f"/api/jobs/{job.id}")
    assert r.status == 200 and r.json == {"deleted": job.id, "published_kept": 1}
    assert sorted(gui["stopped"]) == [live.id, fresh.id]
    assert not job.job_dir.exists()
    assert call(app, "GET", f"/api/jobs/{job.id}").status == 404
    assert worker.read(settings.data_dir, live.id) is None
    with _store(gui) as s:
        assert s.job_publications(job.id) == []
    assert call(app, "DELETE", f"/api/jobs/{job.id}").status == 404


def test_reel_editor_preview_and_one_save(gui: dict[str, Any]) -> None:
    app = gui["app"]
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
        tid = call(
            app,
            "POST",
            "/api/templates",
            {
                "name": "Фильмы",
                "caption_formula": "«{film}» ({year}) {genre}\n{text}\n\n{hashtags}",
            },
        ).json["id"]
        job = s.update_job(job.id, template_id=tid)
        from reelsclipper import templates

        templates.ensure_snapshot(s, gui["settings"], job)  # снимок, как при подготовке
    _captions(job.job_dir)
    _meta_record(job)
    covers = job.job_dir / "publish" / "covers"
    covers.mkdir()
    opts = [{"k": 1, "at_s": 12.5, "source": "auto", "preview": "publish/covers/clip_01_1.jpg"}]
    (covers / "index.json").write_text(
        json.dumps({"1": {"key": "x", "duration_s": 30.0, "options": opts}}), "utf-8"
    )
    body = {"hook": "Новый хук", "text": "Мой текст", "tags": ["кино"]}
    pv = call(app, "POST", f"/api/jobs/{job.id}/clips/1/caption/preview", body)
    assert pv.status == 200, pv.body
    # Не фильм: пустые места фильма и скобки вокруг них исчезают.
    assert pv.json["caption"].startswith("Мой текст") and "#кино" in pv.json["caption"]
    assert "()" not in pv.json["caption"] and "«»" not in pv.json["caption"]

    call(app, "PUT", f"/api/jobs/{job.id}/content", {"content_type": "film"})
    film = call(
        app,
        "PUT",
        f"/api/jobs/{job.id}/film",
        {"title": "Брат", "year": 1997, "genres": ["криминал"], "overview": "Данила в Питере."},
    )
    assert film.status == 200 and film.json["overview"] == "Данила в Питере."
    pv = call(app, "POST", f"/api/jobs/{job.id}/clips/1/caption/preview", body).json
    assert pv["caption"].startswith("«Брат» (1997) Криминал\nМой текст")

    bad = call(app, "PUT", f"/api/jobs/{job.id}/clips/2/caption", {"cover_option": "x"})
    assert bad.status == 400
    r = call(app, "PUT", f"/api/jobs/{job.id}/clips/1/caption", {**body, "cover_option": 1})
    assert r.status == 202 and r.json["caption"]["cover_at_s"] == 12.5
    assert r.json["caption"]["hook"] == "Новый хук"


# --- фича 005: скачивание (US1) ----------------------------------------------------------


def test_export_and_reveal(gui: dict[str, Any], tmp_path: Path) -> None:
    dl = tmp_path / "Downloads"
    revealed: list[Path] = []
    gui["ctx"].downloads = lambda: dl
    gui["ctx"].revealer = revealed.append
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"])
    app = gui["app"]
    r = call(app, "POST", f"/api/jobs/{job.id}/clips/1/export", {"variant": "reel"})
    assert r.status == 200, r.json
    assert r.json["name"] == f"{job.id}_01_reel.mp4" and (dl / r.json["name"]).is_file()
    assert call(app, "POST", f"/api/jobs/{job.id}/clips/1/export", {"variant": "raw"}).status == 409
    assert call(app, "POST", f"/api/jobs/{job.id}/clips/1/export", {"variant": "x"}).status == 400
    assert call(app, "POST", "/api/reveal", {"path": r.json["path"]}).status == 204
    assert revealed == [Path(r.json["path"]).resolve()]
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    assert call(app, "POST", "/api/reveal", {"path": str(outside)}).status == 422


# --- аккаунты (фича 005, US3) ------------------------------------------------------------


def test_accounts_api(gui: dict[str, Any], memory_keyring: MemoryKeyring) -> None:
    app, settings = gui["app"], gui["settings"]
    second = FakeInstagram(user_id="222", username="second")
    other_token = "IGAAsecondAccountToken123456789"
    gui["ctx"].client_factory = lambda settings, token, user_id=None: (
        second if token == other_token else gui["ig"]
    )
    assert call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN}).status == 200
    assert call(app, "POST", "/api/ig/login", {"token": other_token}).status == 200
    info = call(app, "GET", "/api/ig")
    assert [a["username"] for a in info.json["accounts"]] == ["kirill_reels", "second"]
    first_id, second_id = (a["id"] for a in info.json["accounts"])
    assert info.json["default_id"] == first_id
    state = call(app, "GET", "/api/state")
    assert [a["username"] for a in state.json["accounts"]] == ["kirill_reels", "second"]
    for body in (info.body, state.body):
        assert SECRET_TOKEN.encode() not in body and other_token.encode() not in body

    with _store(gui) as s:
        job = prepared_job(s, settings, (50, 90))
    atomic_write_json(
        job.job_dir / "publish" / "captions.json",
        Captions(clips=[CaptionEntry(index=i, hook="Хук", text="Текст") for i in (1, 2)]),
    )
    pick = call(app, "PUT", f"/api/jobs/{job.id}/clips/2/account", {"account_id": second_id})
    assert pick.status == 200 and pick.json["account_id"] == second_id
    assert pick.json["template_hint"]["username"] == "second"
    reels = call(app, "GET", f"/api/jobs/{job.id}").json["reels"]
    assert {r["index"]: r["account_id"] for r in reels} == {1: None, 2: second_id}

    added = call(app, "POST", f"/api/jobs/{job.id}/queue", {}).json["added"]
    assert {r["clip"]: r["account"]["username"] for r in added} == {
        1: "kirill_reels",
        2: "second",
    }
    plan = call(app, "GET", "/api/queue").json
    assert all(r["account"] for r in plan)
    pub = next(r for r in plan if r["clip"] == 1)
    moved = call(app, "POST", f"/api/queue/{pub['id']}/account", {"account_id": second_id})
    assert moved.status == 200 and moved.json["account"]["username"] == "second"

    in_use = call(app, "DELETE", f"/api/ig/{second_id}", {})
    assert in_use.status == 409 and in_use.json["queued"] == 2
    made = call(app, "POST", f"/api/ig/{second_id}/default")
    assert made.status == 200 and made.json["is_default"]
    gone = call(app, "DELETE", f"/api/ig/{first_id}", {})
    assert gone.status == 204
    done = call(app, "DELETE", f"/api/ig/{second_id}", {"unqueue": True})
    assert done.status == 204
    assert call(app, "GET", "/api/ig").json["accounts"] == []


def test_queue_account_conflict_after_publish_started(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app, settings = gui["app"], gui["settings"]
    with _store(gui) as s:
        acc = connect(s)
        job = prepared_job(s, settings, (50,))
        services.queue_add(s, settings, job, NOW)
        pub = s.list_publications()[0]
        s.update_publication(pub.id, status=PublicationStatus.UPLOADING)
    r = call(app, "POST", f"/api/queue/{pub.id}/account", {"account_id": acc.id})
    assert r.status == 409


# --- обрезка Reel (фича 005, US2) -------------------------------------------------------


class _FrameFF:
    def __init__(self) -> None:
        self.frames: list[int] = []

    def extract_frame(self, src: Path, at_ms: int, dest: Path) -> Path:
        self.frames.append(at_ms)
        dest.write_bytes(b"\xff\xd8jpeg")
        return dest


def test_trim_edit_preview_save_and_reset(gui: dict[str, Any]) -> None:
    ff = _FrameFF()
    gui["ctx"].ffmpeg_factory = lambda: ff
    app = gui["app"]
    with _store(gui) as s:
        job = trimmable_job(s, gui["settings"])
    base = f"/api/jobs/{job.id}/clips/2"

    e = call(app, "GET", f"{base}/edit")
    assert e.status == 200, e.json
    assert (e.json["start_s"], e.json["end_s"]) == (15.0, 20.0)
    assert e.json["auto"] == {"start_s": 15.0, "end_s": 20.0}
    assert e.json["source_s"] == 60.0 and e.json["snap"] is True
    assert e.json["locked"] is False and e.json["edited"] is False
    assert e.json["words"][0].keys() == {"s", "e"} and e.json["phrases"]["starts"]

    # Конец посреди слова прилипает к концу фразы; кадры на границах по одному.
    p = call(app, "POST", f"{base}/trim/preview", {"start_s": 15.0, "end_s": 22.5})
    assert p.status == 200, p.json
    assert p.json["end_s"] == 22.05 and p.json["start_s"] == 15.0
    assert p.json["frames"]["start"].startswith("/preview/cover_")
    assert len(ff.frames) == 2
    assert call(app, "GET", p.json["frames"]["end"]).status == 200
    exact = call(
        app, "POST", f"{base}/trim/preview", {"start_s": 15.0, "end_s": 22.5, "snap": False}
    )
    assert exact.json["end_s"] == 22.5
    short = call(app, "POST", f"{base}/trim/preview", {"start_s": 15.0, "end_s": 16.0})
    assert short.status == 422 and "от 3 с" in short.json["error"]
    bad = call(app, "POST", f"{base}/trim/preview", {"start_s": "x"})
    assert bad.status == 400 and bad.json["field"] == "start_s"

    put = call(app, "PUT", f"{base}/edit", {"start_s": 15.0, "end_s": 22.5})
    assert put.status == 202 and put.json["worker"]["op"] == "trim"
    argv = gui["spawned"][-1]
    assert argv[1:3] == ["-m", "reelsclipper.worker"]
    from reelsclipper import worker

    runs = worker.list_runs(gui["settings"].data_dir)
    assert worker.cli_args(runs[0].op, runs[0].args, runs[0].job_id) == [
        "trim",
        job.id,
        "2",
        "--start",
        "15.000",
        "--end",
        "22.050",
    ]
    # Пока воркер жив, вторая правка этой задачи не принимается.
    assert call(app, "PUT", f"{base}/edit", {"end_s": 21.0}).status == 409
    assert call(app, "PUT", f"{base}/edit", {"banners": [{"x": 1}]}).status == 422


def test_trim_edit_player_window(gui: dict[str, Any]) -> None:
    """#108: окно 9:16 для предпросмотра по исходнику и кадрированию сборки."""
    app = gui["app"]
    with _store(gui) as s:
        job = trimmable_job(s, gui["settings"])
    base = f"/api/jobs/{job.id}/clips/2"

    # Клип ещё не собран: окно по центру кадра, трека нет.
    pv = call(app, "GET", f"{base}/edit").json["preview"]
    assert pv["url"] == f"/media/{job.id}/source/video.mp4?t={TOKEN}"
    assert (pv["frame_w"], pv["frame_h"], pv["crop_w"]) == (1920, 1080, 608)
    assert pv["mode"] == "center" and pv["track"] == []
    assert "video" not in pv
    assert call(app, "GET", pv["url"], token=None).status == 200

    # После сборки: время трека переведено во время исходника.
    meta = job.job_dir / "work" / "render" / "clip_02.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        meta,
        {
            "start_s": 15.0,
            "end_s": 20.0,
            "reframe": "speaker",
            "crop_w": 608,
            "trajectory": {"times": [0.0, 2.5], "xs": [100.0, 400.5]},
        },
    )
    pv = call(app, "GET", f"{base}/edit").json["preview"]
    assert pv["mode"] == "speaker" and pv["track"] == [[15.0, 100.0], [17.5, 400.5]]

    # Битые метаданные сборки не ломают вкладку.
    meta.write_text("{", encoding="utf-8")
    assert call(app, "GET", f"{base}/edit").json["preview"]["track"] == []
    # Неизвестен размер исходника: предпросмотра нет, остальное работает.
    atomic_write_json(job.job_dir / "source" / "source.json", {"duration_s": 60.0})
    e = call(app, "GET", f"{base}/edit")
    assert e.status == 200 and e.json["preview"] is None


def test_trim_locked_and_reset(gui: dict[str, Any]) -> None:
    gui["ctx"].ffmpeg_factory = _FrameFF
    app = gui["app"]
    with _store(gui) as s:
        job = trimmable_job(s, gui["settings"])
        (pub,) = s.add_publications(job.id, [(1, NOW)])
        s.update_publication(
            pub.id, status=PublicationStatus.PUBLISHED, media_id="m", published_at=NOW
        )
    e = call(app, "GET", f"/api/jobs/{job.id}/clips/1/edit")
    assert e.json["locked"] is True and "опубликован" in e.json["locked_reason"]
    put = call(app, "PUT", f"/api/jobs/{job.id}/clips/1/edit", {"end_s": 6.0})
    assert put.status == 409 and "опубликован" in put.json["error"]
    assert call(app, "GET", f"/api/jobs/{job.id}/clips/9/edit").status == 404
    reset = call(app, "DELETE", f"/api/jobs/{job.id}/clips/3/edit")
    assert reset.status == 202 and reset.json["worker"]["op"] == "trim"
    from reelsclipper import worker

    run = worker.list_runs(gui["settings"].data_dir)[0]
    assert worker.cli_args(run.op, run.args, run.job_id) == ["trim", job.id, "3", "--reset"]


class _BannerFF(_FrameFF):
    def __init__(self) -> None:
        super().__init__()
        self.rendered: list[tuple[float, int]] = []

    def stream_info(self, path: Path) -> Any:
        from reelsclipper.adapters.ffmpeg import StreamInfo

        return StreamInfo(width=1080, height=1920, fps=30.0, duration_s=5.0, has_audio=True)

    def render_banner_frame(
        self, src: Path, at_s: float, ass_name: str, workdir: Path, dest: Path, overlays: Any = ()
    ) -> Path:
        assert "Style: Banner2" in (workdir / ass_name).read_text("utf-8")
        self.rendered.append((at_s, len(overlays)))
        dest.write_bytes(b"\xff\xd8jpeg")
        return dest


def test_banners_library_preview_and_save(gui: dict[str, Any]) -> None:
    import base64

    from tests.unit.test_banners_geometry import _png

    ff = _BannerFF()
    gui["ctx"].ffmpeg_factory = lambda: ff
    app = gui["app"]
    with _store(gui) as s:
        job = trimmable_job(s, gui["settings"])
    meta = job.job_dir / "work" / "metadata" / "clip_02.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"file": "clips/clip_02_00000002.mp4"}), "utf-8")

    assert call(app, "GET", "/api/banners").json == []
    t = call(
        app,
        "POST",
        "/api/banners",
        {"name": "Скидка", "kind": "text", "text": "−20%", "style": {"backdrop_opacity": 80}},
    )
    assert t.status == 201, t.json
    assert t.json["style"]["backdrop_opacity"] == 80 and t.json["image_url"] is None
    data = base64.b64encode(_png(40, 20)).decode()
    img = call(
        app,
        "POST",
        "/api/banners",
        {"name": "Промо", "kind": "image", "file": {"name": "p.png", "data": data}},
    )
    assert img.status == 201 and img.json["image"].startswith("banners/")
    assert call(app, "GET", img.json["image_url"]).status == 200
    dup = call(app, "POST", "/api/banners", {"name": "скидка", "kind": "text", "text": "x"})
    assert dup.status == 422 and "уже есть" in dup.json["error"]
    jpeg = base64.b64encode(b"\xff\xd8jpeg" * 10).decode()
    bad = call(app, "POST", "/api/banners", {"name": "J", "kind": "image", "file": {"data": jpeg}})
    assert bad.status == 422 and "PNG" in bad.json["error"]
    assert [b["name"] for b in call(app, "GET", "/api/banners").json] == ["Промо", "Скидка"]

    base = f"/api/jobs/{job.id}/clips/2"
    placed = [
        {
            "banner_id": img.json["id"],
            "kind": "image",
            "image": img.json["image"],
            "x": 0.8,
            "y": 0.9,
            "width": 0.3,
            "start_s": 1,
            "end_s": 3,
        },
        {"banner_id": t.json["id"], "kind": "text", "text": "−20%", "y": 0.62, "width": 0.8},
    ]
    p = call(app, "POST", f"{base}/banners/preview", {"at_s": 2.0, "banners": placed})
    assert p.status == 200, p.json
    assert p.json["frame"].startswith("/preview/cover_") and ff.rendered == [(2.0, 1)]
    assert call(app, "GET", p.json["frame"]).status == 200
    assert any("субтитры" in w for w in p.json["warnings"])

    too_long = [dict(placed[0], end_s=9.0)]
    r = call(app, "PUT", f"{base}/edit", {"banners": too_long})
    assert r.status == 422 and "длится" in r.json["error"]
    both = call(app, "PUT", f"{base}/edit", {"banners": placed, "end_s": 21.0})
    assert both.status == 422
    put = call(app, "PUT", f"{base}/edit", {"banners": placed})
    assert put.status == 202 and put.json["worker"]["op"] == "banners"
    from reelsclipper import worker

    run = worker.list_runs(gui["settings"].data_dir)[0]
    argv = worker.cli_args(run.op, run.args, run.job_id)
    assert argv[:5] == ["banner", "set", job.id, "2", "--data"]
    assert json.loads(argv[5])[0]["image"] == img.json["image"]

    assert call(app, "DELETE", f"/api/banners/{t.json['id']}").status == 204
    assert call(app, "DELETE", f"/api/banners/{t.json['id']}").status == 404


# --- свой ролик (фича 005, US5, T054) ----------------------------------------------------


def _upload(gui: dict[str, Any], data: bytes, name: str = "Мой ролик.mp4") -> Any:
    from urllib.parse import quote

    return call(
        gui["app"],
        "POST",
        "/api/uploads",
        data,
        content_type="application/octet-stream",
        headers={"X-Filename": quote(name)},  # окно шлёт encodeURIComponent(имя)
    )


def test_upload_stream_job_and_delete(
    gui: dict[str, Any], video_factory: Any, tmp_path: Path
) -> None:
    from reelsclipper import uploads

    video = video_factory(width=180, height=320, duration_s=4.0)
    assert call(gui["app"], "POST", "/api/uploads", {"x": 1}).status == 400  # JSON вместо файла
    bad = _upload(gui, b"not a video" * 50)
    assert bad.status == 422 and "не видео" in bad.json["error"]
    r = _upload(gui, video.path.read_bytes())
    assert r.status == 201, r.json
    up = r.json
    assert up["name"] == "Мой ролик.mp4"
    assert (up["width"], up["height"]) == (180, 320) and not up["reframe"]
    assert any("1080" in w for w in up["warnings"])
    # Удаление загрузки, из которой не стали делать задачу.
    gone = _upload(gui, video.path.read_bytes()).json["upload_id"]
    assert call(gui["app"], "DELETE", f"/api/uploads/{gone}").status == 204
    assert not list(uploads.uploads_dir(gui["settings"]).glob(f"{gone}.*"))
    # Задача: проверки тела, затем воркер «upload --job».
    r = call(gui["app"], "POST", "/api/jobs/upload", {"upload_id": up["upload_id"], "publish": "x"})
    assert r.status == 400 and r.json["field"] == "publish"
    r = call(
        gui["app"],
        "POST",
        "/api/jobs/upload",
        {"upload_id": up["upload_id"], "publish": {"at": "вчера"}},
    )
    assert r.status == 422 and r.json["field"] == "at"
    r = call(
        gui["app"],
        "POST",
        "/api/jobs/upload",
        {
            "upload_id": up["upload_id"],
            "subtitles": True,
            "publish": {"at": "02.12.2026 19:00"},
        },
    )
    assert r.status == 202, r.json
    job_id = r.json["job_id"]
    assert r.json["worker"]["op"] == "upload" and r.json["worker"]["job_id"] == job_id
    from reelsclipper import worker

    assert worker.cli_args("upload", {}, job_id) == ["upload", "--job", job_id]
    with _store(gui) as s:
        job = s.get_job(job_id)
    opts = uploads.load_options(job)
    assert opts is not None and opts.subtitles and opts.publish == "at"
    assert opts.at is not None and opts.at.isoformat() == "2026-12-02T16:00:00+00:00"
    assert (job.job_dir / uploads.RAW_FILE).exists()
    # Загрузка ушла в задачу: второй раз её не взять.
    again = call(gui["app"], "POST", "/api/jobs/upload", {"upload_id": up["upload_id"]})
    assert again.status == 404
    listed = call(gui["app"], "GET", "/api/jobs").json
    row = next(j for j in listed if j["id"] == job_id)
    assert row["kind"] == "upload" and row["kind_label"] == "Свой ролик"
    assert row["title"] == "file://Мой ролик.mp4"  # название из файла после этапа загрузки


# --- окно аккаунта (#114) ------------------------------------------------------------------


def _published(gui: dict[str, Any], account_id: int | None, n: int, media: str) -> None:
    with _store(gui) as s:
        job = prepared_job(s, gui["settings"], tuple(50 for _ in range(n)))
        services.queue_add(s, gui["settings"], job, NOW, account_id=account_id)
        for i, pub in enumerate(p for p in s.list_publications() if p.job_id == job.id):
            s.update_publication(
                pub.id,
                status=PublicationStatus.PUBLISHED,
                media_id=f"{media}{i}",
                permalink=f"https://www.instagram.com/reel/{media}{i}/",
                published_at=NOW,
            )


def test_account_detail_stats_cache_and_refresh(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app, ig = gui["app"], gui["ig"]
    second = FakeInstagram(user_id="222", username="second")
    other_token = "IGAAsecondAccountToken123456789"
    gui["ctx"].client_factory = lambda settings, token, user_id=None: (
        second if token == other_token else ig
    )
    call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    call(app, "POST", "/api/ig/login", {"token": other_token})
    first_id, second_id = (a["id"] for a in call(app, "GET", "/api/ig").json["accounts"])
    _published(gui, None, 2, "a")
    _published(gui, second_id, 1, "b")
    ig.stats = {
        "a0": {"likes": 10, "comments": 1, "views": None},
        "a1": {"likes": 30, "comments": 4, "views": None},
    }

    r = call(app, "GET", f"/api/ig/{first_id}/detail")
    assert r.status == 200
    d = r.json
    assert SECRET_TOKEN.encode() not in r.body
    assert d["account"]["username"] == "kirill_reels"
    assert d["login"].startswith("Instagram Login")
    assert d["quota"] == {"used": 0, "total": 100} and d["problem"] is None
    assert sorted(x["permalink"] for x in d["reels"]) == [
        "https://www.instagram.com/reel/a0/",
        "https://www.instagram.com/reel/a1/",
    ]
    assert d["totals"] == {"reels": 2, "likes": 40, "comments": 5, "views": None, "stories": 0}
    assert d["stats_problem"] is None and d["stats_updated_at"]
    assert len([c for c in ig.calls if c[0] == "stats"]) == 2

    # Меньше суток: из базы, без запросов; кнопка «Обновить» запрашивает заново.
    ig.stats["a0"] = {"likes": 99, "comments": 1, "views": 500}
    assert call(app, "GET", f"/api/ig/{first_id}/detail").json["totals"]["likes"] == 40
    assert len([c for c in ig.calls if c[0] == "stats"]) == 2
    fresh = call(app, "GET", f"/api/ig/{first_id}/detail?refresh=1").json
    assert fresh["totals"]["likes"] == 129 and fresh["totals"]["views"] == 500

    # Через сутки обновляется само; ошибка сети оставляет сохранённое и объясняет.
    gui["ctx"].now = lambda: NOW + timedelta(hours=25)
    ig.fail["stats"] = IgTransientError("сеть упала")
    late = call(app, "GET", f"/api/ig/{first_id}/detail").json
    assert late["totals"]["likes"] == 129 and "не обновилась" in late["stats_problem"]

    other = call(app, "GET", f"/api/ig/{second_id}/detail").json
    assert [x["permalink"] for x in other["reels"]] == ["https://www.instagram.com/reel/b0/"]
    assert call(app, "GET", "/api/ig/999/detail").status == 404


def test_account_detail_without_access_shows_saved(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app = gui["app"]
    call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    aid = call(app, "GET", "/api/ig").json["accounts"][0]["id"]
    _published(gui, None, 1, "a")
    call(app, "POST", "/api/ig/logout")
    d = call(app, "GET", f"/api/ig/{aid}/detail").json
    assert d["problem"] and d["quota"] is None
    assert d["totals"]["reels"] == 1 and d["totals"]["likes"] is None
    assert "нет доступа" in d["stats_problem"]
    assert not [c for c in gui["ig"].calls if c[0] == "stats"]


def test_account_detail_skips_deleted_reel(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    from reelsclipper.errors import IgError

    app, ig = gui["app"], gui["ig"]
    call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    aid = call(app, "GET", "/api/ig").json["accounts"][0]["id"]
    _published(gui, None, 2, "a")
    ig.stats = {"a1": {"likes": 7, "comments": 0, "views": None}}
    real = ig.media_stats

    def flaky(media_id: str) -> dict[str, int | None]:
        if media_id == "a0":
            raise IgError("Reel удалён", 100)
        return real(media_id)

    ig.media_stats = flaky  # type: ignore[method-assign]
    d = call(app, "GET", f"/api/ig/{aid}/detail").json
    assert d["stats_problem"] is None and d["totals"]["likes"] == 7
    stat_calls = len([c for c in ig.calls if c[0] == "stats"])
    call(app, "GET", f"/api/ig/{aid}/detail")
    # Удалённый Reel не опрашивается повторно: статистика свежая.
    assert len([c for c in ig.calls if c[0] == "stats"]) == stat_calls


# --- «Аналитика» (#115) --------------------------------------------------------------------

EAA_TOKEN = "EAAfacebookLoginToken1234567890"


def _video(i: int, likes: int | None, kind: bool = True) -> dict[str, Any]:
    return {
        "id": f"m{i}",
        "permalink": f"https://www.instagram.com/reel/m{i}/",
        "thumb": f"https://cdn.example/m{i}.jpg",
        "caption": f"Ролик {i}",
        "timestamp": f"2026-12-0{(i % 7) + 1}T10:00:00+0000",
        "video": kind,
        "likes": likes,
        "comments": i,
        "views": None,
    }


def _channel_media(spike_likes: int, count: int = 25) -> list[dict[str, Any]]:
    rows = [_video(i, 100 + i) for i in range(count)]
    rows[3] = _video(3, spike_likes)
    rows.append(_video(99, 5000, kind=False))  # фото не считается
    return rows


def _login_eaa(gui: dict[str, Any]) -> int:
    ok = call(gui["app"], "POST", "/api/ig/login", {"token": EAA_TOKEN, "ig_user_id": "1784"})
    assert ok.status == 200
    return int(call(gui["app"], "GET", "/api/ig").json["accounts"][0]["id"])


def test_analytics_viral_carousel_and_channels(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    ig.channels = {
        "hot.channel": _channel_media(900),
        "calm.channel": [_video(i, 50) for i in range(10)],
    }

    added = call(
        app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "@Hot.Channel"}
    )
    assert added.status == 200 and added.json["username"] == "hot.channel"
    assert (
        call(
            app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "hot.channel"}
        ).status
        == 409
    )
    assert (
        call(
            app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "bad name!"}
        ).status
        == 422
    )
    call(app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "calm.channel"})
    call(app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "private.one"})

    r = call(app, "GET", "/api/analytics")
    assert r.status == 200 and EAA_TOKEN.encode() not in r.body
    d = r.json
    assert d["account_id"] == aid and d["discovery"] and d["problem"] is None
    by_name = {c["username"]: c for c in d["channels"]}
    assert by_name["hot.channel"]["status"] == "ok" and by_name["hot.channel"]["videos"] == 25
    assert by_name["private.one"]["status"] == "unavailable" and by_name["private.one"]["error"]
    # Один залетевший ролик: 900 лайков при медиане около 112; у ровного канала их нет.
    assert [v["media_id"] for v in d["viral"]] == ["m3"]
    top = d["viral"][0]
    assert top["channel"] == "hot.channel" and top["likes"] == 900 and top["times"] >= 7
    assert top["permalink"].startswith("https://") and top["thumb"]
    assert len([c for c in ig.calls if c[0] == "discovery"]) == 3

    # Меньше суток: из базы; «Обновить» запрашивает снова.
    call(app, "GET", "/api/analytics")
    assert len([c for c in ig.calls if c[0] == "discovery"]) == 3
    call(app, "GET", "/api/analytics?refresh=1")
    assert len([c for c in ig.calls if c[0] == "discovery"]) == 6

    # Удаление канала убирает его ролики из карусели.
    cid = by_name["hot.channel"]["id"]
    assert call(app, "DELETE", f"/api/analytics/channels/{cid}").status == 204
    assert call(app, "DELETE", f"/api/analytics/channels/{cid}").status == 404
    assert call(app, "GET", "/api/analytics").json["viral"] == []


def test_analytics_top_ten_and_network_error_keeps_saved(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    from reelsclipper.errors import IgTransientError

    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    rows = [_video(i, 10) for i in range(14)]
    for i in range(12):
        rows[i] = _video(i, 1000 + i)  # 12 залетевших из 14, медиана большая
    rows += [_video(20 + i, 10) for i in range(11)]
    ig.channels = {"big": rows}
    call(app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "big"})
    d = call(app, "GET", "/api/analytics").json
    assert len(d["viral"]) == 10
    assert d["viral"][0]["likes"] >= d["viral"][-1]["likes"]

    ig.fail["discovery"] = IgTransientError("сеть упала")
    again = call(app, "GET", "/api/analytics?refresh=1").json
    assert again["problem"] and "не обновилось" in again["problem"].lower()
    assert len(again["viral"]) == 10


def test_analytics_needs_facebook_token(gui: dict[str, Any], memory_keyring: MemoryKeyring) -> None:
    app = gui["app"]
    assert call(app, "GET", "/api/analytics").json["accounts"] == []
    call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    aid = call(app, "GET", "/api/ig").json["accounts"][0]["id"]
    call(app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "someone"})
    d = call(app, "GET", "/api/analytics").json
    assert d["discovery"] is False and "Facebook Login" in d["problem"]
    assert d["channels"][0]["status"] == "new" and not [
        c for c in gui["ig"].calls if c[0] == "discovery"
    ]
    assert call(app, "GET", "/api/analytics?account=999").status == 404
    assert call(app, "GET", "/api/analytics?account=x").status == 400


def test_analytics_transient_error_per_channel_continues(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    from reelsclipper.errors import IgTransientError

    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    ig.channels = {"one": _channel_media(900), "two": [_video(i, 40) for i in range(5)]}
    for name in ("one", "two"):
        call(app, "POST", "/api/analytics/channels", {"account_id": aid, "username": name})
    ig.fail["discovery"] = IgTransientError("лимит запросов")
    d = call(app, "GET", "/api/analytics").json
    by = {c["username"]: c for c in d["channels"]}
    assert by["one"]["status"] == "error" and "лимит" in by["one"]["error"]
    assert by["two"]["status"] == "ok" and by["two"]["videos"] == 5
    assert "@one" in d["problem"]
    # Другая ошибка Instagram (не «не найден») не делает канал недоступным.
    ig.fail["discovery"] = IgError("Permission denied", 10)
    again = call(app, "GET", "/api/analytics?refresh=1").json
    assert {c["username"]: c["status"] for c in again["channels"]}["one"] == "error"


def test_account_stories_toggle(gui: dict[str, Any], memory_keyring: MemoryKeyring) -> None:
    app = gui["app"]
    call(app, "POST", "/api/ig/login", {"token": SECRET_TOKEN})
    (acc,) = call(app, "GET", "/api/ig").json["accounts"]
    assert acc["stories_enabled"] is False
    r = call(app, "POST", f"/api/ig/{acc['id']}/stories", {"enabled": True})
    assert r.status == 200 and r.json["stories_enabled"] is True
    assert call(app, "GET", "/api/ig").json["accounts"][0]["stories_enabled"] is True
    assert call(app, "POST", "/api/ig/999/stories", {"enabled": True}).status == 404


# --- Хештеги (#171) ------------------------------------------------------------------------


def _tagged(i: int, likes: int, caption: str) -> dict[str, Any]:
    return {**_video(i, likes), "caption": caption}


def test_hashtag_ranking_viral_first(gui: dict[str, Any], memory_keyring: MemoryKeyring) -> None:
    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    rows = [_tagged(i, 100, "обычный #Кино #фильм") for i in range(10)]
    rows[0] = _tagged(0, 900, "залёт #Кино #хит #123")
    ig.channels = {"hot": rows}
    call(app, "POST", "/api/analytics/channels", {"account_id": aid, "username": "hot"})
    call(app, "GET", "/api/analytics")
    d = call(app, "GET", f"/api/analytics/hashtags?account={aid}").json
    tags = [r["tag"] for r in d["ranking"]]
    top = d["ranking"][0]
    assert top["tag"] == "кино" and top["viral"] == 1 and top["posts"] == 10
    assert "123" not in tags and d["quota"] == {**d["quota"], "used": 0, "total": 30}
    assert call(app, "GET", "/api/analytics/hashtags").status == 400


def test_hashtag_search_counts_unique_and_limit(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    ig.hashtags = {"кино": [_tagged(1, 50, "x #кино #хит"), _tagged(2, 70, "y #кино #хит #драма")]}
    r = call(app, "POST", "/api/analytics/hashtags/search", {"account_id": aid, "tag": "#Кино"})
    assert r.status == 200 and r.json["tag"] == "кино" and len(r.json["media"]) == 2
    assert r.json["near"][0] == {"tag": "хит", "posts": 2}
    assert r.json["quota"]["used"] == 1
    # Тот же хештег не занимает лимит повторно.
    call(app, "POST", "/api/analytics/hashtags/search", {"account_id": aid, "tag": "кино"})
    assert call(app, "GET", f"/api/analytics/hashtags?account={aid}").json["quota"]["used"] == 1
    with Store(gui["settings"].db_path) as s:
        for i in range(29):
            s.hashtag_add(aid, f"t{i}", NOW)
    full = call(app, "POST", "/api/analytics/hashtags/search", {"account_id": aid, "tag": "новый"})
    assert full.status == 409 and "30 разных" in full.json["error"]
    again = call(app, "POST", "/api/analytics/hashtags/search", {"account_id": aid, "tag": "кино"})
    assert again.status == 200


def test_hashtag_search_needs_facebook_key_and_access(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app = gui["app"]
    ok = call(app, "POST", "/api/ig/login", {"token": "IGAAinstagramLoginToken123456789"})
    assert ok.status == 200
    aid = int(call(app, "GET", "/api/ig").json["accounts"][0]["id"])
    bad = call(app, "POST", "/api/analytics/hashtags/search", {"account_id": aid, "tag": "кино"})
    assert bad.status == 409 and "Facebook Login" in bad.json["error"]


def test_hashtag_search_without_public_content_access(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    ig.fail["hashtag"] = IgError("Application does not have permission", 10)
    r = call(app, "POST", "/api/analytics/hashtags/search", {"account_id": aid, "tag": "кино"})
    assert r.status == 409 and "Public Content Access" in r.json["error"]
    assert call(app, "GET", f"/api/analytics/hashtags?account={aid}").json["quota"]["used"] == 0


# --- Директ: автоответ (#173) --------------------------------------------------------------


def _dm_msg(mid: str, sender: str, text: str) -> dict[str, Any]:
    at = (NOW - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    return {"id": f"c{mid}", "messages": [{"id": mid, "at": at, "from_id": sender, "text": text}]}


def test_dm_rules_toggle_check_and_disclosure(
    gui: dict[str, Any], memory_keyring: MemoryKeyring
) -> None:
    app, ig = gui["app"], gui["ig"]
    aid = _login_eaa(gui)
    st = call(app, "GET", "/api/dm").json
    assert st["accounts"][0]["enabled"] is False and st["disclosure"] == "Это автоответ."
    # Выключено: проверка отказывает.
    assert call(app, "POST", f"/api/ig/{aid}/dm/check", {}).status == 422
    bad = call(app, "POST", f"/api/ig/{aid}/dm/rules", {"keywords": "цена", "reply": ""})
    assert bad.status == 422
    ok = call(app, "POST", f"/api/ig/{aid}/dm/rules", {"keywords": "Цена", "reply": "Дорого"})
    assert ok.status == 200 and ok.json["keywords"] == ["цена"]
    assert call(app, "POST", f"/api/ig/{aid}/dm", {"enabled": "да"}).status == 400
    on = call(app, "POST", f"/api/ig/{aid}/dm", {"enabled": True})
    assert on.status == 200 and on.json["enabled"] is True
    # Сообщение пришло до включения (включено «сейчас» = NOW): не трогаем.
    ig.conversations = [_dm_msg("m1", "u1", "цена?")]
    res = call(app, "POST", f"/api/ig/{aid}/dm/check", {})
    assert res.status == 200 and res.json["replied"] == 0 and ig.sent_dms == []
    # Пометку можно выключить и вернуть.
    assert call(app, "PUT", "/api/dm/disclosure", {"text": ""}).json["disclosure"] == ""
    assert call(app, "PUT", "/api/dm/disclosure", {"text": None}).json["disclosure"] == (
        "Это автоответ."
    )
    rid = ok.json["id"]
    assert call(app, "DELETE", f"/api/ig/{aid}/dm/rules/{rid}").status == 204
    assert call(app, "DELETE", f"/api/ig/{aid}/dm/rules/{rid}").status == 422
    assert call(app, "POST", "/api/ig/999/dm", {"enabled": True}).status == 404
