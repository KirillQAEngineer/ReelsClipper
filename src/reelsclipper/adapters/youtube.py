"""Клиент YouTube Data API v3: вход OAuth, проверка канала, загрузка Shorts (#142, спека #140).

Сетевые обращения только к ``accounts.google.com``, ``oauth2.googleapis.com`` и
``www.googleapis.com`` с учётными данными владельца. Секреты (secret приложения, токен
обновления, токен доступа) в тексты ошибок не попадают: сообщения строятся без адресов и
проходят через ``secrets.mask``.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets as _secrets
import threading
import time
import urllib.parse
import webbrowser
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from reelsclipper.secrets import mask, remember

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)
TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 600.0
CHUNK = 1024 * 1024
LOGIN_TIMEOUT_S = 300.0
PRIVACIES = ("public", "unlisted", "private")
DEFAULT_CATEGORY = "24"  # «Развлечения»
TITLE_MAX = 100
DESCRIPTION_MAX_BYTES = 5000
SHORT_MAX_S = 180.0  # Short до 3 минут; длиннее YouTube покажет обычным видео
DAILY_UPLOADS = 100  # videos.insert в сутки на проект (документация Google, без аудита)
RETRIES = 3


class YouTubeError(RuntimeError):
    """Ошибка YouTube одной фразой; ``kind``: auth, quota, limit, net, other."""

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(mask(" ".join(message.split())))
        self.kind = kind


@dataclass(frozen=True)
class Channel:
    channel_id: str
    title: str


@dataclass(frozen=True)
class Credentials:
    client_id: str
    client_secret: str
    refresh_token: str | None = None

    def __post_init__(self) -> None:
        for value in (self.client_id, self.client_secret, self.refresh_token):
            if value:
                remember(value)


def new_pkce() -> tuple[str, str]:
    """Пара (verifier, challenge S256) для входа без передачи secret через адрес."""
    verifier = _secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def auth_url(client_id: str, redirect_uri: str, challenge: str, state: str) -> str:
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    return f"{AUTH_URL}?{query}"


class Loopback:
    """Одноразовый сервер на 127.0.0.1: ждёт перенаправление Google с кодом."""

    def __init__(self, state: str, port: int = 0, who: str = "Google") -> None:
        self._state = state
        self._event = threading.Event()
        self.code: str | None = None
        self.error: str | None = None
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                if "code" not in query and "error" not in query:
                    self.send_response(404)
                    self.end_headers()
                    return
                if query.get("state", [""])[0] != outer._state:
                    # чужой запрос не должен срывать вход: отвечаем 400 и ждём дальше
                    self.send_response(400)
                    self.end_headers()
                    return
                if "error" in query:
                    outer.error = f"{who} отказал: {query['error'][0]}"
                else:
                    outer.code = query["code"][0]
                body = (
                    "Готово, это окно можно закрыть."
                    if outer.code
                    else "Вход не удался, вернись в приложение."
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                outer._event.set()

            def log_message(self, format: str, *args: Any) -> None:
                return  # адрес с кодом не пишем в консоль

        self._server = http.server.HTTPServer(("127.0.0.1", port), Handler)
        self.redirect_uri = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> Loopback:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def wait(self, timeout: float) -> str:
        if not self._event.wait(timeout):
            raise YouTubeError("Вход не завершён вовремя: запусти его ещё раз", "auth")
        if self.code is None:
            raise YouTubeError(self.error or "Вход не удался", "auth")
        return self.code


def _http(transport: httpx.BaseTransport | None, timeout: float) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=timeout)


def _raise_for(resp: httpx.Response, what: str) -> None:
    """Превращает ответ с ошибкой в ``YouTubeError`` с понятной причиной."""
    try:
        data = resp.json()
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data, dict) else None
    reason = ""
    message = ""
    if isinstance(err, dict):
        message = str(err.get("message", ""))
        errors = err.get("errors") or []
        if errors and isinstance(errors[0], dict):
            reason = str(errors[0].get("reason", ""))
    elif isinstance(err, str):
        reason = err
        message = str(data.get("error_description", ""))
    if reason == "invalid_grant" or resp.status_code == 401:
        raise YouTubeError("Доступ к YouTube отозван: войди заново (yt login)", "auth")
    if reason in {
        "quotaExceeded",
        "uploadLimitExceeded",
        "dailyLimitExceeded",
        "rateLimitExceeded",
    }:
        raise YouTubeError("Суточный лимит загрузок YouTube исчерпан, попробуй завтра", "quota")
    if reason in {"invalid_client", "unauthorized_client"}:
        raise YouTubeError("Ключи приложения Google не подошли: проверь client_id и secret", "auth")
    if reason in {"forbidden", "insufficientPermissions", "youtubeSignupRequired"}:
        raise YouTubeError(f"{what}: нет прав или у аккаунта нет канала YouTube ({reason})", "auth")
    if resp.status_code >= 500:
        raise YouTubeError(f"{what}: сервис YouTube временно недоступен", "net")
    raise YouTubeError(f"{what}: {message or reason or resp.status_code}", "other")


def exchange_code(
    creds: Credentials,
    code: str,
    verifier: str,
    redirect_uri: str,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Меняет код на токен обновления."""
    try:
        with _http(transport, TIMEOUT_S) as http_:
            resp = http_.post(
                TOKEN_URL,
                data={
                    "client_id": creds.client_id,
                    "client_secret": creds.client_secret,
                    "code": code,
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
    except httpx.HTTPError as exc:
        raise YouTubeError(
            f"Google недоступен ({type(exc).__name__}): проверь интернет", "net"
        ) from None
    if resp.status_code != 200:
        _raise_for(resp, "Вход в YouTube")
    token = str(resp.json().get("refresh_token") or "")
    if not token:
        raise YouTubeError(
            "Google не выдал токен обновления: отзови доступ приложения в аккаунте Google "
            "и повтори вход",
            "auth",
        )
    remember(token)
    return token


def login(
    creds: Credentials,
    *,
    open_url: Callable[[str], object] = webbrowser.open,
    transport: httpx.BaseTransport | None = None,
    timeout: float = LOGIN_TIMEOUT_S,
    port: int = 0,
) -> str:
    """Вход через браузер: возвращает токен обновления."""
    verifier, challenge = new_pkce()
    state = _secrets.token_urlsafe(16)
    with Loopback(state, port) as loop:
        open_url(auth_url(creds.client_id, loop.redirect_uri, challenge, state))
        code = loop.wait(timeout)
        return exchange_code(creds, code, verifier, loop.redirect_uri, transport)


def _chunks(path: Path, start: int, progress: Callable[[int, int], None] | None) -> Iterator[bytes]:
    total = path.stat().st_size
    sent = start
    with path.open("rb") as fh:
        fh.seek(start)
        while chunk := fh.read(CHUNK):
            sent += len(chunk)
            yield chunk
            if progress is not None:
                progress(sent, total)


class YouTubeClient:
    def __init__(
        self,
        creds: Credentials,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = TIMEOUT_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not creds.refresh_token:
            raise YouTubeError("Вход в YouTube не выполнен: reelsclipper yt login", "auth")
        self._creds = creds
        self._transport = transport
        self._http = _http(transport, timeout)
        self._access: str | None = None
        self._expires = 0.0
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> YouTubeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._http.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise YouTubeError(
                f"YouTube недоступен ({type(exc).__name__}): проверь интернет", "net"
            ) from None

    def access_token(self) -> str:
        if self._access and time.monotonic() < self._expires - 60:
            return self._access
        resp = self._request(
            "POST",
            TOKEN_URL,
            data={
                "client_id": self._creds.client_id,
                "client_secret": self._creds.client_secret,
                "refresh_token": self._creds.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code != 200:
            _raise_for(resp, "Обновление доступа к YouTube")
        data = resp.json()
        self._access = str(data["access_token"])
        remember(self._access)
        self._expires = time.monotonic() + float(data.get("expires_in", 3600))
        return self._access

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token()}"}

    def channel(self) -> Channel:
        """Свой канал: заодно проверка, что доступ жив."""
        resp = self._request(
            "GET",
            f"{API}/channels",
            params={"part": "snippet", "mine": "true"},
            headers=self._auth(),
        )
        if resp.status_code != 200:
            _raise_for(resp, "Проверка канала YouTube")
        items = resp.json().get("items") or []
        if not items:
            raise YouTubeError(
                "У этого аккаунта Google нет канала YouTube: создай его на youtube.com", "auth"
            )
        item = items[0]
        return Channel(channel_id=str(item["id"]), title=str(item["snippet"]["title"]))

    def start_upload(
        self,
        path: Path,
        *,
        title: str,
        description: str,
        privacy: str = "public",
        category: str = DEFAULT_CATEGORY,
    ) -> str:
        """Открывает сеанс возобновляемой загрузки, возвращает его адрес."""
        if privacy not in PRIVACIES:
            raise YouTubeError(f"Приватность {privacy!r} не поддерживается", "other")
        body = {
            "snippet": {"title": title, "description": description, "categoryId": category},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
        }
        resp = self._request(
            "POST",
            UPLOAD_URL,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                **self._auth(),
                "X-Upload-Content-Length": str(path.stat().st_size),
                "X-Upload-Content-Type": "video/mp4",
            },
            json=body,
        )
        if resp.status_code != 200 or not resp.headers.get("Location"):
            _raise_for(resp, "Начало загрузки на YouTube")
        return str(resp.headers["Location"])

    def _put(self, session: str, path: Path, start: int, progress: Any) -> httpx.Response:
        total = path.stat().st_size
        headers = {
            **self._auth(),
            "Content-Length": str(total - start),
            "Content-Range": f"bytes {start}-{total - 1}/{total}",
            "Content-Type": "video/mp4",
        }
        with _http(self._transport, UPLOAD_TIMEOUT_S) as long_http:
            try:
                return long_http.put(
                    session, headers=headers, content=_chunks(path, start, progress)
                )
            except httpx.HTTPError as exc:
                raise YouTubeError(f"обрыв загрузки ({type(exc).__name__})", "net") from None

    def _offset(self, session: str, total: int) -> tuple[int, str | None]:
        """Сколько байт уже принял YouTube; либо id видео, если загрузка уже завершена."""
        resp = self._request(
            "PUT",
            session,
            headers={**self._auth(), "Content-Length": "0", "Content-Range": f"bytes */{total}"},
        )
        if resp.status_code in (200, 201):
            return total, str(resp.json()["id"])
        if resp.status_code == 308:
            rng = resp.headers.get("Range", "")
            return (int(rng.rsplit("-", 1)[1]) + 1 if "-" in rng else 0), None
        _raise_for(resp, "Проверка загрузки на YouTube")
        raise AssertionError("unreachable")

    def send(
        self,
        session: str,
        path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> str:
        """Загружает файл в открытый сеанс, при обрыве докачивает; возвращает id видео."""
        total = path.stat().st_size
        start = 0
        last: YouTubeError | None = None
        for attempt in range(RETRIES):
            if attempt:
                self._sleep(2.0**attempt)
                try:
                    start, done = self._offset(session, total)
                except YouTubeError as exc:
                    if exc.kind != "net":
                        raise
                    last = exc
                    continue
                if done:
                    return done
            try:
                resp = self._put(session, path, start, progress)
            except YouTubeError as exc:
                last = exc
                continue
            if resp.status_code in (200, 201):
                return str(resp.json()["id"])
            if resp.status_code >= 500 or resp.status_code == 308:
                last = YouTubeError("загрузка принята не полностью", "net")
                continue
            _raise_for(resp, "Загрузка на YouTube")
        raise YouTubeError(
            f"Не удалось загрузить на YouTube после {RETRIES} попыток: {last}", "net"
        )


def clamp_title(hook: str, tag: str = "#Shorts") -> str:
    """Заголовок Short: хук, обрезанный так, чтобы вместе с меткой уложиться в 100 символов."""
    hook = " ".join(hook.split())
    room = TITLE_MAX - len(tag) - 1
    if len(hook) > room:
        hook = hook[: room - 1].rstrip() + "…"
    return f"{hook} {tag}".strip()


def clamp_description(text: str) -> str:
    """Описание не длиннее 5000 байт UTF-8 (лимит YouTube), по границе символа."""
    raw = text.encode("utf-8")
    if len(raw) <= DESCRIPTION_MAX_BYTES:
        return text
    return raw[:DESCRIPTION_MAX_BYTES].decode("utf-8", errors="ignore").rstrip()


def parse_credentials(blob: str | None) -> Credentials | None:
    """Разбирает JSON из хранилища секретов; битая запись = нет входа."""
    if not blob:
        return None
    try:
        data = json.loads(blob)
        return Credentials(
            client_id=str(data["client_id"]),
            client_secret=str(data["client_secret"]),
            refresh_token=data.get("refresh_token") or None,
        )
    except (ValueError, KeyError, TypeError):
        return None
