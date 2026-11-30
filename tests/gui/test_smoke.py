"""Smoke-тест окна в настоящем браузере (T038, маркер ``gui``, вне CI).

Поднимает ``reelsclipper gui --browser --demo`` и проходит все разделы скриптом Playwright
на Node. Пропускается, если нет node, модуля playwright или ffmpeg.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

HERE = Path(__file__).parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_all_screens_render_without_console_errors() -> None:
    node = shutil.which("node")
    if node is None or shutil.which("ffmpeg") is None:
        pytest.skip("нужны node и ffmpeg")
    probe = subprocess.run([node, "-e", "require('playwright')"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("нет модуля playwright для node")
    port = _free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "reelsclipper",
            "gui",
            "--browser",
            "--demo",
            "--no-open",
            "--port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}/"
        for _ in range(240):
            try:
                urllib.request.urlopen(base, timeout=1).close()
                break
            except OSError:
                time.sleep(0.5)
        else:
            pytest.fail("демо-сервер не поднялся")
        out = HERE / "out"
        out.mkdir(exist_ok=True)
        run = subprocess.run(
            [node, str(HERE / "smoke.js"), base, str(out)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert run.returncode == 0, run.stdout + run.stderr
    finally:
        server.terminate()
        server.wait(timeout=10)
