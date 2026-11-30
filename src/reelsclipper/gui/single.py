"""Один экземпляр окна: блокировка ``gui.lock`` и unix-сокет ``gui.sock`` (research R9)."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO

from reelsclipper.locks import _lock

SHOW = b"show\n"


class SingleInstance:
    """Первый процесс держит замок и слушает сокет; следующий просит его показать окно."""

    def __init__(self, data_dir: Path) -> None:
        self.lock_path = data_dir / "gui.lock"
        self.sock_path = data_dir / "gui.sock"
        self._file: IO[bytes] | None = None
        self._server: socket.socket | None = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        f = self.lock_path.open("a+b")
        try:
            _lock(f, blocking=False)
        except OSError:
            f.close()
            return False
        self._file = f
        return True

    def notify_running(self, timeout: float = 2.0) -> bool:
        """Попросить уже открытое окно выйти на передний план."""
        if not hasattr(socket, "AF_UNIX"):
            return False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(self.sock_path))
                s.sendall(SHOW)
            return True
        except OSError:
            return False

    def listen(self, on_show: Callable[[], None]) -> None:
        """Слушать просьбы показать окно в фоновом потоке."""
        if not hasattr(socket, "AF_UNIX"):
            return
        with contextlib.suppress(FileNotFoundError):
            self.sock_path.unlink()  # сокет от упавшего процесса
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.sock_path))
        os.chmod(self.sock_path, 0o600)
        server.listen(4)
        self._server = server

        def loop() -> None:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    conn.settimeout(1.0)
                    try:
                        data = conn.recv(16)
                    except OSError:
                        continue
                    if data.strip() == SHOW.strip():
                        with contextlib.suppress(Exception):
                            on_show()

        threading.Thread(target=loop, name="rc-single", daemon=True).start()

    def release(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(FileNotFoundError):
                self.sock_path.unlink()
            self._server = None
        if self._file is not None:
            self._file.close()
            self._file = None
