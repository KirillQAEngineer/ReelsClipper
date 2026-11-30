"""Уведомления на ПК об успехе и ошибке задачи (FR-024, research.md R10).

Основной путь: desktop-notifier с заголовком «ReelsClipper». На macOS вместо него
``osascript``: desktop-notifier там работает только из .app-бандла, а CLI запускается из
терминала. Если система уведомлений
недоступна, запись в лог и звуковой сигнал терминала. Отключается ``REELSCLIPPER_NOTIFY``.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from collections.abc import Callable

from reelsclipper.joblog import JobLog

TITLE = "ReelsClipper"


Notifier = Callable[[str, str], None]


# Текст передаётся аргументами, а не подставляется в скрипт: кавычки в нём безопасны.
OSASCRIPT = (
    "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
)


def macos_notify(title: str, message: str) -> None:
    """Уведомление macOS через osascript; бросает исключение при неудаче."""
    osascript = shutil.which("osascript")
    if osascript is None:
        raise RuntimeError("osascript не найден")
    subprocess.run(
        [osascript, "-e", OSASCRIPT, title, message],
        check=True,
        capture_output=True,
        timeout=10,
    )


def desktop_notify(title: str, message: str) -> None:
    """Отправка в систему уведомлений; бросает исключение, если отправить нельзя."""
    if sys.platform == "darwin":
        macos_notify(title, message)
        return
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
