"""Запуск окна (``reelsclipper gui``): pywebview, один экземпляр, имя и иконка в Dock."""

from __future__ import annotations

import contextlib
import secrets
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

from reelsclipper.assets import ICON_PNG
from reelsclipper.config import Settings, load_settings
from reelsclipper.gui.server import GuiContext, make_app
from reelsclipper.gui.single import SingleInstance

TITLE = "ReelsClipper"
SIZE = (1100, 720)
MIN_SIZE = (860, 560)


class GuiUnavailable(RuntimeError):
    pass


def _macos_identity() -> None:
    """Имя «ReelsClipper» и иконка в Dock вместо «Python» (research R8)."""
    if sys.platform != "darwin":
        return
    with contextlib.suppress(Exception):
        from Foundation import NSBundle

        bundle = NSBundle.mainBundle()
        info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
        if info is not None:
            info["CFBundleName"] = TITLE
    with contextlib.suppress(Exception):
        from AppKit import NSApplication, NSImage

        image = NSImage.alloc().initWithContentsOfFile_(str(ICON_PNG))
        if image is not None:
            NSApplication.sharedApplication().setApplicationIconImage_(image)


def _background() -> str:
    return "#1c1c1e" if _dark_mode() else "#f5f5f7"


def _dark_mode() -> bool:
    if sys.platform != "darwin":
        return False
    with contextlib.suppress(Exception):
        import subprocess

        out = subprocess.run(
            ["defaults", "read", "-g", "AppleInterfaceStyle"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        return out.stdout.strip() == "Dark"
    return False


def run_window(settings: Settings | None = None) -> int:
    """Открывает окно; если оно уже открыто, выводит его вперёд. Код выхода."""
    settings = settings or load_settings()
    single = SingleInstance(settings.data_dir)
    if not single.acquire():
        single.notify_running()
        return 0
    try:
        import webview
    except Exception as exc:  # pragma: no cover - зависит от ОС
        single.release()
        raise GuiUnavailable(str(exc)) from exc
    _macos_identity()
    ctx = GuiContext(token=secrets.token_urlsafe(32), workdir=Path.cwd())
    window: Any = webview.create_window(
        TITLE,
        make_app(ctx),
        width=SIZE[0],
        height=SIZE[1],
        min_size=MIN_SIZE,
        background_color=_background(),
        text_select=True,
    )

    def show() -> None:
        window.restore()
        window.show()

    single.listen(show)
    try:
        webview.start(private_mode=True, icon=str(ICON_PNG))
    except Exception as exc:  # нет GUI-бэкенда (Linux без GTK/Qt)
        raise GuiUnavailable(str(exc)) from exc
    finally:
        single.release()
    return 0


def run_browser(port: int | None = None, demo: bool = False, open_browser: bool = True) -> int:
    """Тот же интерфейс в браузере: отладка и smoke-тесты (contracts/cli.md)."""
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class _Server(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    class _Quiet(WSGIRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

    token = secrets.token_urlsafe(32)
    if demo:
        from reelsclipper.gui.demo import demo_context

        ctx = demo_context(token)
    else:
        ctx = GuiContext(token=token, workdir=Path.cwd())
    app = make_app(ctx)
    port = port or 8765
    url = f"http://127.0.0.1:{port}/"
    sys.stdout.write(f"ReelsClipper: {url}\n")
    sys.stdout.flush()
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    with (
        make_server("127.0.0.1", port, app, server_class=_Server, handler_class=_Quiet) as srv,
        contextlib.suppress(KeyboardInterrupt),
    ):
        srv.serve_forever()
    return 0
