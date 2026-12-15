"""Отчёт для диагностики: zip с состоянием и хвостами логов без секретов (этап 3, A7, #156).

В архив попадают версия приложения, ОС, версия схемы БД, настройки, аккаунты (только @имена
и статусы), сводка очереди и постов и хвосты логов. Каждый текст проходит через ``redact``:
токены Instagram, Google и бота, ``client_secret``, chat id, домашняя папка и имя
пользователя ОС вырезаются. Отчёт никуда не отправляется: это файл на ПК.
"""

from __future__ import annotations

import getpass
import json
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from reelsclipper import __version__
from reelsclipper.config import Settings
from reelsclipper.secrets import mask
from reelsclipper.store import SCHEMA_VERSION, Store

TAIL_BYTES = 200_000
JOB_LOGS = 5
SECRET_KEYS = re.compile(r"token|secret|password|passwd|api_key|apikey|credential", re.IGNORECASE)
HIDDEN = "<скрыто>"

_PATTERNS = (
    re.compile(r"\b(?:EAA|IGAA|IGQ)[A-Za-z0-9_\-]{12,}"),  # токены Instagram и Facebook
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{10,}"),  # токен доступа Google
    re.compile(r"\b1//[A-Za-z0-9_\-]{20,}"),  # refresh token Google
    re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{10,}"),  # client_secret Google
    re.compile(r"\b\d{6,}:[A-Za-z0-9_\-]{30,}"),  # токен бота Telegram
    re.compile(
        r"((?:refresh_token|client_secret|access_token|password)\s*[=:]\s*)[^\s,;\"'&}]+", re.I
    ),
    re.compile(r"(\"(?:refresh_token|client_secret|access_token|password)\"\s*:\s*\")[^\"]+", re.I),
    re.compile(r"(chat[_ ]?id[\"']?\s*[:=]\s*)-?\d+", re.I),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-|]{8,}"),
)


def secret_values(settings: Settings, store: Store | None) -> set[str]:
    """Точные значения, которые нельзя оставить в тексте (chat id, ключи из .env)."""
    values: set[str] = set()
    if store is not None:
        for account in store.list_accounts():
            for value in (
                account.tg_chat_id,
                account.yt_channel_id,
                account.tt_open_id,
                account.ig_user_id,
            ):
                if value:
                    values.add(str(value))
        for key, value in store.prefs().items():
            if "chat" in key and value:
                values.add(value)
    for name, value in settings.model_dump().items():
        if SECRET_KEYS.search(name) and value is not None:
            raw = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
            if len(raw) >= 6:
                values.add(raw)
    values.update(_stored_secrets(settings, store))
    return {v for v in values if len(v) >= 4}


def _stored_secrets(settings: Settings, store: Store | None) -> set[str]:
    """Значения из связки ключей: токены аккаунтов, бота, YouTube, ключ TMDB."""
    from reelsclipper import secrets

    found: set[str] = set()
    getters: list[Any] = [
        lambda: secrets.get_token(settings),
        lambda: secrets.get_tg_token(settings),
        lambda: secrets.get_tmdb_key(settings),
    ]
    if store is not None:
        for account in store.list_accounts():
            getters.append(lambda a=account: secrets.get_token(settings, a.ig_user_id))
    for get in getters:
        try:
            value = get()
        except Exception:
            continue
        if isinstance(value, str) and value:
            found.add(value)
    for get_creds in (secrets.get_yt_credentials, secrets.get_tt_credentials):
        try:
            creds = get_creds(settings)
        except Exception:
            creds = None
        if creds:
            found.update(part for part in creds if isinstance(part, str) and part)
    return found


def _path_forms() -> list[str]:
    home = str(Path.home())
    forms = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}
    return sorted((f for f in forms if len(f) > 3), key=len, reverse=True)


def redact(text: str, known: Iterable[str] = ()) -> str:
    """Убирает секреты и личные пути из текста; повторный вызов ничего не меняет."""
    out = mask(text)
    for value in sorted(known, key=len, reverse=True):
        out = out.replace(value, HIDDEN)
    for pattern in _PATTERNS:
        out = pattern.sub(lambda m: (m.group(1) if m.groups() else "") + HIDDEN, out)
    for form in _path_forms():
        out = out.replace(form, "~")
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    if len(user) >= 3:
        out = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(user)}(?![A-Za-z0-9_])", "<user>", out)
    return out


def _tail(path: Path, limit: int = TAIL_BYTES) -> str:
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - limit))
            data = f.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace")
    if size > limit:
        text = text.split("\n", 1)[-1]  # первая строка могла оборваться посередине
    return text


def _git_commit(project: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _ffmpeg_version() -> str | None:
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "-version"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.stdout.splitlines() or [""])[0] or None


def _settings_view(settings: Settings) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in settings.model_dump(mode="json").items():
        out[key] = HIDDEN if SECRET_KEYS.search(key) and value else value
    return out


def _accounts_view(store: Store) -> list[dict[str, Any]]:
    rows = []
    for a in store.list_accounts():
        rows.append(
            {
                "id": a.id,
                "username": a.username,
                "default": a.is_default,
                "type": a.account_type.value,
                "status": a.status.value,
                "token_expires_at": a.token_expires_at.isoformat(),
                "token_problem": a.token_problem,
                "stories_enabled": a.stories_enabled,
                "telegram_linked": bool(a.tg_chat_id),
                "youtube_linked": bool(a.yt_channel_id),
                "youtube_problem": a.yt_problem,
                "tiktok_linked": bool(a.tt_open_id),
                "tiktok_problem": a.tt_problem,
            }
        )
    return rows


def _queue_view(store: Store) -> dict[str, Any]:
    pubs = store.list_publications()[-50:]
    posts = store.list_posts()[-50:]
    return {
        "publications": [
            {
                "id": p.id,
                "status": p.status.value,
                "slot_at": p.slot_at.isoformat(),
                "attempts": p.attempts,
                "error": p.error,
            }
            for p in pubs
        ],
        "posts": [
            {
                "id": p.id,
                "kind": p.kind.value,
                "status": p.status.value,
                "slot_at": p.slot_at.isoformat(),
                "attempts": p.attempts,
                "error": p.error,
            }
            for p in posts
        ],
    }


def log_files(settings: Settings, store: Store | None) -> list[tuple[str, Path]]:
    """Какие логи класть: общие и последние задач."""
    files: list[tuple[str, Path]] = [
        ("publish.log", settings.publish_log),
        ("scheduler.out.log", settings.data_dir / "scheduler.out.log"),
        ("scheduler.err.log", settings.data_dir / "scheduler.err.log"),
    ]
    if sys.platform == "darwin":
        files.append(("app.log", Path.home() / "Library" / "Logs" / "ReelsClipper" / "app.log"))
    elif sys.platform == "win32":
        from reelsclipper.gui.bundle import windows_log_dir

        files.append(("app.log", windows_log_dir() / "app.log"))
    if store is not None:
        for job in store.list_jobs(limit=JOB_LOGS):
            files.append((f"jobs/{job.id}.log", job.job_dir / "job.log"))
    return [(name, path) for name, path in files if path.is_file()]


def build(
    settings: Settings,
    now: datetime,
    dest_dir: Path | None = None,
    project_dir: Path | None = None,
) -> Path:
    """Собирает zip и возвращает путь. Базы нет: отчёт всё равно собирается (без очереди)."""
    out_dir = dest_dir or settings.data_dir / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"report-{now.astimezone(settings.tz):%Y%m%d-%H%M%S}.zip"
    store = Store(settings.db_path) if settings.db_path.exists() else None
    try:
        known = secret_values(settings, store)
        info = {
            "app_version": __version__,
            "git_commit": _git_commit(project_dir or Path.cwd()),
            "created_at": now.isoformat(),
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "schema_version": SCHEMA_VERSION,
            "ffmpeg": _ffmpeg_version(),
            "data_dir": str(settings.data_dir),
        }
        parts: dict[str, str] = {
            "info.json": json.dumps(info, ensure_ascii=False, indent=2),
            "settings.json": json.dumps(_settings_view(settings), ensure_ascii=False, indent=2),
            "README.txt": (
                "Отчёт ReelsClipper для диагностики. Токены, ключи, chat id и имя пользователя ОС\n"
                "вырезаны, но перед отправкой просмотри файлы. Отчёт сам никуда не отправляется.\n"
            ),
        }
        if store is not None:
            parts["accounts.json"] = json.dumps(_accounts_view(store), ensure_ascii=False, indent=2)
            parts["queue.json"] = json.dumps(_queue_view(store), ensure_ascii=False, indent=2)
        for name, path in log_files(settings, store):
            parts[f"logs/{name}"] = _tail(path)
        tmp = target.with_suffix(".part")
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for name, text in parts.items():
                    z.writestr(name, redact(text, known))
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
    finally:
        if store is not None:
            store.close()
    return target
