"""Один экземпляр окна (research R9, FR-022)."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from reelsclipper.gui.single import SingleInstance

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="unix-сокеты")


def test_second_instance_asks_first_to_show(tmp_path: Path) -> None:
    import tempfile

    data = Path(tempfile.mkdtemp(prefix="rc", dir="/tmp"))  # путь сокета короче 104 байт
    first = SingleInstance(data)
    assert first.acquire()
    shown = threading.Event()
    first.listen(shown.set)
    try:
        second = SingleInstance(data)
        assert not second.acquire()
        assert second.notify_running()
        assert shown.wait(5)
    finally:
        first.release()
    third = SingleInstance(data)
    assert third.acquire()
    third.release()


def test_stale_socket_is_replaced(tmp_path: Path) -> None:
    import tempfile

    data = Path(tempfile.mkdtemp(prefix="rc", dir="/tmp"))
    (data / "gui.sock").write_text("", encoding="utf-8")
    inst = SingleInstance(data)
    assert inst.acquire()
    inst.listen(lambda: None)
    inst.release()
    assert not (data / "gui.sock").exists()
