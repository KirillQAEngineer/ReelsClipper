"""Лог задачи: JSON Lines в ``<job_dir>/job.log`` и короткие строки в терминал (FR-023, R10).

Каждая запись: ``ts`` (UTC ISO 8601), ``level``, ``stage``, ``event`` и любые поля.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rich.console import Console

from reelsclipper.secrets import mask

LOG_NAME = "job.log"
_RESERVED = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonLinesFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "stage": getattr(record, "stage", None),
            "event": getattr(record, "event", record.getMessage()),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # Токен Instagram не попадает в лог ни в каком поле (FR-012, research.md R11).
        return mask(json.dumps(payload, ensure_ascii=False, default=str))


class JobLog:
    """Лог одной задачи. ``console=None`` отключает вывод в терминал."""

    def __init__(self, job_dir: Path, console: Console | None = None, name: str = LOG_NAME) -> None:
        job_dir.mkdir(parents=True, exist_ok=True)
        self.path = job_dir / name
        self.console = console
        self._logger = logging.getLogger(f"reelsclipper.job.{job_dir.name}.{id(self)}")
        self._logger.setLevel(logging.DEBUG)
        self._logger.propagate = False
        self._handler = logging.FileHandler(self.path, encoding="utf-8")
        self._handler.setFormatter(JsonLinesFormatter())
        self._logger.addHandler(self._handler)

    def close(self) -> None:
        self._logger.removeHandler(self._handler)
        self._handler.close()

    def __enter__(self) -> JobLog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def log(
        self,
        level: int,
        event: str,
        stage: str | None = None,
        message: str | None = None,
        exc_info: bool = False,
        **fields: Any,
    ) -> None:
        self._logger.log(
            level,
            event,
            extra={"stage": stage, "event": event, "fields": fields},
            exc_info=exc_info,
        )
        if self.console is not None and message:
            style = {logging.WARNING: "yellow", logging.ERROR: "red"}.get(level)
            self.console.print(message, style=style, highlight=False)

    def info(self, event: str, stage: str | None = None, **kw: Any) -> None:
        self.log(logging.INFO, event, stage, **kw)

    def warning(self, event: str, stage: str | None = None, **kw: Any) -> None:
        self.log(logging.WARNING, event, stage, **kw)

    def error(self, event: str, stage: str | None = None, **kw: Any) -> None:
        self.log(logging.ERROR, event, stage, **kw)


def read_events(path: Path) -> list[dict[str, Any]]:
    """Читает ``job.log`` (для ``status`` и тестов)."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]
