"""Файловые блокировки между процессами: проход публикации, тяжёлая работа, задача.

Блокировка держится, пока открыт файл, и снимается ОС при смерти процесса, поэтому
по ней видно, жив ли владелец (фича 003, research.md R3).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import IO


def _lock(f: IO[bytes], blocking: bool) -> None:
    if os.name == "nt":
        import msvcrt

        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK  # type: ignore[attr-defined]
        msvcrt.locking(f.fileno(), mode, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))


@contextmanager
def try_lock(path: Path) -> Iterator[bool]:
    """Взять блокировку без ожидания: ``False``, если её держит другой процесс."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open("a+b")
    try:
        try:
            _lock(f, blocking=False)
        except OSError:
            yield False
            return
        yield True
    finally:
        f.close()


@contextmanager
def wait_lock(path: Path) -> Iterator[None]:
    """Ждать блокировку сколько нужно (одна тяжёлая операция за раз)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open("a+b")
    try:
        _lock(f, blocking=True)
        yield
    finally:
        f.close()


def is_locked(path: Path) -> bool:
    """Держит ли блокировку какой-то живой процесс (сам вызов её не оставляет)."""
    if not path.exists():
        return False
    with try_lock(path) as got:
        return not got


def job_lock_path(job_dir: Path) -> Path:
    return job_dir / "work" / ".running.lock"


def job_lock(job_dir: Path) -> AbstractContextManager[bool]:
    """Блокировка «задача идёт в этом процессе» (Pipeline.run)."""
    return try_lock(job_lock_path(job_dir))
