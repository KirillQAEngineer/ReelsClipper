"""Вызов WSGI-приложения окна без сервера и без окна (contracts/gui-api.md)."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from typing import Any
from wsgiref.util import setup_testing_defaults

TOKEN = "test-session-token"


@dataclass
class Resp:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


def call(
    app: Any,
    method: str,
    path: str,
    body: Any = None,
    *,
    token: str | None = TOKEN,
    headers: dict[str, str] | None = None,
    content_type: str | None = "application/json",
) -> Resp:
    path, _, query = path.partition("?")
    if isinstance(body, bytes):
        raw = body  # сырой файл (POST /api/uploads)
    else:
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
    if body is None and method in ("POST", "PUT"):
        raw = b"{}"
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "wsgi.input": io.BytesIO(raw),
        "CONTENT_LENGTH": str(len(raw)),
    }
    if method in ("POST", "PUT") and content_type:
        environ["CONTENT_TYPE"] = content_type
    if token is not None:
        environ["HTTP_X_RC_TOKEN"] = token
    for k, v in (headers or {}).items():
        environ["HTTP_" + k.upper().replace("-", "_")] = v
    setup_testing_defaults(environ)
    captured: dict[str, Any] = {}

    def start_response(status: str, hdrs: list[tuple[str, str]], exc_info: Any = None) -> Any:
        captured["status"] = int(status.split()[0])
        captured["headers"] = {k.lower(): v for k, v in hdrs}
        return lambda data: None

    chunks = app(environ, start_response)
    try:
        data = b"".join(chunks)
    finally:
        close = getattr(chunks, "close", None)
        if close:
            close()
    return Resp(captured["status"], captured["headers"], data)
