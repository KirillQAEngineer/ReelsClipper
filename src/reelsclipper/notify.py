"""Уведомления на ПК об успехе и ошибке задачи (FR-024, research.md R10).

Основной путь: desktop-notifier с заголовком «ReelsClipper». Если система уведомлений
недоступна, запись в лог и звуковой сигнал терминала. Отключается ``REELSCLIPPER_NOTIFY``.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from typing import Protocol

from reelsclipper.joblog import JobLog

TITLE = "ReelsClipper"


class Notifier(Protocol):
    def __call__(self, title: str, message: str) -> None: ...


def desktop_notify(title: str, message: str) -> None:
    """Отправка через desktop-notifier; бросает исключение, если отправить нельзя."""
    from desktop_notifier import DesktopNotifier

    notifier = DesktopNotifier(app_name=TITLE)
    asyncio.run(notifier.send(title=title, message=message))


def _bell() -> None:
    sys.stderr.write("\a")
    sys.stderr.flush()


def notify(
    message: str,
    *,
    enabled: bool = True,
    log: JobLog | None = None,
    sender: Notifier | None = None,
    bell: Callable[[], None] = _bell,
) -> bool:
    """Отправляет уведомление. Возвращает ``True``, если ушло в систему уведомлений."""
    if not enabled:
        return False
    send = sender or desktop_notify
    try:
        send(TITLE, message)
    except Exception as exc:  # система уведомлений недоступна: фолбэк, задача не падает
        if log is not None:
            log.warning("notify.fallback", message=None, text=message, error=str(exc))
        bell()
        return False
    if log is not None:
        log.info("notify.sent", text=message)
    return True
