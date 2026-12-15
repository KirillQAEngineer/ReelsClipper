"""Клиент TikTok Content Posting API: вход OAuth, данные автора, загрузка видео (#164, спека #162).

Сетевые обращения только к ``www.tiktok.com`` и ``open.tiktokapis.com`` с ключами владельца.
Секреты (client_secret, токены) в тексты ошибок не попадают: сообщения строятся без адресов
и проходят через ``secrets.mask``. Токен обновления TikTok заменяется при каждом обновлении
доступа: новый токен сразу отдаётся вызывающему через ``on_refresh``, иначе вход теряется.
"""

from __future__ import annotations

import hashlib
import json
import secrets as _secrets
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from reelsclipper.adapters.youtube import Loopback
from reelsclipper.secrets import mask, remember

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com"
TOKEN_URL = f"{API}/v2/oauth/token/"
CREATOR_URL = f"{API}/v2/post/publish/creator_info/query/"
DIRECT_URL = f"{API}/v2/post/publish/video/init/"
INBOX_URL = f"{API}/v2/post/publish/inbox/video/init/"
STATUS_URL = f"{API}/v2/post/publish/status/fetch/"
USER_URL = f"{API}/v2/user/info/"
SCOPES = {"draft": "user.info.basic,video.upload", "direct": "user.info.basic,video.publish"}
MODES = ("draft", "direct")
PRIVACIES = ("SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "PUBLIC_TO_EVERYONE")
DEFAULT_PORT = 8421
CALLBACK_PATH = "/callback/"
TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 600.0
LOGIN_TIMEOUT_S = 300.0
MIN_CHUNK = 5 * 1024 * 1024
CHUNK = 10 * 1024 * 1024
CAPTION_MAX = 2200  # UTF-16 единиц
DAILY = {"draft": 5, "direct": 15}  # черновиков в ожидании / прямых постов в сутки на автора
RETRIES = 3
STATUS_WAIT_S = 120.0
STATUS_EVERY_S = 5.0


class TikTokError(RuntimeError):
    """Ошибка TikTok одной фразой; ``kind``: auth, limit, audit, net, rejected, other."""

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(mask(" ".join(message.split())))
        self.kind = kind


@dataclass(frozen=True)
class Creator:
    """Данные автора перед прямой публикацией (creator_info)."""

    username: str
    nickname: str
    privacy_options: tuple[str, ...]
    max_duration_s: int
    comment_disabled: bool
    duet_disabled: bool
    stitch_disabled: bool


@dataclass(frozen=True)
class Credentials:
    client_key: str
    client_secret: str
    refresh_token: str | None = None

    def __post_init__(self) -> None:
        for value in (self.client_key, self.client_secret, self.refresh_token):
            if value:
                remember(value)


def new_pkce() -> tuple[str, str]:
    """Пара (verifier, challenge): TikTok ждёт SHA-256 в шестнадцатеричной записи."""
    verifier = _secrets.token_urlsafe(64)
    return verifier, hashlib.sha256(verifier.encode("ascii")).hexdigest()


def redirect_uri(port: int = DEFAULT_PORT) -> str:
    """Адрес, который владелец заранее вносит в Login Kit приложения TikTok."""
    return f"http://127.0.0.1:{port}{CALLBACK_PATH}"


def auth_url(client_key: str, uri: str, challenge: str, state: str, mode: str = "draft") -> str:
    query = urllib.parse.urlencode(
        {
            "client_key": client_key,
            "response_type": "code",
            "scope": SCOPES[mode],
            "redirect_uri": uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{AUTH_URL}?{query}"


def _http(transport: httpx.BaseTransport | None, timeout: float) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=timeout)


def _error_of(resp: httpx.Response) -> tuple[str, str]:
    """(код, сообщение) ошибки из ответа TikTok: у OAuth ``error`` строка, у API объект."""
    try:
        data = resp.json()
    except ValueError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    err = data.get("error")
    if isinstance(err, dict):
        return str(err.get("code", "")), str(err.get("message", ""))
    if isinstance(err, str):
        return err, str(data.get("error_description", ""))
    return "", ""


def raise_for(resp: httpx.Response, what: str) -> None:
    """Превращает ответ с ошибкой в ``TikTokError`` с понятной причиной; ``ok`` пропускает."""
    code, message = _error_of(resp)
    if resp.status_code < 400 and code in ("", "ok"):
        return
    if code in {"access_token_invalid", "invalid_grant"} or resp.status_code == 401:
        if code == "scope_not_authorized":
            raise TikTokError("Нет разрешения на публикацию: войди заново (tt login)", "auth")
        raise TikTokError("Доступ к TikTok отозван или истёк: войди заново (tt login)", "auth")
    if code == "scope_not_authorized":
        raise TikTokError("Нет разрешения на публикацию: войди заново (tt login)", "auth")
    if code in {"invalid_client", "invalid_client_key", "client_key_invalid"}:
        raise TikTokError("Ключи приложения TikTok не подошли: проверь client_key и secret", "auth")
    if code == "unaudited_client_can_only_post_to_private_accounts":
        raise TikTokError(
            "Приложение TikTok не прошло аудит: публиковать можно только приватно "
            "(режим «Прямая публикация» + приватность SELF_ONLY, или режим «Черновик»)",
            "audit",
        )
    if code == "privacy_level_option_mismatch":
        raise TikTokError("Эта приватность недоступна автору: выбери другую (tt privacy)", "other")
    if code in {"spam_risk_too_many_posts", "reached_active_user_cap", "rate_limit_exceeded"}:
        raise TikTokError("Лимит TikTok на публикации исчерпан, попробуй позже", "limit")
    if code == "spam_risk_too_many_pending_share":
        raise TikTokError("В TikTok уже лежит 5 неопубликованных черновиков: опубликуй их", "limit")
    if code == "spam_risk_user_banned_from_posting":
        raise TikTokError("TikTok запретил этому автору публиковать через API", "auth")
    if resp.status_code >= 500:
        raise TikTokError(f"{what}: сервис TikTok временно недоступен", "net")
    raise TikTokError(f"{what}: {message or code or resp.status_code}", "other")


def _token_body(resp: httpx.Response, what: str) -> dict[str, Any]:
    if resp.status_code != 200:
        raise_for(resp, what)
    try:
        data = resp.json()
    except ValueError:
        raise TikTokError(f"{what}: непонятный ответ TikTok", "net") from None
    if not isinstance(data, dict) or "access_token" not in data:
        raise_for(resp, what)
        raise TikTokError(f"{what}: TikTok не выдал токен", "auth")
    return data


@dataclass(frozen=True)
class Login:
    refresh_token: str
    open_id: str
    scope: str


def exchange_code(
    creds: Credentials,
    code: str,
    verifier: str,
    uri: str,
    transport: httpx.BaseTransport | None = None,
) -> Login:
    """Меняет код на токены."""
    try:
        with _http(transport, TIMEOUT_S) as http_:
            resp = http_.post(
                TOKEN_URL,
                data={
                    "client_key": creds.client_key,
                    "client_secret": creds.client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": uri,
                    "code_verifier": verifier,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    except httpx.HTTPError as exc:
        raise TikTokError(
            f"TikTok недоступен ({type(exc).__name__}): проверь интернет", "net"
        ) from None
    data = _token_body(resp, "Вход в TikTok")
    token = str(data.get("refresh_token") or "")
    if not token:
        raise TikTokError("TikTok не выдал токен обновления: повтори вход", "auth")
    remember(token)
    remember(str(data["access_token"]))
    return Login(token, str(data.get("open_id") or ""), str(data.get("scope") or ""))


def login(
    creds: Credentials,
    *,
    mode: str = "draft",
    open_url: Callable[[str], object] = webbrowser.open,
    transport: httpx.BaseTransport | None = None,
    timeout: float = LOGIN_TIMEOUT_S,
    port: int = DEFAULT_PORT,
) -> Login:
    """Вход через браузер: возвращает токен обновления и open_id."""
    verifier, challenge = new_pkce()
    state = _secrets.token_urlsafe(16)
    try:
        loop = Loopback(state, port, who="TikTok")
    except OSError:
        raise TikTokError(
            f"Порт {port} занят: закрой программу, которая его держит", "auth"
        ) from None
    with loop:
        uri = redirect_uri(port)
        open_url(auth_url(creds.client_key, uri, challenge, state, mode))
        code = loop.wait(timeout)
        return exchange_code(creds, code, verifier, uri, transport)


def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count): файл меньше 5 МБ одним куском, иначе куски по 10 МБ,
    остаток уходит в последний кусок (без короткого хвоста, TikTok его не принимает)."""
    if size < MIN_CHUNK:
        return size, 1
    count = max(1, size // CHUNK)
    return (size, 1) if count == 1 else (CHUNK, count)


def clamp_caption(text: str) -> str:
    """Подпись не длиннее 2200 единиц UTF-16 (счёт TikTok), по границе символа."""
    text = text.strip()
    if len(text.encode("utf-16-le")) // 2 <= CAPTION_MAX:
        return text
    out: list[str] = []
    used = 0
    for ch in text:
        n = 2 if ord(ch) > 0xFFFF else 1
        if used + n > CAPTION_MAX:
            break
        out.append(ch)
        used += n
    return "".join(out).rstrip()


class TikTokClient:
    def __init__(
        self,
        creds: Credentials,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = TIMEOUT_S,
        sleep: Callable[[float], None] = time.sleep,
        on_refresh: Callable[[str], None] | None = None,
    ) -> None:
        if not creds.refresh_token:
            raise TikTokError("Вход в TikTok не выполнен: reelsclipper tt login", "auth")
        self._creds = creds
        self._refresh = creds.refresh_token
        self._transport = transport
        self._http = _http(transport, timeout)
        self._access: str | None = None
        self._expires = 0.0
        self._sleep = sleep
        self._on_refresh = on_refresh

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> TikTokClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._http.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise TikTokError(
                f"TikTok недоступен ({type(exc).__name__}): проверь интернет", "net"
            ) from None

    def access_token(self) -> str:
        if self._access and time.monotonic() < self._expires - 60:
            return self._access
        resp = self._request(
            "POST",
            TOKEN_URL,
            data={
                "client_key": self._creds.client_key,
                "client_secret": self._creds.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": self._refresh,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        data = _token_body(resp, "Обновление доступа к TikTok")
        self._access = str(data["access_token"])
        remember(self._access)
        self._expires = time.monotonic() + float(data.get("expires_in", 7200))
        new = str(data.get("refresh_token") or "")
        if new and new != self._refresh:
            # Старый токен после обновления не работает: новый сохраняется до любых других шагов.
            remember(new)
            self._refresh = new
            if self._on_refresh is not None:
                self._on_refresh(new)
        return self._access

    def _auth(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token()}",
            "Content-Type": "application/json; charset=UTF-8",
        }

    def profile(self) -> tuple[str, str]:
        """(open_id, имя): проверка, что доступ жив."""
        resp = self._request(
            "GET",
            USER_URL,
            params={"fields": "open_id,display_name"},
            headers=self._auth(),
        )
        raise_for(resp, "Проверка аккаунта TikTok")
        user = (resp.json().get("data") or {}).get("user") or {}
        open_id = str(user.get("open_id") or "")
        if not open_id:
            raise TikTokError("TikTok не вернул данные аккаунта: войди заново (tt login)", "auth")
        return open_id, str(user.get("display_name") or open_id)

    def creator(self) -> Creator:
        """Данные автора; нужны только прямой публикации (scope video.publish)."""
        resp = self._request("POST", CREATOR_URL, headers=self._auth(), content=b"")
        raise_for(resp, "Данные автора TikTok")
        d = resp.json().get("data") or {}
        return Creator(
            username=str(d.get("creator_username") or ""),
            nickname=str(d.get("creator_nickname") or ""),
            privacy_options=tuple(str(x) for x in d.get("privacy_level_options") or ()),
            max_duration_s=int(d.get("max_video_post_duration_sec") or 0),
            comment_disabled=bool(d.get("comment_disabled")),
            duet_disabled=bool(d.get("duet_disabled")),
            stitch_disabled=bool(d.get("stitch_disabled")),
        )

    def init(
        self,
        path: Path,
        *,
        mode: str,
        caption: str = "",
        privacy: str = "SELF_ONLY",
        creator: Creator | None = None,
    ) -> tuple[str, str]:
        """Открывает загрузку: возвращает (publish_id, upload_url)."""
        size = path.stat().st_size
        chunk, count = chunk_plan(size)
        body: dict[str, Any] = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": count,
            }
        }
        if mode == "direct":
            body["post_info"] = {
                "title": clamp_caption(caption),
                "privacy_level": privacy,
                "disable_comment": bool(creator and creator.comment_disabled),
                "disable_duet": bool(creator and creator.duet_disabled),
                "disable_stitch": bool(creator and creator.stitch_disabled),
                "brand_content_toggle": False,
                "brand_organic_toggle": False,
                "is_aigc": False,
            }
        resp = self._request(
            "POST", DIRECT_URL if mode == "direct" else INBOX_URL, headers=self._auth(), json=body
        )
        raise_for(resp, "Начало загрузки в TikTok")
        data = resp.json().get("data") or {}
        if not data.get("publish_id") or not data.get("upload_url"):
            raise TikTokError("Начало загрузки в TikTok: ответ без адреса загрузки", "other")
        return str(data["publish_id"]), str(data["upload_url"])

    def send(
        self,
        upload_url: str,
        path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        """Отправляет файл кусками по порядку; обрыв куска повторяется до ``RETRIES`` раз."""
        size = path.stat().st_size
        chunk, count = chunk_plan(size)
        with path.open("rb") as fh, _http(self._transport, UPLOAD_TIMEOUT_S) as long_http:
            for i in range(count):
                start = i * chunk
                end = size if i == count - 1 else start + chunk
                fh.seek(start)
                data = fh.read(end - start)
                headers = {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {start}-{end - 1}/{size}",
                }
                last: TikTokError | None = None
                for attempt in range(RETRIES):
                    if attempt:
                        self._sleep(2.0**attempt)
                    try:
                        resp = long_http.put(upload_url, headers=headers, content=data)
                    except httpx.HTTPError as exc:
                        last = TikTokError(f"обрыв загрузки ({type(exc).__name__})", "net")
                        continue
                    if resp.status_code in (200, 201, 206):
                        last = None
                        break
                    if resp.status_code >= 500:
                        last = TikTokError("TikTok принял кусок не полностью", "net")
                        continue
                    raise_for(resp, "Загрузка в TikTok")
                    raise TikTokError(f"Загрузка в TikTok: код {resp.status_code}", "other")
                if last is not None:
                    raise TikTokError(
                        f"Не удалось загрузить в TikTok после {RETRIES} попыток: {last}", "net"
                    )
                if progress is not None:
                    progress(end, size)

    def status(self, publish_id: str) -> tuple[str, str | None]:
        """(статус, причина сбоя): SEND_TO_USER_INBOX, PUBLISH_COMPLETE, FAILED и т. д."""
        resp = self._request(
            "POST", STATUS_URL, headers=self._auth(), content=json.dumps({"publish_id": publish_id})
        )
        raise_for(resp, "Статус публикации TikTok")
        d = resp.json().get("data") or {}
        return str(d.get("status") or ""), (str(d["fail_reason"]) if d.get("fail_reason") else None)

    def wait_done(self, publish_id: str, *, wait_s: float = STATUS_WAIT_S) -> str:
        """Ждёт, пока TikTok примет файл; возвращает последний статус (может быть не итоговым)."""
        waited = 0.0
        status = ""
        while True:
            status, reason = self.status(publish_id)
            if status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
                return status
            if status == "FAILED":
                raise TikTokError(f"TikTok отклонил видео: {fail_text(reason)}", "rejected")
            if waited >= wait_s:
                return status
            self._sleep(STATUS_EVERY_S)
            waited += STATUS_EVERY_S


FAIL_TEXT = {
    "file_format_check_failed": "формат файла не подошёл",
    "duration_check_failed": "длительность не подошла",
    "frame_rate_check_failed": "частота кадров не подошла",
    "picture_size_check_failed": "размер кадра не подошёл",
    "auth_removed": "доступ отозван",
    "publish_cancelled": "публикация отменена",
    "spam_risk": "TikTok счёл публикацию спамом",
    "spam_risk_text": "TikTok счёл подпись спамом",
    "spam_risk_too_many_posts": "дневной лимит публикаций",
    "spam_risk_user_banned_from_posting": "автору запрещена публикация",
    "internal": "внутренняя ошибка TikTok",
}


def fail_text(reason: str | None) -> str:
    return FAIL_TEXT.get(reason or "", reason or "причина не названа")


def parse_credentials(blob: str | None) -> Credentials | None:
    """Разбирает JSON из хранилища секретов; битая запись = нет ключей."""
    if not blob:
        return None
    try:
        data = json.loads(blob)
        return Credentials(
            client_key=str(data["client_key"]),
            client_secret=str(data["client_secret"]),
            refresh_token=data.get("refresh_token") or None,
        )
    except (ValueError, KeyError, TypeError):
        return None
