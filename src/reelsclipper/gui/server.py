"""Локальный HTTP API окна (contracts/gui-api.md).

Bottle-приложение, которое pywebview поднимает на 127.0.0.1. Каждый запрос к ``/api``
несёт секрет сессии в ``X-RC-Token``, к ``/media`` и ``/thumb`` в параметре ``t``. Логика
берётся из ``services.py`` (как у CLI), тяжёлые операции уходят в воркеры.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import wraps
from importlib import resources
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import quote, unquote, urlparse

import bottle
from bottle import Bottle, HTTPResponse, request, response, static_file

from reelsclipper import (
    account_detail,
    accounts,
    analytics,
    chat,
    dashboard,
    dm,
    envfile,
    films,
    hashtags,
    metadata_view,
    posts,
    report_bundle,
    services,
    telegram,
    templates,
    updater,
    uploads,
    warmup,
    worker,
)
from reelsclipper.adapters.telegram import TelegramError
from reelsclipper.adapters.tiktok import TikTokError
from reelsclipper.adapters.youtube import YouTubeError
from reelsclipper.assets import ICON_PNG
from reelsclipper.config import Settings, load_settings
from reelsclipper.locks import is_locked, job_lock_path
from reelsclipper.models import (
    MAX_CLIPS,
    MAX_PUBLISH_ATTEMPTS,
    MIN_CLIPS,
    STAGES,
    ContentType,
    IgAccount,
    Job,
    JobKind,
    JobStatus,
    PosterOption,
    PostKind,
    Publication,
    PublicationStatus,
    Stage,
    TgPost,
    TtPost,
    YtPost,
    utcnow,
)
from reelsclipper.pipeline import LABELS
from reelsclipper.progress import eta_seconds, stage_progress
from reelsclipper.publisher import read_progress
from reelsclipper.secrets import can_store, mask
from reelsclipper.services import (
    QUEUE_LABELS,
    TG_LABELS,
    TT_LABELS,
    TYPE_LABELS,
    YT_LABELS,
    ServiceError,
)
from reelsclipper.store import (
    AccountNotFound,
    ChannelConflict,
    ChannelNotFound,
    JobNotFound,
    Store,
    StoreError,
)

STATIC = resources.files("reelsclipper.gui") / "static"
JOB_LIMIT = 50
# Эндпоинты с сырым телом вместо JSON (свой ролик, contracts/gui-api.md).
RAW_BODY = frozenset({"uploads_create", "posts_file_create"})
SCHEDULER_TTL_S = 20.0
STATUS_LABELS = {
    "created": "в очереди обработки",
    "running": "идёт",
    "waiting_selection": "ждёт выбора",
    "done": "готово",
    "failed": "ошибка",
    "interrupted": "прервана",
}


def _cli() -> Any:
    from reelsclipper import cli

    return cli


@dataclass
class GuiContext:
    """Всё, что серверу нужно снаружи; тесты подменяют поля фейками."""

    token: str
    settings_loader: Callable[[], Settings] = load_settings
    spawner: worker.Spawner | None = None
    client_factory: Callable[..., Any] = field(
        default=lambda *a, **kw: _cli().make_instagram(*a, **kw)
    )
    adapters_factory: Callable[[Settings], Any] = field(default=lambda s: _cli().make_adapters(s))
    now: Callable[[], datetime] = utcnow
    opener: Callable[[Path], None] | None = None
    # Фича 005: показать файл в Finder и папка «Загрузки»; тесты подменяют.
    revealer: Callable[[Path], None] | None = None
    downloads: Callable[[], Path] | None = None
    workdir: Path = field(default_factory=Path.cwd)
    ffmpeg_factory: Callable[[], Any] | None = None
    tmdb_factory: Callable[[str], Any] = field(default_factory=lambda: _tmdb_client)
    tg_factory: Callable[[str], Any] = field(default_factory=lambda: _tg_client)
    stop_worker: Callable[[Path, worker.WorkerRun], bool] = worker.stop
    # YouTube (#143): вход в браузере и проверка канала; тесты подменяют фейками.
    yt_login: Callable[[Any], str] = field(default_factory=lambda: _yt_login)
    yt_client: Callable[[Any], Any] = field(default_factory=lambda: _yt_client)
    # TikTok (#165): вход в браузере и проверка аккаунта; тесты подменяют фейками.
    tt_login: Callable[[Any, str, int], Any] = field(default_factory=lambda: _tt_login)
    tt_client: Callable[..., Any] = field(default_factory=lambda: _tt_client)
    # Обновление (#153): git и uv; тесты подменяют на фейк.
    update_run: Callable[..., Any] = field(default=subprocess.run)
    update_dir: Path | None = None  # корень установки; по умолчанию по расположению пакета
    _yt_logins: dict[int, dict[str, Any]] = field(default_factory=dict)
    _yt_lock: Any = field(default_factory=lambda: __import__("threading").RLock())
    _tt_logins: dict[int, dict[str, Any]] = field(default_factory=dict)
    _sched_cache: tuple[float, dict[str, Any]] | None = None

    def settings(self) -> Settings:
        return self.settings_loader()

    def ffmpeg(self) -> Any:
        """ffmpeg для предпросмотра обложки (фича 004); тесты подменяют ``ffmpeg_factory``."""
        if self.ffmpeg_factory is not None:
            return self.ffmpeg_factory()
        from reelsclipper.adapters.ffmpeg import FFmpeg

        return FFmpeg()


def _tg_client(token: str) -> Any:
    from reelsclipper.adapters.telegram import TelegramClient

    return TelegramClient(token)


def _yt_login(creds: Any) -> str:
    from reelsclipper.adapters.youtube import login

    return login(creds)


def _yt_client(creds: Any) -> Any:
    from reelsclipper.adapters.youtube import YouTubeClient

    return YouTubeClient(creds)


def _tt_login(creds: Any, mode: str, port: int) -> Any:
    from reelsclipper.adapters.tiktok import login

    return login(creds, mode=mode, port=port)


def _tt_client(creds: Any, on_refresh: Any = None) -> Any:
    from reelsclipper.adapters.tiktok import TikTokClient

    return TikTokClient(creds, on_refresh=on_refresh)


def _tmdb_client(key: str) -> Any:
    from reelsclipper.adapters.tmdb import TmdbClient

    return TmdbClient(key)


class ApiError(Exception):
    def __init__(self, status: int, message: str, field: str | None = None, code: int = 2):
        super().__init__(message)
        self.status, self.message, self.field, self.code = status, message, field, code


def _json(data: Any, status: int = 200) -> HTTPResponse:
    body = json.dumps(data, ensure_ascii=False, default=str)
    return HTTPResponse(
        body=body,
        status=status,
        headers={"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
    )


def _error(status: int, message: str, field: str | None = None, code: int = 2) -> HTTPResponse:
    return _json({"error": mask(message), "field": field, "code": code}, status)


_SERVICE_STATUS = {1: 502, 2: 422, 5: 409}


def _is_int(value: Any) -> bool:
    """Целое из JSON; ``true``/``false`` в Python тоже int, их отсекаем."""
    return isinstance(value, int) and not isinstance(value, bool)


def _service_status(exc: ServiceError) -> int:
    return _SERVICE_STATUS.get(exc.code, 422)


STEP_LABELS = {
    "uploading": "Загрузка видео в Instagram",
    "processing": "Instagram обрабатывает видео",
    "publishing": "Публикация",
}


def readable_error(text: str) -> str:
    """Причина ошибки публикации человеческими словами (просьба владельца, приёмка 003)."""
    low = text.lower()
    m = re.search(r"http (\d{3})", low)
    if m and m.group(1).startswith("5"):
        return f"Сервер Instagram временно недоступен (код {m.group(1)}). Это сбой на их стороне."
    if (m and m.group(1) == "429") or "лимит" in low or "limit" in low:
        return "Instagram ограничил число запросов или публикаций."
    if "вовремя" in low or "timeout" in low:
        return "Instagram не ответил вовремя. Проверь интернет."
    if "нет связи" in low or "обрыв" in low:
        return "Нет связи с Instagram. Проверь интернет."
    if "не обработал" in low:
        return f"Instagram не принял видео: {text.split(':', 1)[-1].strip()}"
    if "слишком долго" in low:
        return "Instagram слишком долго обрабатывает видео. Попробуй опубликовать заново."
    if "не найден" in low:
        return "Файл Reel не найден на диске. Подготовь задачу заново."
    return text


def publish_progress(settings: Settings, p: Publication) -> dict[str, Any] | None:
    """Шаг идущей публикации, с какого времени и процент загрузки."""
    if p.status.value not in STEP_LABELS:
        return None
    data = read_progress(settings.data_dir, p.id) or {}
    step = p.status.value
    pct = None
    if data.get("step") == step and step == "uploading":
        done, total = data.get("done"), data.get("total")
        if isinstance(done, int) and isinstance(total, int) and total > 0:
            pct = min(100, round(done * 100 / total))
    since = data.get("since") if data.get("step") == step else None
    return {"step": step, "label": STEP_LABELS[step], "percent": pct, "since": since}


def _local(settings: Settings, when: datetime | None) -> str | None:
    return f"{when.astimezone(settings.tz):%d.%m %H:%M}" if when else None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def make_app(ctx: GuiContext) -> Bottle:
    app = Bottle()
    # PNG баннера до 5 МБ приходит в base64 (фича 005, US6): ~6,7 МБ JSON.
    bottle.BaseRequest.MEMFILE_MAX = 8 * 1024 * 1024
    # Загрузки старше суток, из которых так и не создали задачу (contracts/gui-api.md).
    with contextlib.suppress(Exception):
        uploads.cleanup(ctx.settings())
    with contextlib.suppress(Exception):
        posts.cleanup_staging(ctx.settings())

    def media_token_ok() -> bool:
        return hmac.compare_digest(str(request.query.get("t") or ""), ctx.token)

    def api(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not hmac.compare_digest(request.get_header("X-RC-Token") or "", ctx.token):
                return _error(403, "Нет доступа")
            if request.method in ("POST", "PUT"):
                ctype = (request.content_type or "").split(";")[0].strip()
                want = "application/octet-stream" if fn.__name__ in RAW_BODY else "application/json"
                if ctype != want:
                    return _error(400, "Нужен JSON" if want == "application/json" else "Нужен файл")
            try:
                result = fn(*args, **kwargs)
            except ApiError as exc:
                return _error(exc.status, exc.message, exc.field, exc.code)
            except ServiceError as exc:
                return _error(_service_status(exc), exc.message, exc.field, exc.code)
            except envfile.SettingsError as exc:
                return _error(422, exc.message, exc.field)
            except JobNotFound:
                return _error(404, "Задача не найдена")
            except templates.TemplatesError as exc:
                return _error(exc.status, exc.message, exc.field, exc.code)
            except films.FilmsError as exc:
                return _error(exc.status, exc.message, exc.field)
            except uploads.UploadError as exc:
                return _error(exc.status, exc.message, None, exc.code)
            if isinstance(result, HTTPResponse):
                return result
            return _json(result, response.status_code)

        return wrapper

    def body() -> dict[str, Any]:
        data = request.json
        return data if isinstance(data, dict) else {}

    def store() -> Store:
        return Store(ctx.settings().db_path)

    def get_job(s: Store, job_id: str) -> Job:
        try:
            return s.get_job(job_id)
        except JobNotFound:
            raise ApiError(404, f"Задача не найдена: {job_id}") from None

    def spawn(op: worker.Op, args: dict[str, Any], job_id: str | None = None) -> dict[str, Any]:
        run = worker.spawn(ctx.settings().data_dir, op, args, job_id, spawner=ctx.spawner)
        return {"worker": worker_view(run)}

    def busy_with(job_id: str) -> worker.WorkerRun | None:
        for run in worker.list_runs(ctx.settings().data_dir):
            if run.job_id == job_id and run.status in worker.ACTIVE and worker.pid_alive(run.pid):
                return run
        return None

    # --- представления --------------------------------------------------------------

    def worker_view(run: worker.WorkerRun) -> dict[str, Any]:
        return {
            "id": run.id,
            "op": run.op,
            "label": worker.LABELS.get(run.op, run.op),
            "job_id": run.job_id,
            "url": run.args.get("url") if run.op == "run" else None,
            "status": run.status,
            "message": mask(run.message) if run.message else None,
            "created_at": run.created_at,
            "finished_at": run.finished_at,
            "exit_code": run.exit_code,
        }

    def job_title(job: Job) -> str:
        info = _read_json(job.job_dir / "source" / "info.json")
        if isinstance(info, dict) and info.get("title"):
            return str(info["title"])
        return job.url

    def source_duration(job: Job) -> float | None:
        src = _read_json(job.job_dir / "source" / "source.json")
        if isinstance(src, dict) and src.get("duration_s"):
            return float(src["duration_s"])
        return None

    def effective_status(job: Job) -> str:
        if job.status == JobStatus.RUNNING and not is_locked(job_lock_path(job.job_dir)):
            return "interrupted"
        return job.status.value

    def job_summary(s: Store, job: Job, settings: Settings) -> dict[str, Any]:
        status = effective_status(job)
        pubs = s.job_publications(job.id)
        out: dict[str, Any] = {
            "id": job.id,
            "title": job_title(job),
            "url": job.url,
            "mode": job.mode.value,
            "kind": job.kind.value,
            "kind_label": uploads.LABEL if job.kind == JobKind.UPLOAD else None,
            "created_at": job.created_at,
            "created_local": _local(settings, job.created_at),
            "status": status,
            "status_label": STATUS_LABELS.get(status, status),
            "current_stage": job.current_stage.value if job.current_stage else None,
            "current_label": LABELS[job.current_stage] if job.current_stage else None,
            "error": job.error,
            "clips": len(list((job.job_dir / "clips").glob("clip_*.mp4"))),
            "queued": sum(1 for p in pubs if p.status != PublicationStatus.REMOVED),
            "published": sum(1 for p in pubs if p.status == PublicationStatus.PUBLISHED),
            "progress": None,
        }
        if status == "running" and job.current_stage is not None:
            prog = stage_progress(job.job_dir, job.current_stage)
            out["progress"] = {
                "stage": job.current_stage.value,
                "label": LABELS[job.current_stage],
                "index": job.current_stage.order + 1,
                "total": len(STAGES),
                "fraction": round(prog.fraction, 3) if prog else None,
                "eta_s": eta_seconds(job.current_stage, prog, source_duration(job)),
            }
        return out

    def media_url(job: Job, rel: str | None) -> str | None:
        if not rel:
            return None
        return f"/media/{job.id}/{rel}?t={ctx.token}"

    def thumb_url(job: Job, kind: str, n: int) -> str:
        return f"/thumb/{job.id}/{kind}/{n}?t={ctx.token}"

    def clips_view(job: Job) -> list[dict[str, Any]]:
        report = _read_json(job.job_dir / "report.json")
        clips: list[dict[str, Any]] = []
        if isinstance(report, dict) and isinstance(report.get("clips"), list):
            for c in report["clips"]:
                clips.append(
                    {
                        "index": c.get("index"),
                        "file": c.get("file"),
                        "duration_s": c.get("duration_s"),
                        "start_s": c.get("start_s"),
                        "score": c.get("score"),
                        "reason": c.get("reason"),
                        "text": c.get("text", ""),
                    }
                )
        else:
            cand = _read_json(job.job_dir / "candidates.json") or {}
            by_rank = {c.get("id"): c for c in cand.get("candidates", []) if isinstance(c, dict)}
            for meta in sorted((job.job_dir / "clips").glob("clip_*.json")):
                m = _read_json(meta) or {}
                info = by_rank.get(m.get("candidate_id"), {})
                clips.append(
                    {
                        "index": m.get("index"),
                        "file": m.get("file"),
                        "duration_s": m.get("duration_s"),
                        "start_s": m.get("start_s"),
                        "score": info.get("score"),
                        "reason": info.get("reason"),
                        "text": info.get("text", ""),
                    }
                )
        for c in clips:
            c["url"] = media_url(job, c.get("file"))
            c["thumb"] = thumb_url(job, "clip", int(c.get("index") or 0))
        return [c for c in clips if c.get("file") and (job.job_dir / c["file"]).exists()]

    def reels_view(s: Store, job: Job) -> list[dict[str, Any]] | None:
        from reelsclipper.stages.prepare import captions_path, load_assets, load_captions
        from reelsclipper.stages.render import edit_path

        if not captions_path(job).exists():
            return None
        captions = {c.index: c for c in load_captions(job).clips}
        pubs = {p.clip_index: p for p in s.job_publications(job.id)}
        out = []
        for a in load_assets(job):
            entry = captions.get(a.clip_index)
            pub = pubs.get(a.clip_index)
            out.append(
                {
                    "index": a.clip_index,
                    "url": media_url(job, a.file),
                    "cover": media_url(job, a.cover_preview),
                    "hook": entry.hook if entry else a.hook,
                    "text": entry.text if entry else a.caption,
                    # Свои хэштеги владельца; итоговые (с шаблоном и фильмом) в "caption".
                    "hashtags": list(entry.hashtags) if entry and entry.own_tags else [],
                    "final_hashtags": list(a.hashtags),
                    "caption": a.caption,
                    "source": "owner" if entry and entry.edited else a.text_source.value,
                    "has_subtitles": a.has_subtitles,
                    "duration_s": a.duration_s,
                    # Фича 005, US2: у Reel есть обрезка владельцем (пометка «изменено»).
                    "edited": edit_path(job, a.clip_index).exists(),
                    "publish": entry.publish if entry else True,
                    # Фича 005: выбранный аккаунт Reel (None = основной).
                    "account_id": entry.account_id if entry else None,
                    "publication": pub_view(
                        ctx.settings(),
                        pub,
                        job,
                        account=acc_of(s, pub),
                        tg=s.get_tg_post(pub.id),
                        yt=s.get_yt_post(pub.id),
                        tt=s.get_tt_post(pub.id),
                    )
                    if pub
                    else None,
                }
            )
        return out

    def acc_of(s: Store, p: Publication) -> IgAccount | None:
        """Куда уйдёт Reel строки плана: свой аккаунт или (``NULL``) основной."""
        return s.get_account(p.account_id) if p.account_id else s.get_account()

    def tg_view(tg: TgPost | None) -> dict[str, Any] | None:
        """Отметка Telegram у публикации: ``None``, если канала у аккаунта не было."""
        if tg is None:
            return None
        return {
            "status": tg.status.value,
            "label": TG_LABELS[tg.status.value],
            "error": tg.error,
            "sent_at": tg.sent_at,
        }

    def yt_view(yt: YtPost | None) -> dict[str, Any] | None:
        """Отметка YouTube у публикации: ``None``, если канала у аккаунта не было."""
        if yt is None:
            return None
        return {
            "status": yt.status.value,
            "label": YT_LABELS[yt.status.value],
            "error": yt.error,
            "sent_at": yt.sent_at,
            "url": f"https://youtube.com/shorts/{yt.video_id}" if yt.video_id else None,
        }

    def tt_view(tt: TtPost | None) -> dict[str, Any] | None:
        """Отметка TikTok у публикации: ``None``, если аккаунта TikTok не было."""
        if tt is None:
            return None
        return {
            "status": tt.status.value,
            "label": TT_LABELS[tt.status.value],
            "mode": tt.mode,
            "error": tt.error,
            "sent_at": tt.sent_at,
        }

    def pub_view(
        settings: Settings,
        p: Publication,
        job: Job | None,
        hook: str = "",
        caption: str = "",
        account: IgAccount | None = None,
        tg: TgPost | None = None,
        yt: YtPost | None = None,
        tt: TtPost | None = None,
    ) -> dict[str, Any]:
        when = p.published_at if p.status == PublicationStatus.PUBLISHED else p.slot_at
        return {
            "telegram": tg_view(tg),
            "youtube": yt_view(yt),
            "tiktok": tt_view(tt),
            "account": {"id": account.id, "username": account.username} if account else None,
            "id": p.id,
            "job_id": p.job_id,
            "clip": p.clip_index,
            "slot_at": p.slot_at,
            "when_local": _local(settings, when),
            "status": p.status.value,
            "fixed": p.fixed,
            "status_label": QUEUE_LABELS[p.status.value],
            "hook": hook,
            "caption_start": " ".join(caption.split())[:90],
            "permalink": p.permalink,
            "error": p.error,
            "attempts": p.attempts,
            "retry_local": _local(settings, p.next_attempt_at) if p.next_attempt_at else None,
            "error_text": readable_error(p.error) if p.error else None,
            "max_attempts": MAX_PUBLISH_ATTEMPTS,
            "progress": publish_progress(settings, p),
            "cover": thumb_url(job, "reel", p.clip_index) if job else None,
            "job_title": job_title(job) if job else p.job_id,
        }

    def account_view(settings: Settings) -> dict[str, Any] | None:
        acc = services.get_account(settings)
        if acc is None:
            return None
        return {
            "username": acc.username,
            "type": TYPE_LABELS.get(acc.account_type.value, acc.account_type.value),
            "status": acc.status.value,
            "expires_at": acc.token_expires_at,
            "expires_local": "бессрочно"
            if services.never_expires(acc)
            else f"{acc.token_expires_at.astimezone(settings.tz):%d.%m.%Y}",
            "expired": acc.token_expires_at <= ctx.now(),
        }

    def scheduler_view(settings: Settings, fresh: bool = False) -> dict[str, Any]:
        cached = ctx._sched_cache
        if cached and not fresh and time.monotonic() - cached[0] < SCHEDULER_TTL_S:
            return cached[1]
        try:
            st = services.scheduler_state(settings)
            data: dict[str, Any] = {
                "installed": st.installed,
                "kind": st.kind,
                "kind_label": services.KIND_LABELS.get(st.kind, st.kind),
                "last_pass": _local(settings, st.last_pass),
                "next_publication": _local(
                    settings, st.next_publication.slot_at if st.next_publication else None
                ),
                "error": None,
            }
        except Exception as exc:  # планировщик ОС недоступен: окно не падает
            data = {
                "installed": False,
                "kind": None,
                "kind_label": None,
                "last_pass": None,
                "next_publication": None,
                "error": str(exc)[:200],
            }
        ctx._sched_cache = (time.monotonic(), data)
        return data

    # --- страница и медиа -----------------------------------------------------------

    @app.get("/")
    def index() -> Any:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        response.set_header("Cache-Control", "no-store")
        response.content_type = "text/html; charset=utf-8"
        return html.replace("__RC_TOKEN__", ctx.token)

    @app.get("/static/<name>")
    def static(name: str) -> Any:
        if name not in ("app.js", "app.css", "icon.png", "i18n.js", "i18n_en.js"):
            return _error(404, "Нет такого файла")
        if name == "icon.png":
            return static_file(ICON_PNG.name, root=str(ICON_PNG.parent))
        with resources.as_file(STATIC / name) as path:
            return static_file(path.name, root=str(path.parent))

    @app.get("/media/<job_id>/<rel:path>")
    def media(job_id: str, rel: str) -> Any:
        if not media_token_ok():
            return _error(403, "Нет доступа")
        with store() as s:
            try:
                job = s.get_job(job_id)
            except JobNotFound:
                return _error(404, "Задача не найдена")
        root = job.job_dir.resolve()
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return _error(404, "Файл не найден")
        return static_file(str(target.relative_to(root)), root=str(root))

    @app.get("/thumb/<job_id>/<kind>/<n:int>")
    def thumb(job_id: str, kind: str, n: int) -> Any:
        if not media_token_ok():
            return _error(403, "Нет доступа")
        with store() as s:
            try:
                job = s.get_job(job_id)
            except JobNotFound:
                return _error(404, "Задача не найдена")
        path = ensure_thumb(job, kind, n)
        if path is None:
            return _error(404, "Превью нет")
        return static_file(path.name, root=str(path.parent), mimetype="image/jpeg")

    # --- состояние ------------------------------------------------------------------

    @app.get("/api/state")
    @api
    def state() -> dict[str, Any]:
        settings = ctx.settings()
        worker.reap(settings.data_dir)
        runs = worker.list_runs(settings.data_dir)
        active = [r for r in runs if r.status in worker.ACTIVE]
        jobs: list[dict[str, Any]] = []
        if settings.db_path.exists():
            with store() as s:
                jobs = [job_summary(s, j, settings) for j in s.list_jobs(JOB_LIMIT)]
        account = account_view(settings)
        warnings = []
        if account and (account["status"] != "active" or account["expired"]):
            warnings.append("Доступ к Instagram истёк или отключён: переподключи аккаунт")
        # Фича 005: короткий список аккаунтов для выбора у Reel и в плане (без токенов).
        accs: list[dict[str, Any]] = []
        if settings.db_path.exists():
            with store() as s:
                accs = [
                    {
                        "id": a.id,
                        "username": a.username,
                        "account_key": a.account_key,
                        "is_default": a.is_default,
                        "status": a.status.value,
                    }
                    for a in s.list_accounts()
                ]
        for a in accs:
            if not a["is_default"] and a["status"] != "active":
                warnings.append(f"Доступ к @{a['username']} истёк: его Reels на паузе")
        return {
            "busy": bool(active) or any(j["status"] == "running" for j in jobs),
            "workers": [worker_view(r) for r in active + [r for r in runs if r not in active][:10]],
            "jobs": jobs,
            "account": account,
            "accounts": accs,
            "scheduler": scheduler_view(settings),
            "warnings": warnings,
            "tz": services.tz_view(settings, ctx.now()),
            "now": ctx.now(),
        }

    @app.get("/api/doctor")
    @api
    def doctor() -> list[dict[str, Any]]:
        settings = ctx.settings()
        checks = services.doctor_checks(settings, ctx.adapters_factory(settings))
        out = [{"name": c.name, "status": c.status, "text": c.text} for c in checks]
        acc = account_view(settings)
        out.append(
            {
                "name": "instagram",
                "status": "ok"
                if acc and acc["status"] == "active" and not acc["expired"]
                else "warn",
                "text": f"Instagram: @{acc['username']}, доступ до {acc['expires_local']}"
                if acc
                else "Instagram не подключён: раздел Instagram",
            }
        )
        sch = scheduler_view(settings, fresh=True)
        out.append(
            {
                "name": "scheduler",
                "status": "ok" if sch["installed"] else "warn",
                "text": "Автопубликация включена"
                if sch["installed"]
                else "Автопубликация выключена: раздел Публикации",
            }
        )
        return out

    # --- задачи (US1, US3) ----------------------------------------------------------

    @app.get("/api/jobs")
    @api
    def jobs_list() -> list[dict[str, Any]]:
        settings = ctx.settings()
        if not settings.db_path.exists():
            return []
        with store() as s:
            return [job_summary(s, j, settings) for j in s.list_jobs(200)]

    @app.post("/api/jobs")
    @api
    def jobs_create() -> dict[str, Any]:
        data = body()
        url = str(data.get("url") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ApiError(400, "Это не похоже на ссылку на ролик", "url")
        args: dict[str, Any] = {
            "url": url,
            "pick": bool(data.get("pick")),
            "new": bool(data.get("new")),
        }
        if data.get("template_id") is not None:
            with store() as s:
                templates.ensure_templates(s, ctx.settings())
                args["template"] = templates.get(s, int(data["template_id"])).id
        content = data.get("content_type") or "other"
        if content not in ("film", "other"):
            raise ApiError(400, "Тип контента: film или other", "content_type")
        args["content"] = content
        result = spawn("run", args)
        response.status = 202
        return result

    # --- свой ролик (фича 005, US5) --------------------------------------------------

    @app.post("/api/uploads")
    @api
    def uploads_create() -> dict[str, Any]:
        """Сырое тело файла читается потоком сразу в ``data_dir/uploads`` (без копии в память)."""
        settings = ctx.settings()
        try:
            length = int(request.get_header("Content-Length") or "")
        except ValueError:
            raise ApiError(411, "Нужен размер файла (Content-Length)") from None
        name = unquote(request.get_header("X-Filename") or "video")
        stream = request.environ["wsgi.input"]

        def chunks() -> Any:
            left = length
            while left > 0:
                block = stream.read(min(uploads.CHUNK, left))
                if not block:
                    break
                left -= len(block)
                yield block

        up = uploads.receive(settings, ctx.ffmpeg(), chunks(), name, declared_size=length)
        response.status = 201
        return up.view()

    @app.delete("/api/uploads/<upload_id>")
    @api
    def uploads_delete(upload_id: str) -> HTTPResponse:
        uploads.delete(ctx.settings(), upload_id)
        return HTTPResponse(status=204)

    @app.post("/api/jobs/upload")
    @api
    def jobs_upload() -> dict[str, Any]:
        data = body()
        settings = ctx.settings()
        content = data.get("content_type") or "other"
        if content not in ("film", "other"):
            raise ApiError(400, "Тип контента: film или other", "content_type")
        account_id = data.get("account_id")
        if account_id is not None and not _is_int(account_id):
            raise ApiError(400, "Аккаунт: номер", "account_id")
        raw = data.get("publish") or "none"
        at = None
        if isinstance(raw, dict):
            if not raw.get("at"):
                raise ApiError(400, "Укажи дату и время публикации", "at")
            at = services.check_upload_time(settings, str(raw["at"]), ctx.now())
            publish = "at"
        elif raw in ("none", "now", "queue"):
            publish = raw
        else:
            raise ApiError(400, "Публикация: none, now, queue или {at}", "publish")
        with store() as s:
            template_id = None
            if data.get("template_id") is not None:
                templates.ensure_templates(s, settings)
                template_id = templates.get(s, int(data["template_id"])).id
            job = uploads.create_job(
                s,
                settings,
                str(data.get("upload_id") or ""),
                subtitles=bool(data.get("subtitles")),
                hook=bool(data.get("hook")),
                content_type=content,
                account_id=account_id,
                template_id=template_id,
                publish=publish,  # type: ignore[arg-type]
                at=at,
            )
        result = spawn("upload", {}, job.id)
        response.status = 202
        return {"job_id": job.id} | result

    @app.get("/api/jobs/<job_id>")
    @api
    def job_detail(job_id: str) -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            out = job_summary(s, job, settings)
            out["stages"] = [
                {
                    "stage": r.stage.value,
                    "label": LABELS[r.stage],
                    "status": r.status.value,
                    "error": r.error,
                    "started_at": r.started_at,
                    "finished_at": r.finished_at,
                }
                for r in s.get_stages(job.id)
            ]
            out["clips"] = clips_view(job)
            out["reels"] = reels_view(s, job)
            out["prepared"] = s.stage_is_done(job, Stage.PREPARE)
            out["in_queue"] = out["queued"] > 0
            out["duration_s"] = source_duration(job)
            out["folder"] = str(job.job_dir)
            out["template"] = templates.job_state(s, settings, job).as_dict()
            out["content_type"] = job.content_type.value
            film = films.load_film(job)
            out["film"] = film.model_dump(mode="json") if film else None
            run = busy_with(job.id)
            out["worker"] = worker_view(run) if run else None
            last = [r for r in worker.list_runs(settings.data_dir) if r.job_id == job.id]
            out["last_worker"] = worker_view(last[0]) if last else None
        return out

    @app.post("/api/jobs/<job_id>/template")
    @api
    def job_template(job_id: str) -> dict[str, Any]:
        """Сменить шаблон задачи; ``apply`` сразу пересобирает её Reels (фича 004, US3)."""
        data = body()
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            tid = data.get("template_id")
            if tid is not None:
                tpl = templates.get(s, int(tid))
                # Фича 005: «Собрать по шаблону @имя» переводит задачу на аккаунт шаблона.
                if tpl.account_key != job.account_key and not data.get("switch_account"):
                    raise ApiError(409, "Шаблон другого аккаунта")
                job = s.update_job(job.id, template_id=tpl.id, account_key=tpl.account_key)
            if not data.get("apply"):
                return {"template": templates.job_state(s, settings, job).as_dict()}
            if busy_with(job.id):
                raise ApiError(409, "Задача сейчас занята, подожди")
            if not s.stage_is_done(job, Stage.METADATA):
                raise ApiError(409, "Сначала дождись готовых клипов")
        response.status = 202
        return spawn("template", {"template": job.template_id}, job_id)

    # --- шаблоны (фича 004, contracts/gui-api.md) -----------------------------------

    @app.get("/api/templates")
    @api
    def templates_list() -> dict[str, Any]:
        with store() as s:
            return templates.list_views(s, ctx.settings())

    @app.get("/api/templates/samples")
    @api
    def templates_samples() -> list[dict[str, Any]]:
        with store() as s:
            return templates.samples(s, ctx.settings())

    @app.post("/api/templates/preview")
    @api
    def templates_preview() -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            out = templates.preview(s, settings, ctx.ffmpeg(), body())
        if out["cover"]:
            out["cover"] = f"/preview/{out['cover']}?t={ctx.token}"
        return out

    @app.get("/preview/<name>")
    def preview_file(name: str) -> Any:
        if not hmac.compare_digest(request.query.get("t") or "", ctx.token):
            return _error(403, "Нет доступа")
        if not re.fullmatch(r"cover_[0-9a-f]{32}\.jpg", name):
            return _error(404, "Нет такого файла")
        root = ctx.settings().data_dir / "preview"
        if not (root / name).exists():
            return _error(404, "Нет такого файла")
        resp = static_file(name, root=str(root), mimetype="image/jpeg")
        resp.set_header("Cache-Control", "no-store")
        return resp

    @app.get("/api/templates/<tid:int>")
    @api
    def templates_one(tid: int) -> dict[str, Any]:
        with store() as s:
            return templates.view(templates.get(s, tid), s.template_job_counts().get(tid, 0))

    @app.post("/api/templates")
    @api
    def templates_create() -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            templates.ensure_templates(s, settings)
            tpl, _ = templates.save(s, settings, body())
            response.status = 201
            return templates.view(tpl)

    @app.put("/api/templates/<tid:int>")
    @api
    def templates_update(tid: int) -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            tpl, _ = templates.save(s, settings, body(), tid)
            return templates.view(tpl, s.template_job_counts().get(tid, 0))

    @app.post("/api/templates/<tid:int>/copy")
    @api
    def templates_copy(tid: int) -> dict[str, Any]:
        settings = ctx.settings()
        name = str(body().get("name") or "").strip()
        with store() as s:
            if not name:
                name = f"{templates.get(s, tid).name} (копия)"
            tpl = templates.copy(s, settings, tid, name)
            response.status = 201
            return templates.view(tpl)

    @app.post("/api/templates/<tid:int>/default")
    @api
    def templates_set_default(tid: int) -> dict[str, Any]:
        with store() as s:
            tpl = templates.set_default(s, tid)
            return templates.view(tpl, s.template_job_counts().get(tid, 0))

    @app.delete("/api/templates/<tid:int>")
    @api
    def templates_delete(tid: int) -> HTTPResponse:
        with store() as s:
            templates.delete(s, tid)
        return HTTPResponse(status=204)

    @app.post("/api/jobs/<job_id>/resume")
    @api
    def job_resume(job_id: str) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
            if effective_status(job) == "running" or busy_with(job.id):
                raise ApiError(409, "Задача уже идёт")
        response.status = 202
        return spawn("resume", {}, job_id)

    @app.post("/api/jobs/<job_id>/stages/<name>")
    @api
    def job_stage(job_id: str, name: str) -> dict[str, Any]:
        try:
            stage = Stage(name)
        except ValueError:
            raise ApiError(404, f"Нет такого этапа: {name}") from None
        with store() as s:
            job = get_job(s, job_id)
            if effective_status(job) == "running" or busy_with(job.id):
                raise ApiError(409, "Задача уже идёт")
        response.status = 202
        return spawn("stage", {"stage": stage.value, "force": bool(body().get("force"))}, job_id)

    @app.post("/api/jobs/<job_id>/reveal")
    @api
    def job_reveal(job_id: str) -> HTTPResponse:
        with store() as s:
            job = get_job(s, job_id)
        (ctx.opener or open_folder)(job.job_dir)
        return HTTPResponse(status=204)

    @app.get("/api/jobs/<job_id>/candidates")
    @api
    def job_candidates(job_id: str) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
        data = _read_json(job.job_dir / "candidates.json")
        if not isinstance(data, dict):
            raise ApiError(404, "Кандидатов ещё нет")
        items = sorted(
            (c for c in data.get("candidates", []) if isinstance(c, dict)),
            key=lambda c: int(c.get("rank", 0)),
        )
        return {
            "n_clips": data.get("n_clips"),
            "min": MIN_CLIPS,
            "max": MAX_CLIPS,
            "source": media_url(job, "source/video.mp4"),
            "candidates": [
                {
                    "rank": c.get("rank"),
                    "start_s": c.get("start_s"),
                    "end_s": c.get("end_s"),
                    "score": c.get("score"),
                    "reason": c.get("reason"),
                    "text": c.get("text", ""),
                    "confidence": c.get("confidence"),
                    "selected": bool(c.get("selected")),
                }
                for c in items
            ],
        }

    @app.post("/api/jobs/<job_id>/pick")
    @api
    def job_pick(job_id: str) -> dict[str, Any]:
        data = body()
        with store() as s:
            job = get_job(s, job_id)
            if busy_with(job.id):
                raise ApiError(409, "Задача уже идёт")
        cand = _read_json(job.job_dir / "candidates.json")
        if not isinstance(cand, dict):
            raise ApiError(409, "Кандидатов ещё нет: дождись этапа выбора моментов")
        if data.get("default"):
            response.status = 202
            return spawn("pick", {"default": True}, job_id)
        k = len(cand.get("candidates", []))
        try:
            ranks = sorted({int(x) for x in data.get("select") or []})
        except (TypeError, ValueError):
            raise ApiError(400, "Номера кандидатов должны быть числами", "select") from None
        if not MIN_CLIPS <= len(ranks) <= MAX_CLIPS:
            raise ApiError(
                422,
                f"Нужно выбрать от {MIN_CLIPS} до {MAX_CLIPS} клипов, выбрано: {len(ranks)}",
                "select",
            )
        if any(not 1 <= r <= k for r in ranks):
            raise ApiError(422, f"Номера кандидатов от 1 до {k}", "select")
        response.status = 202
        return spawn("pick", {"select": ranks}, job_id)

    @app.get("/api/workers/<worker_id>/log")
    @api
    def worker_log(worker_id: str) -> dict[str, Any]:
        settings = ctx.settings()
        if worker.read(settings.data_dir, worker_id) is None:
            raise ApiError(404, "Нет такой операции")
        path = worker.log_path(settings.data_dir, worker_id)
        lines = (
            path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
        )
        return {"lines": [mask(x) for x in lines[-200:]]}

    @app.get("/api/jobs/<job_id>/clips/<n:int>/metadata")
    @api
    def clip_metadata(job_id: str, n: int) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
        try:
            return metadata_view.changes(job, n, ctx.ffmpeg().probe)
        except metadata_view.MetadataViewError as exc:
            raise ApiError(exc.status, exc.message) from None

    @app.post("/api/jobs/<job_id>/clips/<n:int>/export")
    @api
    def clip_export(job_id: str, n: int) -> dict[str, Any]:
        from reelsclipper import exports

        variant = str(body().get("variant") or "reel")
        with store() as s:
            job = get_job(s, job_id)
        dest = ctx.downloads() if ctx.downloads else None
        try:
            done = exports.export(job, n, variant, dest)  # type: ignore[arg-type]
        except exports.ExportError as exc:
            raise ApiError(exc.status, exc.message) from None
        return {"path": str(done.path), "name": done.name, "size_bytes": done.size_bytes}

    @app.post("/api/reveal")
    @api
    def reveal(  # «Показать в Finder» для скачанного файла (фича 005)
    ) -> HTTPResponse:
        from reelsclipper import exports

        raw = str(body().get("path") or "")
        path = Path(raw).expanduser().resolve() if raw else None
        roots = [
            (ctx.downloads() if ctx.downloads else exports.downloads_dir()).resolve(),
            ctx.settings().jobs_dir.resolve(),
        ]
        if path is None or not path.exists() or not any(path.is_relative_to(r) for r in roots):
            raise ApiError(422, "Показать можно только файл из «Загрузок» или папки задач", "path")
        (ctx.revealer or reveal_file)(path)
        return HTTPResponse(status=204)

    @app.delete("/api/workers/<worker_id>")
    @api
    def worker_forget(worker_id: str) -> HTTPResponse:
        settings = ctx.settings()
        run = worker.read(settings.data_dir, worker_id)
        if run is None:
            raise ApiError(404, "Нет такой операции")
        if run.status in worker.ACTIVE and worker.pid_alive(run.pid):
            raise ApiError(409, "Операция ещё идёт")
        worker.forget(settings.data_dir, worker_id)
        return HTTPResponse(status=204)

    @app.delete("/api/jobs/<job_id>")
    @api
    def job_delete(job_id: str) -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            return services.delete_job(s, settings, job, ctx.stop_worker)

    # --- публикации (US2) -----------------------------------------------------------

    @app.post("/api/jobs/<job_id>/prepare")
    @api
    def job_prepare(job_id: str) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
            if busy_with(job.id) or effective_status(job) == "running":
                raise ApiError(409, "Задача уже идёт")
            if not s.stage_is_done(job, Stage.METADATA):
                raise ApiError(409, "Сначала дождись готовых клипов")
        response.status = 202
        return spawn("prepare", {"force": bool(body().get("force"))}, job_id)

    @app.put("/api/jobs/<job_id>/clips/<n:int>/caption")
    @api
    def clip_caption(job_id: str, n: int) -> dict[str, Any]:
        data = body()
        tags = data.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise ApiError(400, "Хэштеги списком", "tags")
        with store() as s:
            job = get_job(s, job_id)
            if busy_with(job.id):
                raise ApiError(409, "Задача сейчас занята, подожди")
            try:
                entry = services.update_caption(
                    s,
                    job,
                    n,
                    hook=data.get("hook"),
                    text=data.get("text"),
                    tags=[str(t) for t in tags] if tags is not None else None,
                    publish=bool(data["publish"]) if "publish" in data else None,
                )
                option, at_s = data.get("cover_option"), data.get("cover_at_s")
                if option is not None or at_s is not None:
                    # Обложка в той же правке (редактор Reel в карточке задачи).
                    if option is not None and not isinstance(option, int):
                        raise ApiError(400, "Номер варианта числом", "cover_option")
                    if at_s is not None and not isinstance(at_s, int | float):
                        raise ApiError(400, "Момент числом секунд", "cover_at_s")
                    entry = services.set_cover(
                        s,
                        job,
                        n,
                        option=option,
                        at_s=float(at_s) if at_s is not None else None,
                    )
            except ServiceError as exc:
                status = 409 if "опубликован" in exc.message else 422
                raise ApiError(status, exc.message, exc.field) from None
        if not ({"hook", "text", "tags", "cover_option", "cover_at_s"} & data.keys()):
            return {"caption": entry.model_dump(mode="json")}  # только отметка, без пересборки
        response.status = 202
        out = spawn("caption", {"clip": n}, job_id)
        out["caption"] = entry.model_dump(mode="json")
        return out

    @app.post("/api/jobs/<job_id>/clips/<n:int>/caption/preview")
    @api
    def clip_caption_preview(job_id: str, n: int) -> dict[str, Any]:
        """Итоговое описание Reel по шаблону задачи для черновика правки (без сохранения)."""
        data = body()
        tags = data.get("tags") or []
        if not isinstance(tags, list):
            raise ApiError(400, "Хэштеги списком", "tags")
        with store() as s:
            job = get_job(s, job_id)
            return templates.job_caption_preview(
                s,
                ctx.settings(),
                job,
                n,
                hook=str(data.get("hook") or ""),
                text=str(data.get("text") or ""),
                tags=[str(t) for t in tags],
            )

    @app.get("/api/jobs/<job_id>/clips/<n:int>/covers")
    @api
    def clip_covers(job_id: str, n: int) -> dict[str, Any]:
        """Варианты обложки Reel (фича 004, US7)."""
        with store() as s:
            job = get_job(s, job_id)
        try:
            out = services.cover_options(job, n)
        except ServiceError as exc:
            raise ApiError(404, exc.message) from None
        for o in out["options"]:
            o["preview"] = media_url(job, o.get("preview"))
        return out

    @app.post("/api/jobs/<job_id>/clips/<n:int>/cover")
    @api
    def clip_cover(job_id: str, n: int) -> dict[str, Any]:
        data = body()
        option, at_s = data.get("option"), data.get("at_s")
        if option is not None and not isinstance(option, int):
            raise ApiError(400, "Номер варианта числом", "option")
        if at_s is not None and not isinstance(at_s, int | float):
            raise ApiError(400, "Момент числом секунд", "at_s")
        with store() as s:
            job = get_job(s, job_id)
            if busy_with(job.id):
                raise ApiError(409, "Задача сейчас занята, подожди")
            try:
                entry = services.set_cover(
                    s, job, n, option=option, at_s=float(at_s) if at_s is not None else None
                )
            except ServiceError as exc:
                status = 409 if "опубликован" in exc.message else 422
                raise ApiError(status, exc.message, exc.field) from None
        response.status = 202
        out = spawn("caption", {"clip": n}, job_id)
        out["caption"] = entry.model_dump(mode="json")
        return out

    @app.post("/api/jobs/<job_id>/clips/<n:int>/cover/preview")
    @api
    def clip_cover_preview(job_id: str, n: int) -> dict[str, Any]:
        at_s = body().get("at_s")
        if not isinstance(at_s, int | float) or at_s < 0:
            raise ApiError(400, "Момент числом секунд", "at_s")
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            path = templates.job_cover_preview(s, settings, ctx.ffmpeg(), job, n, float(at_s))
        return {"cover": f"/preview/{path.name}?t={ctx.token}"}

    # --- обрезка Reel (фича 005, US2) ------------------------------------------------

    def _num(data: dict[str, Any], key: str) -> float | None:
        value = data.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ApiError(400, "Время числом секунд", key)
        return float(value)

    def _edit_call(fn: Callable[[], Any]) -> Any:
        from reelsclipper import edits

        try:
            return fn()
        except edits.EditError as exc:
            raise ApiError(exc.status, exc.message) from None

    @app.get("/api/jobs/<job_id>/clips/<n:int>/edit")
    @api
    def clip_edit_get(job_id: str, n: int) -> dict[str, Any]:
        from reelsclipper import edits

        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            out: dict[str, Any] = _edit_call(lambda: edits.view(s, settings, job, n))
        prev = out["preview"]
        if prev is not None:
            prev["url"] = f"/media/{job.id}/{quote(prev.pop('video'))}?t={ctx.token}"
        return out

    @app.post("/api/jobs/<job_id>/clips/<n:int>/trim/preview")
    @api
    def clip_trim_preview(job_id: str, n: int) -> dict[str, Any]:
        from reelsclipper import edits

        data = body()
        start, end = _num(data, "start_s"), _num(data, "end_s")
        snap = data.get("snap", True) is not False
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
        bounds = _edit_call(lambda: edits.plan(job, settings, n, start, end, snap))
        frames = edits.boundary_frames(settings, ctx.ffmpeg(), job, bounds.start_s, bounds.end_s)
        return {
            "start_s": bounds.start_s,
            "end_s": bounds.end_s,
            "duration_s": round(bounds.duration_s, 3),
            "warnings": bounds.warnings,
            "frames": {k: f"/preview/{p.name}?t={ctx.token}" for k, p in frames.items()},
        }

    def _edit_guard(s: Store, job: Job, n: int) -> None:
        from reelsclipper import edits

        if busy_with(job.id) or effective_status(job) == "running":
            raise ApiError(409, "Задача сейчас занята, подожди")
        _edit_call(lambda: edits.ensure_ready(s, job))
        _edit_call(lambda: edits.auto_segment(job, ctx.settings(), n))
        _edit_call(lambda: edits.ensure_unlocked(s, job, n))

    @app.put("/api/jobs/<job_id>/clips/<n:int>/edit")
    @api
    def clip_edit_put(job_id: str, n: int) -> dict[str, Any]:
        from reelsclipper import edits

        data = body()
        if "banners" in data:
            if any(data.get(k) is not None for k in ("start_s", "end_s")):
                raise ApiError(422, "Длину и баннеры сохраняй по отдельности", "banners")
            return _put_banners(job_id, n, data.get("banners"))
        start, end = _num(data, "start_s"), _num(data, "end_s")
        snap = data.get("snap", True) is not False
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            _edit_guard(s, job, n)
        bounds = _edit_call(lambda: edits.plan(job, settings, n, start, end, snap))
        response.status = 202
        args = {"clip": n, "start_s": bounds.start_s, "end_s": bounds.end_s, "snap": snap}
        out = spawn("trim", args, job_id)
        out["warnings"] = bounds.warnings
        return out

    def _placements(raw: Any) -> list[Any]:
        from pydantic import TypeAdapter, ValidationError

        from reelsclipper.models import BannerPlacement

        if not isinstance(raw, list):
            raise ApiError(400, "banners: нужен список", "banners")
        try:
            return TypeAdapter(list[BannerPlacement]).validate_python(raw)
        except ValidationError as exc:
            err = exc.errors()[0]
            msg = str(err.get("msg", "неверное значение")).removeprefix("Value error, ")
            raise ApiError(422, f"Баннер: {msg}", "banners") from None

    def _put_banners(job_id: str, n: int, raw: Any) -> dict[str, Any]:
        from reelsclipper import edits

        items = _placements(raw)
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
            _edit_guard(s, job, n)
        warnings = _edit_call(lambda: edits.check_banners(job, settings, n, items))
        response.status = 202
        args = {"clip": n, "banners": [p.model_dump(mode="json") for p in items]}
        out = spawn("banners", args, job_id)
        out["warnings"] = warnings
        return out

    @app.post("/api/jobs/<job_id>/clips/<n:int>/banners/preview")
    @api
    def clip_banners_preview(job_id: str, n: int) -> dict[str, Any]:
        from reelsclipper import edits

        data = body()
        items = _placements(data.get("banners") or [])
        at = _num(data, "at_s") or 0.0
        settings = ctx.settings()
        with store() as s:
            job = get_job(s, job_id)
        frame = _edit_call(lambda: edits.banner_frame(settings, ctx.ffmpeg(), job, n, at, items))
        warnings = edits.banner_warnings(job, settings, n, items)
        return {"frame": f"/preview/{frame.name}?t={ctx.token}", "warnings": warnings}

    # --- библиотека баннеров (фича 005, US6) -------------------------------------------

    def _lib_call(fn: Callable[[], Any]) -> Any:
        from reelsclipper import banners as lib

        try:
            return fn()
        except lib.LibraryError as exc:
            raise ApiError(exc.status, exc.message) from None

    @app.get("/api/banners")
    @api
    def banners_list() -> list[dict[str, Any]]:
        from reelsclipper import banners as lib

        with store() as s:
            items = s.list_banners()
        out = []
        for b in items:
            v = lib.view(b)
            if v["image_url"]:
                v["image_url"] += f"?t={ctx.token}"
            out.append(v)
        return out

    @app.post("/api/banners")
    @api
    def banners_add() -> dict[str, Any]:
        import base64
        import binascii

        from reelsclipper import banners as lib

        data = body()
        name = str(data.get("name") or "")
        settings = ctx.settings()
        with store() as s:
            if data.get("kind") == "image":
                file = data.get("file") or {}
                try:
                    raw = base64.b64decode(str(file.get("data") or ""), validate=True)
                except (binascii.Error, ValueError):
                    raise ApiError(422, "Файл картинки не прочитан", "file") from None
                b = _lib_call(lambda: lib.add_image(s, settings, name, raw))
            elif data.get("kind") == "text":
                style = data.get("style") if isinstance(data.get("style"), dict) else {}
                b = _lib_call(lambda: lib.add_text(s, name, str(data.get("text") or ""), style))
            else:
                raise ApiError(400, "kind: image или text", "kind")
        response.status = 201
        v: dict[str, Any] = lib.view(b)
        if v["image_url"]:
            v["image_url"] += f"?t={ctx.token}"
        return v

    @app.delete("/api/banners/<bid:int>")
    @api
    def banners_delete(bid: int) -> Any:
        from reelsclipper import banners as lib

        settings = ctx.settings()
        with store() as s:
            _lib_call(lambda: lib.delete(s, settings, bid))
        response.status = 204
        return None

    @app.get("/banner-image/<bid:int>")
    def banner_image(bid: int) -> Any:
        if not hmac.compare_digest(request.query.get("t") or "", ctx.token):
            return _error(403, "Нет доступа")
        from reelsclipper.store import BannerNotFound

        with store() as s:
            try:
                b = s.get_banner(bid)
            except BannerNotFound:
                return _error(404, "Нет такого баннера")
        if not b.image:
            return _error(404, "Нет такого файла")
        root = ctx.settings().data_dir
        if not (root / b.image).is_file():
            return _error(404, "Нет такого файла")
        return static_file(b.image, root=str(root), mimetype="image/png")

    @app.get("/banner-placed/<job_id>/<n:int>/<k:int>")
    def banner_placed_image(job_id: str, n: int, k: int) -> Any:
        """Картинка баннера, уже стоящего на Reel (даже если из библиотеки он удалён)."""
        if not hmac.compare_digest(request.query.get("t") or "", ctx.token):
            return _error(403, "Нет доступа")
        from reelsclipper.stages.render import load_edit

        with store() as s:
            job = get_job(s, job_id)
        edit = load_edit(job, n)
        if edit is None or not 1 <= k <= len(edit.banners) or not edit.banners[k - 1].image:
            return _error(404, "Нет такого файла")
        rel = edit.banners[k - 1].image or ""
        root = ctx.settings().data_dir
        if not re.fullmatch(r"banners/[0-9a-f]{64}\.png", rel) or not (root / rel).is_file():
            return _error(404, "Нет такого файла")
        return static_file(rel, root=str(root), mimetype="image/png")

    @app.delete("/api/jobs/<job_id>/clips/<n:int>/edit")
    @api
    def clip_edit_delete(job_id: str, n: int) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
            _edit_guard(s, job, n)
        response.status = 202
        return spawn("trim", {"clip": n, "reset": True}, job_id)

    # --- фильм задачи (фича 004, US8) ------------------------------------------------

    def poster_view(job: Job, p: PosterOption, cover: Path | None) -> dict[str, Any]:
        out = p.model_dump(mode="json")
        out["url"] = media_url(job, p.file)
        out["cover"] = media_url(job, cover.relative_to(job.job_dir).as_posix()) if cover else None
        return out

    @app.put("/api/jobs/<job_id>/content")
    @api
    def job_content(job_id: str) -> dict[str, Any]:
        value = body().get("content_type")
        if value not in ("film", "other"):
            raise ApiError(400, "Тип контента: film или other", "content_type")
        with store() as s:
            job = get_job(s, job_id)
            if busy_with(job.id):
                raise ApiError(409, "Задача сейчас занята, подожди")
            job = s.update_job(job.id, content_type=ContentType(value))
        return {"content_type": job.content_type.value}

    @app.get("/api/jobs/<job_id>/film/search")
    @api
    def film_search(job_id: str) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
        return films.search(ctx.settings(), job, str(request.query.get("q") or "") or None)

    @app.put("/api/jobs/<job_id>/film")
    @api
    def film_set(job_id: str) -> dict[str, Any]:
        data = body()
        with store() as s:
            job = get_job(s, job_id)
        if data.get("tmdb_id") is not None:
            film = films.confirm_tmdb(ctx.settings(), job, int(data["tmdb_id"]))
        else:
            year = data.get("year")
            genres = data.get("genres") or []
            if not isinstance(genres, list):
                raise ApiError(400, "Жанры списком", "genres")
            film = films.confirm_manual(
                job,
                str(data.get("title") or ""),
                int(year) if year not in (None, "") else None,
                [str(g) for g in genres],
                str(data.get("overview") or ""),
            )
        out: dict[str, Any] = film.model_dump(mode="json")
        with store() as s:
            prepared = s.stage_is_done(job, Stage.PREPARE)
        out["worker"] = None
        if prepared and not busy_with(job.id):
            # Описания с {film}, {year}, {genre}, {plot} обновятся без перекодирования.
            out["worker"] = spawn("prepare", {"force": True}, job_id)
        return out

    @app.get("/api/jobs/<job_id>/posters")
    @api
    def posters(job_id: str) -> dict[str, Any]:
        with store() as s:
            job = get_job(s, job_id)
        listed = films.fetch_posters(ctx.settings(), job)
        ff = ctx.ffmpeg()
        film = films.load_film(job)
        return {
            "selected": film.poster if film else None,
            "posters": [poster_view(job, p, films.poster_cover(job, ff, p)) for p in listed],
        }

    @app.post("/api/jobs/<job_id>/posters/file")
    @api
    def poster_file(job_id: str) -> dict[str, Any]:
        import base64
        import binascii
        import tempfile

        data = body()
        name = str(data.get("name") or "poster.jpg")
        suffix = Path(name).suffix.lower()
        try:
            raw = base64.b64decode(str(data.get("data") or ""), validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "Файл не прочитался", "file") from None
        if not raw or len(raw) > 15_000_000:
            raise ApiError(422, "Нужна картинка до 15 МБ", "file")
        with store() as s:
            job = get_job(s, job_id)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / f"upload{suffix}"
            src.write_bytes(raw)
            option = films.add_own(job, src)
        response.status = 201
        return poster_view(job, option, films.poster_cover(job, ctx.ffmpeg(), option))

    @app.post("/api/jobs/<job_id>/poster")
    @api
    def poster_choose(job_id: str) -> dict[str, Any]:
        k = body().get("k")
        if k is not None and not isinstance(k, int):
            raise ApiError(400, "Номер постера числом", "k")
        with store() as s:
            job = get_job(s, job_id)
            if busy_with(job.id):
                raise ApiError(409, "Задача сейчас занята, подожди")
            films.choose(job, k)
            prepared = s.stage_is_done(job, Stage.PREPARE)
        if not prepared:
            return {"worker": None}
        response.status = 202
        return spawn("prepare", {"force": True}, job_id)

    @app.get("/api/tmdb")
    @api
    def tmdb_status() -> dict[str, Any]:
        from reelsclipper.secrets import get_tmdb_key

        return {"configured": bool(get_tmdb_key(ctx.settings()))}

    @app.put("/api/tmdb")
    @api
    def tmdb_save() -> dict[str, Any]:
        from reelsclipper.secrets import set_tmdb_key

        key = str(body().get("key") or "").strip()
        if len(key) < 16:
            raise ApiError(422, "Это не похоже на ключ TMDB", "key")
        client = ctx.tmdb_factory(key)
        try:
            client.check()
        except Exception as exc:
            raise ApiError(422, str(exc), "key") from None
        finally:
            client.close()
        if not set_tmdb_key(key):
            raise ApiError(
                422, "Системного хранилища нет: добавь ключ в .env как REELSCLIPPER_TMDB_TOKEN"
            )
        return {"configured": True}

    @app.delete("/api/tmdb")
    @api
    def tmdb_delete() -> dict[str, Any]:
        from reelsclipper.secrets import delete_tmdb_key

        delete_tmdb_key()
        return {"configured": False}

    # --- Telegram (#109) ---------------------------------------------------------------

    def tg_fail(exc: TelegramError) -> NoReturn:
        raise ApiError(502 if exc.kind == "net" else 422, str(exc)) from None

    def tg_client() -> Any:
        from reelsclipper.secrets import get_tg_token

        token = get_tg_token(ctx.settings())
        if not token:
            raise ApiError(409, "Токен бота не задан: вкладка Telegram")
        try:
            return ctx.tg_factory(token)
        except TelegramError as exc:
            tg_fail(exc)

    def tg_state() -> dict[str, Any]:
        from reelsclipper.secrets import get_tg_token

        settings = ctx.settings()
        accounts_: list[dict[str, Any]] = []
        if settings.db_path.exists():
            with store() as s:
                accounts_ = [
                    {
                        "id": a.id,
                        "username": a.username,
                        "chat_id": a.tg_chat_id,
                        "title": a.tg_chat_title,
                    }
                    for a in s.list_accounts()
                ]
        return {"configured": bool(get_tg_token(settings)), "accounts": accounts_}

    @app.get("/api/tg")
    @api
    def tg_status() -> dict[str, Any]:
        return tg_state()

    @app.put("/api/tg")
    @api
    def tg_save() -> dict[str, Any]:
        from reelsclipper.secrets import set_tg_token

        token = str(body().get("token") or "").strip()
        try:
            client = ctx.tg_factory(token)
            try:
                bot = client.me()
            finally:
                client.close()
        except TelegramError as exc:
            raise ApiError(422, str(exc), "token") from None
        if not set_tg_token(token):
            raise ApiError(
                422, "Системного хранилища нет: добавь токен в .env как REELSCLIPPER_TG_BOT_TOKEN"
            )
        return {**tg_state(), "bot": bot.username}

    @app.delete("/api/tg")
    @api
    def tg_delete() -> dict[str, Any]:
        from reelsclipper.secrets import delete_tg_token

        delete_tg_token()
        return tg_state()

    @app.get("/api/tg/channels")
    @api
    def tg_channels() -> dict[str, Any]:
        client = tg_client()
        try:
            bot = client.me()
            found = client.channels()
        except TelegramError as exc:
            tg_fail(exc)
        finally:
            client.close()
        return {
            "bot": bot.username,
            "channels": [{"chat_id": c.chat_id, "title": c.label} for c in found],
        }

    @app.post("/api/ig/<aid:int>/telegram")
    @api
    def tg_link(aid: int) -> dict[str, Any]:
        channel = str(body().get("channel") or "").strip()
        if not channel:
            raise ApiError(422, "Укажи канал: @имя или id", "channel")
        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            client = tg_client()
            try:
                telegram.link(s, client, account, channel)
            except TelegramError as exc:
                tg_fail(exc)
            finally:
                client.close()
        return tg_state()

    @app.delete("/api/ig/<aid:int>/telegram")
    @api
    def tg_unlink(aid: int) -> dict[str, Any]:
        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            telegram.unlink(s, account)
        return tg_state()

    @app.post("/api/ig/<aid:int>/telegram/test")
    @api
    def tg_test(aid: int) -> dict[str, Any]:
        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            client = tg_client()
            try:
                telegram.send_test(client, account)
            except TelegramError as exc:
                tg_fail(exc)
            finally:
                client.close()
        return {"sent": True}

    # --- YouTube Shorts (#143) -----------------------------------------------------------

    def yt_state() -> dict[str, Any]:
        from reelsclipper.adapters.youtube import DAILY_UPLOADS
        from reelsclipper.secrets import get_yt_credentials

        settings = ctx.settings()
        found = get_yt_credentials(settings)
        accounts_: list[dict[str, Any]] = []
        used = 0
        if settings.db_path.exists():
            with store() as s:
                used = s.count_yt_sent_since(ctx.now() - timedelta(hours=24))
                accounts_ = [
                    {
                        "id": a.id,
                        "username": a.username,
                        "channel_id": a.yt_channel_id,
                        "title": a.yt_channel_title,
                        "privacy": a.yt_privacy,
                        "problem": a.yt_problem,
                        "login": ctx._yt_logins.get(a.id or 0),
                    }
                    for a in s.list_accounts()
                ]
        return {
            "keys": bool(found),
            "accounts": accounts_,
            "quota": {"used": used, "total": DAILY_UPLOADS},
        }

    @app.get("/api/yt")
    @api
    def yt_status() -> dict[str, Any]:
        return yt_state()

    @app.put("/api/yt/keys")
    @api
    def yt_keys_save() -> dict[str, Any]:
        from reelsclipper.secrets import get_yt_credentials, set_yt_credentials

        data = body()
        client_id = str(data.get("client_id") or "").strip()
        client_secret = str(data.get("client_secret") or "").strip()
        if not client_id:
            raise ApiError(422, "Укажи client_id", "client_id")
        if not client_secret:
            raise ApiError(422, "Укажи client_secret", "client_secret")
        saved = get_yt_credentials(ctx.settings())
        if not set_yt_credentials(client_id, client_secret, saved[2] if saved else None):
            raise ApiError(
                422,
                "Системного хранилища нет: добавь ключи в .env как REELSCLIPPER_YT_CLIENT_ID "
                "и REELSCLIPPER_YT_CLIENT_SECRET",
            )
        return yt_state()

    @app.delete("/api/yt/keys")
    @api
    def yt_keys_delete() -> dict[str, Any]:
        from reelsclipper.secrets import delete_yt_credentials

        delete_yt_credentials()
        return yt_state()

    @app.post("/api/ig/<aid:int>/youtube")
    @api
    def yt_login_start(aid: int) -> dict[str, Any]:
        """Вход в YouTube для аккаунта: браузер открывается на этом ПК, окно опрашивает итог."""
        import threading

        from reelsclipper.adapters.youtube import PRIVACIES, Credentials
        from reelsclipper.secrets import (
            delete_yt_account_token,
            get_yt_credentials,
            set_yt_account_token,
            set_yt_credentials,
        )

        privacy = str(body().get("privacy") or "public")
        if privacy not in PRIVACIES:
            raise ApiError(422, f"Приватность: {', '.join(PRIVACIES)}", "privacy")
        settings = ctx.settings()
        with store() as s:
            account = s.get_account(aid)
        if account is None:
            raise ApiError(404, f"Нет аккаунта {aid}")
        found = get_yt_credentials(settings)
        if found is None:
            raise ApiError(409, "Сначала сохрани ключи приложения Google (шаг 2)")
        client_id, client_secret, old_token = found
        with ctx._yt_lock:
            if (ctx._yt_logins.get(aid) or {}).get("status") == "waiting":
                return yt_state()
            mine = {"status": "waiting", "message": "Жду вход в браузере…"}
            ctx._yt_logins[aid] = mine

        def still_mine() -> bool:
            return ctx._yt_logins.get(aid) is mine  # отвязка во время входа его отменяет

        def run() -> None:
            try:
                token = ctx.yt_login(Credentials(client_id, client_secret))
                client = ctx.yt_client(Credentials(client_id, client_secret, token))
                try:
                    channel = client.channel()
                finally:
                    client.close()
                if not still_mine():
                    return
                stored = set_yt_account_token(account.ig_user_id, token)
                stored = set_yt_credentials(client_id, client_secret, old_token) and stored
                if not stored:
                    raise YouTubeError(
                        "Системного хранилища нет: используй reelsclipper yt login "
                        "(запишет ключи в .env)",
                        "auth",
                    )
                with ctx._yt_lock:
                    if not still_mine():
                        delete_yt_account_token(account.ig_user_id)
                        return
                    with store() as s:
                        s.set_account_youtube(aid, channel.channel_id, channel.title, None, privacy)
                    ctx._yt_logins[aid] = {
                        "status": "done",
                        "message": f"Канал «{channel.title}»",
                    }
            except YouTubeError as exc:
                if still_mine():
                    ctx._yt_logins[aid] = {"status": "error", "message": str(exc)}
            except Exception as exc:
                if still_mine():
                    ctx._yt_logins[aid] = {
                        "status": "error",
                        "message": f"Вход не удался: {mask(str(exc))}",
                    }

        threading.Thread(target=run, daemon=True).start()
        response.status = 202
        return yt_state()

    @app.delete("/api/ig/<aid:int>/youtube")
    @api
    def yt_unlink(aid: int) -> dict[str, Any]:
        from reelsclipper import youtube

        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            with ctx._yt_lock:
                ctx._yt_logins.pop(aid, None)
                youtube.unlink(s, account)
        return yt_state()

    @app.put("/api/ig/<aid:int>/youtube/privacy")
    @api
    def yt_privacy(aid: int) -> dict[str, Any]:
        from reelsclipper import youtube

        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            try:
                youtube.set_privacy(s, account, str(body().get("privacy") or ""))
            except YouTubeError as exc:
                raise ApiError(422, str(exc), "privacy") from None
        return yt_state()

    @app.post("/api/queue/<pub_id:int>/youtube")
    @api
    def queue_youtube(pub_id: int) -> dict[str, Any]:
        """«Отправить на YouTube ещё раз»: отправка идёт в фоне, как «Опубликовать сейчас»."""
        settings = ctx.settings()
        again = bool(body().get("again"))
        existing = worker.find_active(settings.data_dir, "yt_send", pub=pub_id)
        if existing is not None:
            response.status = 202
            return {"worker": worker_view(existing)}
        with store() as s:
            pub = services.get_pub(s, pub_id)
            post = s.get_yt_post(pub_id)
            if pub.status != PublicationStatus.PUBLISHED:
                raise ApiError(409, "Reel ещё не опубликован в Instagram")
            if post is None:
                acc = acc_of(s, pub)
                if acc is None or not acc.yt_channel_id:
                    raise ApiError(409, "У аккаунта нет канала YouTube: вкладка YouTube")
            if post is not None and post.status.value == "sent" and not again:
                raise ApiError(409, "Уже отправлен на канал")
            if post is not None and post.status.value in ("pending", "sending"):
                raise ApiError(409, "Отправка уже в очереди или идёт")
        response.status = 202
        return spawn("yt_send", {"pub": pub_id, "again": again}, pub.job_id)

    # --- TikTok (#165) -------------------------------------------------------------------

    def tt_state() -> dict[str, Any]:
        from reelsclipper.adapters.tiktok import DAILY, redirect_uri
        from reelsclipper.secrets import get_tt_credentials

        settings = ctx.settings()
        found = get_tt_credentials(settings)
        accounts_: list[dict[str, Any]] = []
        if settings.db_path.exists():
            with store() as s:
                now = ctx.now() - timedelta(hours=24)
                accounts_ = [
                    {
                        "id": a.id,
                        "username": a.username,
                        "open_id": a.tt_open_id,
                        "name": a.tt_display_name,
                        "mode": a.tt_mode,
                        "privacy": a.tt_privacy,
                        "problem": a.tt_problem,
                        "used": s.count_tt_sent_since(a.tt_open_id, a.tt_mode, now)
                        if a.tt_open_id
                        else 0,
                        "total": DAILY[a.tt_mode],
                        "login": ctx._tt_logins.get(a.id or 0),
                    }
                    for a in s.list_accounts()
                ]
        return {
            "keys": bool(found),
            "redirect_uri": redirect_uri(settings.tt_port),
            "accounts": accounts_,
        }

    @app.get("/api/tt")
    @api
    def tt_status() -> dict[str, Any]:
        return tt_state()

    @app.put("/api/tt/keys")
    @api
    def tt_keys_save() -> dict[str, Any]:
        from reelsclipper.secrets import set_tt_credentials

        data = body()
        client_key = str(data.get("client_key") or "").strip()
        client_secret = str(data.get("client_secret") or "").strip()
        if not client_key:
            raise ApiError(422, "Укажи client_key", "client_key")
        if not client_secret:
            raise ApiError(422, "Укажи client_secret", "client_secret")
        if not set_tt_credentials(client_key, client_secret):
            raise ApiError(
                422,
                "Нужна Связка ключей (Keychain): TikTok меняет токен при каждом обновлении, "
                "без хранилища вход потеряется",
            )
        return tt_state()

    @app.delete("/api/tt/keys")
    @api
    def tt_keys_delete() -> dict[str, Any]:
        from reelsclipper.secrets import delete_tt_credentials

        delete_tt_credentials()
        return tt_state()

    @app.post("/api/ig/<aid:int>/tiktok")
    @api
    def tt_login_start(aid: int) -> dict[str, Any]:
        """Вход в TikTok для аккаунта: браузер открывается на этом ПК, окно опрашивает итог."""
        import threading

        from reelsclipper.adapters.tiktok import MODES, PRIVACIES, Credentials
        from reelsclipper.secrets import (
            can_store,
            delete_tt_account_token,
            get_tt_credentials,
            set_tt_account_token,
        )

        data = body()
        mode = str(data.get("mode") or "draft")
        privacy = str(data.get("privacy") or "SELF_ONLY")
        if mode not in MODES:
            raise ApiError(422, f"Режим: {', '.join(MODES)}", "mode")
        if privacy not in PRIVACIES:
            raise ApiError(422, f"Приватность: {', '.join(PRIVACIES)}", "privacy")
        settings = ctx.settings()
        with store() as s:
            account = s.get_account(aid)
        if account is None:
            raise ApiError(404, f"Нет аккаунта {aid}")
        found = get_tt_credentials(settings)
        if found is None:
            raise ApiError(409, "Сначала сохрани ключи приложения TikTok (шаг 2)")
        if not can_store():
            raise ApiError(409, "Нужна Связка ключей (Keychain): токен TikTok меняется при входе")
        key, secret = found[0], found[1]
        with ctx._yt_lock:
            if (ctx._tt_logins.get(aid) or {}).get("status") == "waiting":
                return tt_state()
            mine = {"status": "waiting", "message": "Жду вход в браузере…"}
            ctx._tt_logins[aid] = mine

        def still_mine() -> bool:
            return ctx._tt_logins.get(aid) is mine  # отвязка во время входа его отменяет

        def run() -> None:
            try:
                done = ctx.tt_login(Credentials(key, secret), mode, settings.tt_port)
                latest = [done.refresh_token]
                client = ctx.tt_client(
                    Credentials(key, secret, done.refresh_token), on_refresh=latest.append
                )
                try:
                    open_id, name = client.profile()
                finally:
                    client.close()
                if not still_mine():
                    return
                if not set_tt_account_token(account.ig_user_id, latest[-1]):
                    raise TikTokError("Не удалось записать токен в Связку ключей", "auth")
                with ctx._yt_lock:
                    if not still_mine():
                        delete_tt_account_token(account.ig_user_id)
                        return
                    with store() as s:
                        s.set_account_tiktok(aid, open_id, name, None, mode, privacy)
                    ctx._tt_logins[aid] = {"status": "done", "message": f"Аккаунт «{name}»"}
            except TikTokError as exc:
                if still_mine():
                    ctx._tt_logins[aid] = {"status": "error", "message": str(exc)}
            except Exception as exc:
                if still_mine():
                    ctx._tt_logins[aid] = {
                        "status": "error",
                        "message": f"Вход не удался: {mask(str(exc))}",
                    }

        threading.Thread(target=run, daemon=True).start()
        response.status = 202
        return tt_state()

    @app.delete("/api/ig/<aid:int>/tiktok")
    @api
    def tt_unlink(aid: int) -> dict[str, Any]:
        from reelsclipper import tiktok

        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            with ctx._yt_lock:
                ctx._tt_logins.pop(aid, None)
                tiktok.unlink(s, account)
        return tt_state()

    @app.put("/api/ig/<aid:int>/tiktok/mode")
    @api
    def tt_mode(aid: int) -> dict[str, Any]:
        from reelsclipper import tiktok

        data = body()
        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Нет аккаунта {aid}")
            try:
                tiktok.set_mode(
                    s,
                    account,
                    str(data.get("mode") or "") or None,
                    str(data.get("privacy") or "") or None,
                )
            except TikTokError as exc:
                raise ApiError(422, str(exc), "mode") from None
        return tt_state()

    @app.post("/api/queue/<pub_id:int>/tiktok")
    @api
    def queue_tiktok(pub_id: int) -> dict[str, Any]:
        """«Отправить в TikTok ещё раз»: отправка идёт в фоне, как «Опубликовать сейчас»."""
        settings = ctx.settings()
        again = bool(body().get("again"))
        existing = worker.find_active(settings.data_dir, "tt_send", pub=pub_id)
        if existing is not None:
            response.status = 202
            return {"worker": worker_view(existing)}
        with store() as s:
            pub = services.get_pub(s, pub_id)
            post = s.get_tt_post(pub_id)
            if pub.status != PublicationStatus.PUBLISHED:
                raise ApiError(409, "Reel ещё не опубликован в Instagram")
            if post is None:
                acc = acc_of(s, pub)
                if acc is None or not acc.tt_open_id:
                    raise ApiError(409, "У аккаунта нет TikTok: вкладка TikTok")
            if post is not None and post.status.value == "sent" and not again:
                raise ApiError(409, "Уже отправлен в TikTok")
            if post is not None and post.status.value in ("pending", "sending"):
                raise ApiError(409, "Отправка уже в очереди или идёт")
        response.status = 202
        return spawn("tt_send", {"pub": pub_id, "again": again}, pub.job_id)

    # --- уведомления владельцу в Telegram (#133) ----------------------------------------

    def owner_state() -> dict[str, Any]:
        from reelsclipper import owner_notify

        with store() as s:
            return owner_notify.state(s)

    @app.get("/api/tg/owner")
    @api
    def tg_owner() -> dict[str, Any]:
        return owner_state()

    @app.post("/api/tg/owner/chats")
    @api
    def tg_owner_chats() -> dict[str, Any]:
        client = tg_client()
        try:
            found = client.private_chats()
        except TelegramError as exc:
            tg_fail(exc)
        finally:
            client.close()
        return {"chats": [{"chat_id": c.chat_id, "title": c.label} for c in found]}

    @app.put("/api/tg/owner")
    @api
    def tg_owner_bind() -> dict[str, Any]:
        from reelsclipper import owner_notify

        chat_id = str(body().get("chat_id") or "").strip()
        client = tg_client()
        try:
            # Привязывается только чат из числа тех, что писали боту: id руками не берём.
            chat = next((c for c in client.private_chats() if c.chat_id == chat_id), None)
            if chat is None:
                raise ApiError(422, "Этот чат не писал боту: отправь боту /start и найди чат снова")
            with store() as s:
                owner_notify.bind(s, client, chat)
        except TelegramError as exc:
            tg_fail(exc)
        finally:
            client.close()
        return owner_state()

    @app.delete("/api/tg/owner")
    @api
    def tg_owner_unbind() -> dict[str, Any]:
        from reelsclipper import owner_notify

        with store() as s:
            owner_notify.unbind(s)
        return owner_state()

    @app.put("/api/tg/owner/events")
    @api
    def tg_owner_event() -> dict[str, Any]:
        from reelsclipper import owner_notify

        data = body()
        try:
            with store() as s:
                owner_notify.set_event(s, str(data.get("event") or ""), data.get("enabled") is True)
        except ValueError as exc:
            raise ApiError(422, str(exc)) from None
        return owner_state()

    @app.post("/api/tg/owner/test")
    @api
    def tg_owner_test() -> dict[str, Any]:
        from reelsclipper import owner_notify

        client = tg_client()
        try:
            with store() as s:
                owner_notify.send_test(s, client)
        except TelegramError as exc:
            tg_fail(exc)
        finally:
            client.close()
        return {"sent": True}

    @app.post("/api/queue/<pub_id:int>/telegram")
    @api
    def queue_telegram(pub_id: int) -> dict[str, Any]:
        """«Отправить в Telegram ещё раз»: отправка идёт в фоне, как «Опубликовать сейчас»."""
        settings = ctx.settings()
        again = bool(body().get("again"))
        existing = worker.find_active(settings.data_dir, "tg_send", pub=pub_id)
        if existing is not None:
            response.status = 202
            return {"worker": worker_view(existing)}
        with store() as s:
            pub = services.get_pub(s, pub_id)
            post = s.get_tg_post(pub_id)
            if pub.status != PublicationStatus.PUBLISHED:
                raise ApiError(409, "Reel ещё не опубликован в Instagram")
            if post is None:
                acc = acc_of(s, pub)
                if acc is None or not acc.tg_chat_id:
                    raise ApiError(409, "У аккаунта нет канала Telegram: вкладка Telegram")
            if post is not None and post.status.value == "sent" and not again:
                raise ApiError(409, "Уже отправлен в канал")
            if post is not None and post.status.value in ("pending", "sending"):
                raise ApiError(409, "Отправка уже в очереди или идёт")
        response.status = 202
        return spawn("tg_send", {"pub": pub_id, "again": again}, pub.job_id)

    @app.post("/api/jobs/<job_id>/queue")
    @api
    def job_queue(job_id: str) -> dict[str, Any]:
        settings = ctx.settings()
        data = body()
        raw = data.get("clips")
        if raw is not None and (
            not isinstance(raw, list) or not all(isinstance(i, int) for i in raw)
        ):
            raise ApiError(400, "Номера Reels списком", "clips")
        account_id = data.get("account_id")
        if account_id is not None and (
            not isinstance(account_id, int) or isinstance(account_id, bool)
        ):
            raise ApiError(400, "Номер аккаунта числом", "account_id")
        with store() as s:
            job = get_job(s, job_id)
            try:
                added = services.queue_add(s, settings, job, ctx.now(), raw, account_id)
            except ServiceError as exc:
                raise ApiError(409, exc.message) from None
            if not added:
                raise ApiError(409, "Задача уже в очереди")
            return {"added": [pub_view(settings, p, job, account=acc_of(s, p)) for p in added]}

    @app.get("/api/queue")
    @api
    def queue() -> list[dict[str, Any]]:
        settings = ctx.settings()
        if not settings.db_path.exists():
            return []
        with store() as s:
            pubs = services.list_plan(s, str(request.query.get("all") or "0") == "1")
            tgs = {t.publication_id: t for t in s.list_tg_posts()}
            yts = {t.publication_id: t for t in s.list_yt_posts()}
            tts = {t.publication_id: t for t in s.list_tt_posts()}
            return [
                pub_view(
                    settings,
                    r["pub"],
                    r["job"],
                    str(r["hook"] or ""),
                    str(r["caption"]),
                    account=r["account"],
                    tg=tgs.get(r["pub"].id),
                    yt=yts.get(r["pub"].id),
                    tt=tts.get(r["pub"].id),
                )
                for r in services.plan_rows(s, pubs)
            ]

    def _pub_action(fn: Callable[[Store, Settings], Publication]) -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            pub = fn(s, settings)
            job = None
            with contextlib.suppress(JobNotFound):
                job = s.get_job(pub.job_id)
            return pub_view(
                settings,
                pub,
                job,
                account=acc_of(s, pub),
                tg=s.get_tg_post(pub.id),
                yt=s.get_yt_post(pub.id),
                tt=s.get_tt_post(pub.id),
            )

    @app.post("/api/queue/<pub_id:int>/move")
    @api
    def queue_move(pub_id: int) -> dict[str, Any]:
        when = str(body().get("when") or "")
        return _pub_action(lambda s, st: services.queue_move(s, st, pub_id, when, ctx.now()))

    @app.post("/api/queue/<pub_id:int>/at")
    @api
    def queue_at(pub_id: int) -> dict[str, Any]:
        data = body()
        when = None if data.get("slot") else str(data.get("at") or "")
        if when == "":
            raise ApiError(400, "Нужно at или slot", "at")
        return _pub_action(lambda s, st: services.queue_at(s, st, pub_id, when, ctx.now()))

    @app.post("/api/queue/<pub_id:int>/account")
    @api
    def queue_account(pub_id: int) -> dict[str, Any]:
        """Сменить аккаунт строки плана (фича 005, US3); после начала публикации 409."""
        account_id = body().get("account_id")
        if not isinstance(account_id, int) or isinstance(account_id, bool):
            raise ApiError(400, "Номер аккаунта числом", "account_id")

        def change(s: Store, st: Settings) -> Publication:
            pub = services.get_pub(s, pub_id)
            try:
                services.ensure_editable(pub)
            except ServiceError as exc:
                raise ApiError(409, exc.message) from None
            return services.queue_account(s, st, pub_id, account_id, ctx.now())

        return _pub_action(change)

    @app.post("/api/queue/<pub_id:int>/also")
    @api
    def queue_also(pub_id: int) -> dict[str, Any]:
        """«Выложить клип ещё и в @аккаунт»: копия задачи, сборка и очередь идут в фоне (#144)."""
        account_id = body().get("account_id")
        if not isinstance(account_id, int) or isinstance(account_id, bool):
            raise ApiError(400, "Номер аккаунта числом", "account_id")
        settings = ctx.settings()
        existing = worker.find_active(settings.data_dir, "also", pub=pub_id, account=account_id)
        if existing is not None:
            response.status = 202
            return {"worker": worker_view(existing)}
        with store() as s:
            pub = services.get_pub(s, pub_id)
            target = s.get_account(account_id)
            if target is None:
                raise ApiError(404, f"Нет аккаунта {account_id}")
            owner = acc_of(s, pub)
            if owner is not None and owner.id == target.id:
                raise ApiError(409, f"Этот Reel уже идёт в @{target.username}")
        response.status = 202
        return spawn("also", {"pub": pub_id, "account": account_id}, pub.job_id)

    @app.post("/api/queue/<pub_id:int>/remove")
    @api
    def queue_remove(pub_id: int) -> dict[str, Any]:
        return _pub_action(lambda s, st: services.queue_remove(s, pub_id))

    @app.post("/api/queue/<pub_id:int>/restore")
    @api
    def queue_restore(pub_id: int) -> dict[str, Any]:
        return _pub_action(lambda s, st: services.queue_restore(s, st, pub_id, ctx.now()))

    @app.post("/api/queue/<pub_id:int>/retry")
    @api
    def queue_retry(pub_id: int) -> dict[str, Any]:
        return _pub_action(lambda s, st: services.queue_retry(s, pub_id, ctx.now()))

    @app.post("/api/queue/<pub_id:int>/now")
    @api
    def queue_now(pub_id: int) -> dict[str, Any]:
        settings = ctx.settings()
        existing = worker.find_active(settings.data_dir, "publish_now", pub=pub_id)
        if existing is not None:
            response.status = 202
            return {"worker": worker_view(existing)}
        with store() as s:
            pub = services.get_pub(s, pub_id)
            waiting_retry = (
                pub.status.value
                in (
                    "uploading",
                    "processing",
                    "publishing",
                )
                and pub.next_attempt_at is not None
            )
            if not waiting_retry:
                services.ensure_editable(pub)
            acc = acc_of(s, pub)
            if acc is None or acc.status.value != "active":
                name = f" @{acc.username}" if acc else ""
                raise ApiError(409, f"Instagram{name} не подключён: раздел Instagram", code=5)
        response.status = 202
        return spawn("publish_now", {"pub": pub_id}, pub.job_id)

    @app.post("/api/queue/<pub_id:int>/cancel")
    @api
    def queue_cancel(pub_id: int) -> dict[str, Any]:
        """Отмена загрузки: останавливает «опубликовать сейчас» и возвращает Reel в план."""
        settings = ctx.settings()
        with store() as s:
            pub = services.get_pub(s, pub_id)
            if pub.status == PublicationStatus.PUBLISHING:
                raise ApiError(409, "Reel уже публикуется, отменить нельзя: дождись результата.")
        run = worker.find_active(settings.data_dir, "publish_now", pub=pub_id)
        if run is not None:
            if not ctx.stop_worker(settings.data_dir, run):
                raise ApiError(409, "Загрузка не остановилась, попробуй ещё раз.")
        elif is_locked(settings.publish_lock):
            raise ApiError(409, "Идёт публикация по расписанию, дождись её окончания.")
        return _pub_action(lambda s, st: services.queue_cancel(s, st, pub_id, ctx.now()))

    # --- Instagram и планировщик (US2) ----------------------------------------------

    @app.get("/api/ig")
    @api
    def ig() -> dict[str, Any]:
        settings = ctx.settings()
        account = account_view(settings)
        quota = None
        problem = None
        if account is not None:
            try:
                _, used, total = services.ig_check(settings, ctx.client_factory, ctx.now())
                quota = {"used": used, "total": total}
            except ServiceError as exc:
                problem = exc.message.replace(
                    ": reelsclipper ig login", ". Подключи Instagram заново"
                )
        listing: dict[str, Any] = {"accounts": [], "default_id": None}
        if settings.db_path.exists():
            with store() as s:
                listing = accounts.list_view(s, settings, ctx.now())
        return {
            "account": account,
            "quota": quota,
            "problem": problem,
            "can_store_secret": can_store(),
            **listing,
        }

    @app.post("/api/ig/login")
    @api
    def ig_login() -> dict[str, Any]:
        data = body()
        token = str(data.get("token") or "")
        ig_user_id = str(data.get("ig_user_id") or "") or None
        settings = ctx.settings()
        try:
            account, resumed = services.ig_login(
                settings, token, ctx.client_factory, ctx.now(), ig_user_id
            )
        except ServiceError as exc:
            status = 422 if exc.code == 2 else 401 if exc.field == "token" else 502
            raise ApiError(status, exc.message, exc.field, exc.code) from None
        del token, data
        return {"account": account_view(settings), "resumed": resumed, "username": account.username}

    @app.post("/api/ig/<aid:int>/default")
    @api
    def ig_default(aid: int) -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            account = accounts.set_default(s, aid)
            return accounts.view(s, settings, account, ctx.now())

    @app.post("/api/ig/<aid:int>/stories")
    @api
    def ig_stories(aid: int) -> dict[str, Any]:
        """Включатель автосторис аккаунта (#116)."""
        settings = ctx.settings()
        enabled = bool(body().get("enabled"))
        with store() as s:
            try:
                account = accounts.set_stories(s, aid, enabled)
            except ServiceError as exc:
                raise ApiError(404, exc.message) from None
            return accounts.view(s, settings, account, ctx.now())

    @app.get("/api/dashboard")
    @api
    def dashboard_view() -> dict[str, Any]:
        """Единый дашборд аккаунтов (#185): всё из базы, без запросов к API."""
        with store() as s:
            return dashboard.build(s, ctx.settings(), ctx.now())

    @app.put("/api/ig/<aid:int>/warmup")
    @api
    def warmup_start(aid: int) -> dict[str, Any]:
        """Запуск плана прогрева (#184): ``start``, ``target`` (Reels в сутки) и ``days``."""
        settings = ctx.settings()
        data = body()
        try:
            start, target, days = (int(data[k]) for k in ("start", "target", "days"))
        except (KeyError, TypeError, ValueError):
            raise ApiError(400, "start, target и days: целые числа") from None
        with store() as s:
            if s.get_account(aid) is None:
                raise ApiError(404, f"Аккаунт не найден: {aid}")
            try:
                warmup.start_plan(
                    s,
                    aid,
                    start=start,
                    target=target,
                    days=days,
                    today=ctx.now().astimezone(settings.tz).date(),
                )
            except warmup.WarmupError as exc:
                raise ApiError(400, str(exc)) from None
            account = s.get_account(aid)
            assert account is not None
            return dashboard.build_one(s, settings, account, ctx.now())

    @app.delete("/api/ig/<aid:int>/warmup")
    @api
    def warmup_stop(aid: int) -> dict[str, Any]:
        """Остановка прогрева: ограничение нормы снимается."""
        settings = ctx.settings()
        with store() as s:
            account = s.get_account(aid)
            if account is None:
                raise ApiError(404, f"Аккаунт не найден: {aid}")
            warmup.stop_plan(s, aid)
            return dashboard.build_one(s, settings, account, ctx.now())

    @app.get("/api/ig/<aid:int>/status")
    @api
    def ig_account_status(aid: int) -> dict[str, Any]:
        """Квота и доступ одного аккаунта (кнопка «Проверить» в списке)."""
        settings = ctx.settings()
        try:
            _, used, total = services.ig_check(settings, ctx.client_factory, ctx.now(), aid)
        except ServiceError as exc:
            problem = mask(exc.message.replace(": reelsclipper ig login", ""))
            return {"quota": None, "problem": problem}
        return {"quota": {"used": used, "total": total}, "problem": None}

    @app.get("/api/analytics")
    @api
    def analytics_view() -> dict[str, Any]:
        """«Аналитика» (#115): каналы аккаунта и карусель залетевших роликов."""
        settings = ctx.settings()
        if not settings.db_path.exists():
            return {"accounts": [], "account_id": None}
        raw = request.query.get("account")
        if raw and not raw.isdigit():
            raise ApiError(400, "Номер аккаунта числом", "account")
        with store() as s:
            listing: list[dict[str, Any]] = [
                {"id": a.id, "username": a.username, "is_default": a.is_default}
                for a in s.list_accounts()
            ]
            if not listing:
                return {"accounts": [], "account_id": None}
            aid: int = (
                int(raw)
                if raw
                else int(next((a["id"] for a in listing if a["is_default"]), listing[0]["id"]))
            )
            try:
                data = analytics.view(
                    s,
                    settings,
                    ctx.client_factory,
                    aid,
                    ctx.now(),
                    refresh=request.query.get("refresh") == "1",
                )
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден") from None
        return {"accounts": listing, **data}

    @app.post("/api/analytics/channels")
    @api
    def analytics_add() -> dict[str, Any]:
        data = body()
        account_id = data.get("account_id")
        if not isinstance(account_id, int) or isinstance(account_id, bool):
            raise ApiError(400, "Номер аккаунта числом", "account_id")
        with store() as s:
            try:
                return analytics.add_channel(s, account_id, str(data.get("username") or ""))
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден", "account_id") from None
            except ChannelConflict as exc:
                raise ApiError(409, str(exc), "username") from None

    @app.delete("/api/analytics/channels/<cid:int>")
    @api
    def analytics_remove(cid: int) -> Any:
        with store() as s:
            try:
                analytics.remove_channel(s, cid)
            except ChannelNotFound:
                raise ApiError(404, "Канал не найден") from None
        response.status = 204
        return None

    @app.get("/api/analytics/hashtags")
    @api
    def analytics_hashtags() -> dict[str, Any]:
        """Хештеги (#171): рейтинг из каналов аккаунта и остаток лимита поиска."""
        raw = request.query.get("account")
        if not raw or not raw.isdigit():
            raise ApiError(400, "Номер аккаунта числом", "account")
        with store() as s:
            try:
                return {
                    "ranking": hashtags.ranking(s, int(raw)),
                    "quota": hashtags.quota(s, int(raw), ctx.now()),
                }
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден") from None

    @app.post("/api/analytics/hashtags/search")
    @api
    def analytics_hashtag_search() -> dict[str, Any]:
        data = body()
        account_id = data.get("account_id")
        if not isinstance(account_id, int) or isinstance(account_id, bool):
            raise ApiError(400, "Номер аккаунта числом", "account_id")
        with store() as s:
            try:
                return hashtags.search(
                    s,
                    ctx.settings(),
                    ctx.client_factory,
                    account_id,
                    str(data.get("tag") or ""),
                    ctx.now(),
                    "recent" if data.get("kind") == "recent" else "top",
                )
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден", "account_id") from None

    @app.get("/api/chat")
    @api
    def chat_state() -> dict[str, Any]:
        """Чат-помощник (#174): история, ожидающий вопрос и ошибка последнего ответа."""
        settings = ctx.settings()
        messages: list[dict[str, Any]] = []
        if settings.db_path.exists():
            with store() as s:
                messages = chat.history(s)
        runs = [r for r in worker.list_runs(settings.data_dir) if r.op == "chat"]
        latest = max(runs, key=lambda r: r.created_at, default=None)
        pending: dict[str, Any] | None = None
        error: str | None = None
        if latest is not None and latest.status in worker.ACTIVE and worker.pid_alive(latest.pid):
            pending = {
                "question": str(latest.args.get("question") or ""),
                # «waiting»: идёт нарезка или другая тяжёлая работа, вопрос ждёт своей очереди.
                "waiting": latest.status == "waiting",
            }
        elif latest is not None and latest.status == "failed":
            last_at = messages[-1]["created_at"] if messages else ""
            if latest.created_at.isoformat() > last_at:
                error = latest.message or "Ответ не получен"
        return {
            "messages": messages,
            "pending": pending,
            "error": error,
            "model": settings.llm_model,
        }

    @app.post("/api/chat")
    @api
    def chat_ask() -> dict[str, Any]:
        settings = ctx.settings()
        question = str(body().get("question") or "").strip()
        if not question:
            raise ApiError(422, "Напиши вопрос", "question")
        if len(question) > chat.MAX_QUESTION:
            raise ApiError(422, f"Вопрос не длиннее {chat.MAX_QUESTION} знаков", "question")
        if not settings.llm_model:
            raise ApiError(409, "Локальная модель выключена: задай REELSCLIPPER_LLM_MODEL")
        if worker.find_active(settings.data_dir, "chat") is not None:
            raise ApiError(409, "Предыдущий вопрос ещё обрабатывается")
        response.status = 202
        return spawn("chat", {"question": question})

    @app.delete("/api/chat")
    @api
    def chat_clear() -> Any:
        settings = ctx.settings()
        if worker.find_active(settings.data_dir, "chat") is not None:
            raise ApiError(409, "Дождись ответа на текущий вопрос")
        if settings.db_path.exists():
            with store() as s:
                chat.clear(s)
        response.status = 204
        return None

    @app.get("/api/dm")
    @api
    def dm_state() -> dict[str, Any]:
        """Автоответ в Директе (#173): аккаунты, правила, последние ответы."""
        settings = ctx.settings()
        if not settings.db_path.exists():
            return {
                "accounts": [],
                "disclosure": dm.DISCLOSURE,
                "default_disclosure": dm.DISCLOSURE,
            }
        with store() as s:
            return {
                "disclosure": dm.disclosure(s),
                "default_disclosure": dm.DISCLOSURE,
                "accounts": [
                    {"id": a.id, "username": a.username, **dm.status(s, int(a.id or 0), ctx.now())}
                    for a in s.list_accounts()
                ],
            }

    @app.post("/api/ig/<aid:int>/dm")
    @api
    def dm_toggle(aid: int) -> dict[str, Any]:
        on = body().get("enabled")
        if not isinstance(on, bool):
            raise ApiError(400, "enabled: true или false", "enabled")
        with store() as s:
            try:
                dm.set_enabled(s, aid, on, ctx.now())
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден") from None
            return dm.status(s, aid, ctx.now())

    @app.post("/api/ig/<aid:int>/dm/rules")
    @api
    def dm_rule_add(aid: int) -> dict[str, Any]:
        data = body()
        with store() as s:
            try:
                return dm.add_rule(
                    s,
                    aid,
                    str(data.get("keywords") or ""),
                    str(data.get("reply") or ""),
                    data.get("human") is True,
                )
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден") from None

    @app.delete("/api/ig/<aid:int>/dm/rules/<rid:int>")
    @api
    def dm_rule_remove(aid: int, rid: int) -> Any:
        with store() as s:
            dm.remove_rule(s, aid, rid)
        response.status = 204
        return None

    @app.put("/api/dm/disclosure")
    @api
    def dm_disclosure() -> dict[str, Any]:
        text = body().get("text")
        if text is not None and not isinstance(text, str):
            raise ApiError(400, "text: строка или null", "text")
        with store() as s:
            dm.set_disclosure(s, text)
            return {"disclosure": dm.disclosure(s)}

    @app.post("/api/ig/<aid:int>/dm/check")
    @api
    def dm_check(aid: int) -> dict[str, Any]:
        with store() as s:
            try:
                res = dm.check_now(s, ctx.settings(), ctx.client_factory, aid, ctx.now())
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден") from None
            return {
                "checked": res.checked,
                "replied": res.replied,
                "human": res.human,
                "failed": res.failed,
                "problem": res.problem,
                "notes": res.notes,
            }

    @app.get("/api/ig/<aid:int>/detail")
    @api
    def ig_account_detail(aid: int) -> dict[str, Any]:
        """Окно аккаунта (#114): доступ, лимит, Reels приложения со статистикой."""
        settings = ctx.settings()
        refresh = request.query.get("refresh") == "1"
        with store() as s:
            try:
                return account_detail.detail(
                    s, settings, ctx.client_factory, aid, ctx.now(), refresh=refresh
                )
            except AccountNotFound:
                raise ApiError(404, "Аккаунт не найден") from None

    @app.delete("/api/ig/<aid:int>")
    @api
    def ig_delete(aid: int) -> Any:
        """Удалить аккаунт; с Reels в плане нужен ``move_to`` или ``unqueue`` (FR-024)."""
        data = body()
        move_to = data.get("move_to")
        if move_to is not None and not _is_int(move_to):
            raise ApiError(400, "Номер аккаунта числом", "move_to")
        settings = ctx.settings()
        with store() as s:
            try:
                accounts.remove(
                    settings,
                    s,
                    aid,
                    ctx.now(),
                    move_to=move_to,
                    unqueue=bool(data.get("unqueue")),
                )
            except accounts.AccountInUse as exc:
                return _json(
                    {
                        "error": exc.message,
                        "field": exc.field,
                        "code": exc.code,
                        "queued": exc.queued,
                    },
                    409,
                )
        response.status = 204
        return None

    @app.put("/api/jobs/<job_id>/clips/<n:int>/account")
    @api
    def clip_account(job_id: str, n: int) -> dict[str, Any]:
        """Аккаунт Reel до постановки в очередь; ``template_hint``, если шаблон чужой."""
        account_id = body().get("account_id")
        if account_id is not None and (
            not isinstance(account_id, int) or isinstance(account_id, bool)
        ):
            raise ApiError(400, "Номер аккаунта числом", "account_id")
        with store() as s:
            job = get_job(s, job_id)
            return services.set_clip_account(s, job, n, account_id)

    @app.post("/api/ig/logout")
    @api
    def ig_logout() -> dict[str, Any]:
        return {"paused": services.ig_logout(ctx.settings())}

    @app.get("/api/scheduler")
    @api
    def scheduler_get() -> dict[str, Any]:
        return scheduler_view(ctx.settings(), fresh=True)

    @app.post("/api/scheduler")
    @api
    def scheduler_set() -> dict[str, Any]:
        settings = ctx.settings()
        if bool(body().get("enabled")):
            services.scheduler_install(settings)
        else:
            services.scheduler_uninstall(settings)
        return scheduler_view(settings, fresh=True)

    # --- карусели и фото-сторис (#155) -------------------------------------------------

    def posts_view() -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            names = {a.id: a.username for a in s.list_accounts()}
            rows = s.list_posts()
        rows.sort(key=lambda p: (p.status.value in ("published", "failed"), p.slot_at, p.id))
        return {
            "posts": [posts.view(settings, p, names.get(p.account_id)) for p in rows],
            "carousels_per_day": settings.carousels_per_day,
            "limits": {"min": posts.MIN_ITEMS, "max": posts.MAX_ITEMS},
        }

    @app.get("/api/posts")
    @api
    def posts_list() -> dict[str, Any]:
        return posts_view()

    @app.post("/api/posts/files")
    @api
    def posts_file_create() -> dict[str, Any]:
        """Сырое тело фото или видео во временную папку; из них потом собирается пост."""
        settings = ctx.settings()
        try:
            length = int(request.get_header("Content-Length") or "")
        except ValueError:
            raise ApiError(411, "Нужен размер файла (Content-Length)") from None
        name = unquote(request.get_header("X-Filename") or "file")
        stream = request.environ["wsgi.input"]

        def chunks() -> Any:
            left = length
            while left > 0:
                block = stream.read(min(1024 * 1024, left))
                if not block:
                    break
                left -= len(block)
                yield block

        try:
            out = posts.stage(settings, chunks(), name, length)
        except posts.PostError as exc:
            raise ApiError(422, exc.message, None, exc.code) from None
        response.status = 201
        return out

    @app.delete("/api/posts/files/<file_id>")
    @api
    def posts_file_delete(file_id: str) -> HTTPResponse:
        posts.discard_staged(ctx.settings(), [file_id])
        return HTTPResponse(status=204)

    @app.post("/api/posts")
    @api
    def posts_create() -> dict[str, Any]:
        data = body()
        settings = ctx.settings()
        try:
            kind = PostKind(str(data.get("kind") or ""))
        except ValueError:
            raise ApiError(400, "Вид поста: carousel или photo_story", "kind") from None
        ids = data.get("files")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ApiError(400, "Нужен список файлов", "files")
        account_id = data.get("account_id")
        if account_id is not None and not _is_int(account_id):
            raise ApiError(400, "Аккаунт: номер", "account_id")
        at = None
        if data.get("at"):
            at = services.check_upload_time(settings, str(data["at"]), ctx.now())
        with store() as s:
            account = s.get_account(account_id) if account_id else s.get_account()
            if account is None or account.id is None:
                raise ApiError(409, "Сначала подключи аккаунт Instagram", "account_id")
            try:
                paths = [posts.staged_path(settings, i) for i in ids]
                post = posts.add_post(
                    s,
                    settings,
                    ctx.ffmpeg().probe,
                    account=account,
                    kind=kind,
                    files=paths,
                    caption=str(data.get("caption") or ""),
                    now=ctx.now(),
                    at=at,
                )
            except posts.PostError as exc:
                raise ApiError(422, exc.message, None, exc.code) from None
        posts.discard_staged(settings, ids)
        response.status = 201
        return posts.view(settings, post, account.username)

    def _post_op(post_id: int, action: str) -> dict[str, Any]:
        settings = ctx.settings()
        with store() as s:
            try:
                if action == "retry":
                    post = posts.retry(s, settings, post_id, ctx.now())
                else:
                    post = posts.publish_now(s, post_id, ctx.now())
            except posts.PostError as exc:
                raise ApiError(409 if exc.code == 5 else 422, exc.message, None, exc.code) from None
            except StoreError:
                raise ApiError(404, "Пост не найден") from None
            names = {a.id: a.username for a in s.list_accounts()}
        return posts.view(settings, post, names.get(post.account_id))

    @app.post("/api/posts/<pid:int>/retry")
    @api
    def posts_retry(pid: int) -> dict[str, Any]:
        return _post_op(pid, "retry")

    @app.post("/api/posts/<pid:int>/now")
    @api
    def posts_now(pid: int) -> dict[str, Any]:
        return _post_op(pid, "now")

    @app.delete("/api/posts/<pid:int>")
    @api
    def posts_delete(pid: int) -> HTTPResponse:
        with store() as s:
            try:
                posts.remove(s, ctx.settings(), pid)
            except posts.PostError as exc:
                raise ApiError(409, exc.message, None, exc.code) from None
            except StoreError:
                raise ApiError(404, "Пост не найден") from None
        return HTTPResponse(status=204)

    # --- отчёт для диагностики (#156) --------------------------------------------------

    @app.post("/api/report")
    @api
    def report_create() -> dict[str, Any]:
        settings = ctx.settings()
        try:
            path = report_bundle.build(settings, ctx.now(), None, ctx.update_dir or ctx.workdir)
        except OSError as exc:
            raise ApiError(500, f"Отчёт не собран: {exc}") from None
        with contextlib.suppress(Exception):
            (ctx.revealer or reveal_file)(path)
        return {"path": str(path), "name": path.name, "size": path.stat().st_size}

    # --- обновление приложения (#153) --------------------------------------------------

    def update_root() -> Path:
        try:
            return ctx.update_dir or updater.project_root()
        except updater.UpdateError as exc:
            raise ApiError(409, exc.message) from None

    def update_view(status: updater.UpdateStatus | None, stale: bool) -> dict[str, Any]:
        out = (status or updater.UpdateStatus("unavailable", reason="Ещё не проверялось")).as_dict()
        out["stale"] = stale
        return out

    @app.get("/api/update")
    @api
    def update_get() -> dict[str, Any]:
        cached = updater.load_cache(ctx.settings().data_dir)
        return update_view(cached, updater.is_stale(cached, ctx.now()))

    @app.post("/api/update/check")
    @api
    def update_check() -> dict[str, Any]:
        status = updater.check(update_root(), ctx.now(), ctx.update_run)
        updater.save_cache(ctx.settings().data_dir, status)
        return update_view(status, False)

    @app.post("/api/update/apply")
    @api
    def update_apply() -> dict[str, Any]:
        settings = ctx.settings()
        try:
            status, updated = updater.apply(
                update_root(),
                settings.data_dir,
                settings.publish_lock,
                ctx.now(),
                ctx.update_run,
                in_app=True,
            )
        except updater.UpdateError as exc:
            raise ApiError(409, exc.message) from None
        return {**update_view(status, False), "restart": updated}

    # --- настройки (US4) ------------------------------------------------------------

    @app.get("/api/settings")
    @api
    def settings_get() -> dict[str, Any]:
        settings = ctx.settings()
        values = envfile.current(settings)
        return {
            "values": {k: values[k] for k in envfile.GUI_FIELDS},
            "tz": services.tz_view(settings, ctx.now()),
            "env_path": str(envfile.env_path(ctx.workdir)),
            "whisper_models": list(envfile.WHISPER_MODELS),
        }

    @app.put("/api/settings")
    @api
    def settings_put() -> dict[str, Any]:
        settings = ctx.settings()
        patch = {k: v for k, v in body().items() if k in envfile.GUI_FIELDS}
        envfile.write_patch(
            envfile.env_path(ctx.workdir),
            patch,
            envfile.current(settings),
            drop=(envfile.TIMEZONE_ENV,),
        )
        ctx._sched_cache = None
        values = envfile.current(ctx.settings())
        return {"values": {k: values[k] for k in envfile.GUI_FIELDS}}

    # --- расписание (фича 005, US4) ---------------------------------------------------

    @app.get("/api/schedule")
    @api
    def schedule_get() -> dict[str, Any]:
        return services.schedule_view(ctx.settings(), ctx.now())

    @app.put("/api/schedule")
    @api
    def schedule_put() -> dict[str, Any]:
        settings = ctx.settings()
        raw = body().get("slots")
        if not isinstance(raw, list):
            raise ApiError(400, "Нужен список slots")
        slots = services.parse_slots(raw)
        env = envfile.env_path(ctx.workdir)
        if settings.db_path.exists():
            with store() as s:
                new, _ = services.schedule_set(
                    s, settings, slots, ctx.now(), env, drop_timezone=True
                )
        else:
            new, _ = services.schedule_set(
                None, settings, slots, ctx.now(), env, drop_timezone=True
            )
        ctx._sched_cache = None
        return services.schedule_view(new, ctx.now())

    return app


def open_folder(path: Path) -> None:
    """Открыть папку в Finder / Проводнике / файловом менеджере."""
    if sys.platform == "darwin":
        cmd = ["open", str(path)]
    elif sys.platform == "win32":
        cmd = ["explorer", str(path)]
    else:
        cmd = ["xdg-open", str(path)]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def reveal_file(path: Path) -> None:
    """Показать файл в Finder (выделенным) или открыть его папку на других ОС."""
    if sys.platform == "darwin":
        cmd = ["open", "-R", str(path)]
    elif sys.platform == "win32":
        cmd = ["explorer", f"/select,{path}"]
    else:
        cmd = ["xdg-open", str(path.parent)]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ensure_thumb(job: Job, kind: str, n: int) -> Path | None:
    """Кадр-превью клипа (1 с) или обложка Reel; делается один раз ffmpeg-ом."""
    if kind == "reel":
        from reelsclipper.stages.prepare import load_asset

        asset = load_asset(job, n)
        if asset is None:
            kind = "clip"
        else:
            cover = job.job_dir / asset.cover_preview
            return cover if cover.is_file() else None
    if kind != "clip":
        return None
    files = sorted((job.job_dir / "clips").glob(f"clip_{n:02d}_*.mp4"))
    if not files:
        return None
    out = job.job_dir / "work" / "thumbs" / f"clip_{n:02d}.jpg"
    if out.is_file() and out.stat().st_mtime >= files[0].stat().st_mtime:
        return out
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.jpg")
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        "1",
        "-i",
        str(files[0]),
        "-frames:v",
        "1",
        "-vf",
        "scale=360:-2",
        "-q:v",
        "4",
        str(tmp),
    ]
    if sys.platform != "win32" and shutil.which("nice"):
        cmd = ["nice", "-n", "10", *cmd]
    try:
        subprocess.run(cmd, check=True, timeout=30, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        return None
    tmp.replace(out)
    return out
