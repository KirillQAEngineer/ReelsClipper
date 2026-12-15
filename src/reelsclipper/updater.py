"""Обновление приложения из ``origin/main`` без терминала (этап 3, A6, issue #153).

Папка проекта это git-клон. ``check`` делает ``git fetch`` и сравнивает с ``origin/main``;
``apply`` отказывает, пока приложение занято или в папке есть чужие правки, иначе делает
``git pull --ff-only`` и ``uv sync``. Само ничего не обновляет: решение за владельцем.
Репозиторий публичный, ключи не нужны.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from reelsclipper.locks import is_locked
from reelsclipper.worker import heavy_lock_path

BRANCH = "main"
REMOTE = "origin"
CACHE_NAME = "update.json"
CHECK_EVERY = timedelta(hours=24)
GIT_TIMEOUT_S = 60
SYNC_TIMEOUT_S = 900

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class UpdateError(RuntimeError):
    """Обновить нельзя; текст понятен владельцу."""

    def __init__(self, message: str, reasons: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.message = message
        self.reasons = list(reasons)


@dataclass
class UpdateStatus:
    state: str  # up_to_date | behind | unavailable
    behind: int = 0
    commits: list[str] = field(default_factory=list)
    reason: str = ""
    checked_at: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _git(args: Sequence[str], cwd: Path, run: Runner, timeout: int = GIT_TIMEOUT_S) -> str:
    result = run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )
    if result.returncode != 0:
        raise UpdateError((result.stderr or result.stdout or "git вернул ошибку").strip()[:300])
    return (result.stdout or "").strip()


def check(project_dir: Path, now: datetime, run: Runner = subprocess.run) -> UpdateStatus:
    """Сходить в сеть и сравнить с ``origin/main``. Любая неудача это ``unavailable``."""
    stamp = now.isoformat()
    try:
        if _git(["rev-parse", "--is-inside-work-tree"], project_dir, run) != "true":
            return UpdateStatus("unavailable", reason="Папка проекта не git-клон", checked_at=stamp)
        _git(["fetch", "--quiet", REMOTE, BRANCH], project_dir, run)
        behind = int(_git(["rev-list", "--count", f"HEAD..{REMOTE}/{BRANCH}"], project_dir, run))
        commits = (
            _git(
                ["log", "--format=%s", "-n", "5", f"HEAD..{REMOTE}/{BRANCH}"], project_dir, run
            ).splitlines()
            if behind
            else []
        )
    except (UpdateError, OSError, subprocess.SubprocessError, ValueError) as exc:
        reason = "git не найден" if isinstance(exc, FileNotFoundError) else str(exc)
        return UpdateStatus(
            "unavailable", reason=reason or "Не удалось проверить", checked_at=stamp
        )
    return UpdateStatus("behind" if behind else "up_to_date", behind, commits, "", stamp)


def blockers(project_dir: Path, data_dir: Path, publish_lock: Path, run: Runner) -> list[str]:
    """Почему сейчас обновлять нельзя (пустой список: можно)."""
    reasons: list[str] = []
    try:
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], project_dir, run)
        if branch != BRANCH:
            reasons.append(f"Папка проекта на ветке {branch}, а не {BRANCH}")
        if _git(["status", "--porcelain", "--untracked-files=no"], project_dir, run):
            reasons.append("В папке проекта есть неотправленные правки файлов")
    except (UpdateError, OSError, subprocess.SubprocessError) as exc:
        reasons.append(f"git: {exc}")
    if is_locked(heavy_lock_path(data_dir)):
        reasons.append("Идёт нарезка или другая тяжёлая работа")
    if is_locked(publish_lock):
        reasons.append("Идёт проход публикации")
    return reasons


def apply(
    project_dir: Path,
    data_dir: Path,
    publish_lock: Path,
    now: datetime,
    run: Runner = subprocess.run,
) -> tuple[UpdateStatus, bool]:
    """``git pull --ff-only`` и ``uv sync``. Возвращает статус и «код действительно обновлён»."""
    status = check(project_dir, now, run)
    if status.state == "unavailable":
        raise UpdateError(f"Обновление недоступно: {status.reason}")
    if status.state == "up_to_date":
        return status, False
    reasons = blockers(project_dir, data_dir, publish_lock, run)
    if reasons:
        raise UpdateError("Сейчас обновлять нельзя: " + "; ".join(reasons), reasons)
    try:
        _git(["pull", "--ff-only", REMOTE, BRANCH], project_dir, run)
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(f"git pull не удался: {exc}") from None
    uv = shutil.which("uv")
    if not uv:
        raise UpdateError("Код обновлён, но uv не найден: выполни в папке проекта `uv sync`")
    try:
        result = run(
            [uv, "sync", "--locked"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=SYNC_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(f"Код обновлён, но uv sync не запустился: {exc}") from None
    if result.returncode != 0:
        tail = (result.stderr or "").strip()[-300:]
        raise UpdateError(f"Код обновлён, но uv sync не удался: {tail}")
    done = UpdateStatus("up_to_date", 0, [], "", now.isoformat())
    save_cache(data_dir, done)
    return done, True


def save_cache(data_dir: Path, status: UpdateStatus) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / CACHE_NAME).write_text(json.dumps(status.as_dict()), encoding="utf-8")
    except OSError:
        pass


def load_cache(data_dir: Path) -> UpdateStatus | None:
    try:
        raw = json.loads((data_dir / CACHE_NAME).read_text("utf-8"))
        return UpdateStatus(
            state=str(raw["state"]),
            behind=int(raw.get("behind", 0)),
            commits=[str(c) for c in raw.get("commits", [])],
            reason=str(raw.get("reason", "")),
            checked_at=str(raw.get("checked_at", "")),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def is_stale(status: UpdateStatus | None, now: datetime) -> bool:
    if status is None or not status.checked_at:
        return True
    try:
        return now - datetime.fromisoformat(status.checked_at) >= CHECK_EVERY
    except ValueError:
        return True


def current(
    project_dir: Path, data_dir: Path, now: datetime, run: Runner = subprocess.run
) -> UpdateStatus:
    """Сохранённый результат; если ему больше суток, проверяет заново."""
    cached = load_cache(data_dir)
    if not is_stale(cached, now) and cached is not None:
        return cached
    fresh = check(project_dir, now, run)
    save_cache(data_dir, fresh)
    return fresh
