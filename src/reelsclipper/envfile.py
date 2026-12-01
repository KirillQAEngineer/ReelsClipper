"""Настройки из окна: чтение и запись ``REELSCLIPPER_*`` в ``.env`` (фича 003, research R7).

Пишутся только поля ``SettingsPatch`` (data-model.md). Значения сначала проверяются
моделью ``Settings``; при ошибке файл не меняется. Токен Instagram этим путём не
читается и не пишется.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from reelsclipper.config import Settings

PATCHABLE: dict[str, str] = {
    "publish_times": "REELSCLIPPER_PUBLISH_TIMES",
    "schedule": "REELSCLIPPER_SCHEDULE",
    "hashtags": "REELSCLIPPER_HASHTAGS",
    "auto_queue": "REELSCLIPPER_AUTO_QUEUE",
    "jobs_dir": "REELSCLIPPER_JOBS_DIR",
    "whisper_model": "REELSCLIPPER_WHISPER_MODEL",
    "notify": "REELSCLIPPER_NOTIFY",
}
# Поля раздела «Настройки» окна. Расписание пишет /api/schedule, а часовой пояс берётся
# только с ПК (фича 005, R9): окно его не показывает для выбора и не пишет.
GUI_FIELDS = ("hashtags", "auto_queue", "jobs_dir", "whisper_model", "notify")
TIMEZONE_ENV = "REELSCLIPPER_TIMEZONE"
WHISPER_MODELS = ("tiny", "base", "small", "medium")
MAX_TIMES = 3


class SettingsError(ValueError):
    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field


def env_path(workdir: Path | None = None) -> Path:
    """``.env`` в папке, из которой запущено приложение (как читает ``Settings``)."""
    return (workdir or Path.cwd()) / ".env"


def current(settings: Settings) -> dict[str, Any]:
    """Значения полей, которые окно может менять."""
    return {
        "publish_times": list(settings.publish_times),
        "schedule": settings.schedule,
        "hashtags": list(settings.hashtags),
        "auto_queue": settings.auto_queue,
        "jobs_dir": str(settings.jobs_dir),
        "whisper_model": settings.whisper_model,
        "notify": settings.notify,
    }


def _to_env(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list | tuple):
        return ",".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip()


def _quote(value: str) -> str:
    if value.startswith("[") and "'" not in value:
        return "'" + value + "'"  # JSON слотов: в одинарных кавычках без экранирования
    if value == "" or re.search(r"[\s#'\"]", value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def validate(patch: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, str]:
    """Проверяет патч и возвращает строки для ``.env``. Бросает :class:`SettingsError`."""
    unknown = sorted(set(patch) - set(PATCHABLE))
    if unknown:
        raise SettingsError(f"Это поле нельзя менять из окна: {unknown[0]}", unknown[0])
    values = {k: _to_env(v) for k, v in patch.items()}
    if "publish_times" in values:
        times = [t for t in values["publish_times"].split(",") if t]
        if not 1 <= len(times) <= MAX_TIMES:
            raise SettingsError(
                f"Публикаций в день: от 1 до {MAX_TIMES}, указано {len(times)}", "publish_times"
            )
    if "whisper_model" in values and values["whisper_model"] not in WHISPER_MODELS:
        raise SettingsError("Модель распознавания: " + ", ".join(WHISPER_MODELS), "whisper_model")
    if "jobs_dir" in values and not values["jobs_dir"]:
        raise SettingsError("Папка задач не указана", "jobs_dir")
    merged = {k: _to_env(v) for k, v in (base or {}).items()} | values
    try:
        Settings(**merged)  # type: ignore[arg-type]
    except ValidationError as exc:
        err = exc.errors()[0]
        loc = err.get("loc") or ()
        field = str(loc[0]) if loc else None
        msg = str(err.get("msg", exc)).removeprefix("Value error, ")
        raise SettingsError(f"Не подходит: {msg}", field) from None
    return values


def write_patch(
    path: Path,
    patch: dict[str, Any],
    base: dict[str, Any] | None = None,
    drop: tuple[str, ...] = (),
) -> None:
    """Обновляет строки ``.env`` на месте или добавляет в конец, остальное не трогает.

    ``drop`` это переменные, которые нужно убрать (окно убирает ``REELSCLIPPER_TIMEZONE``).
    """
    values = validate(patch, base)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pending = {PATCHABLE[k]: _quote(v) for k, v in values.items()}
    out: list[str] = []
    for line in lines:
        m = re.match(r"^\s*(?:export\s+)?([A-Z0-9_]+)\s*=", line)
        if m and m.group(1) in drop:
            continue
        if m and m.group(1) in pending:
            name = m.group(1)
            out.append(f"{name}={pending.pop(name)}")
        else:
            out.append(line)
    for name, value in pending.items():
        out.append(f"{name}={value}")
    tmp = path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, path)
