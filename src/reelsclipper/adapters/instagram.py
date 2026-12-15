"""Instagram API: Instagram Login (graph.instagram.com) и Facebook Login (graph.facebook.com).

Узкий клиент на ``httpx``: профиль, контейнер Reel, загрузка файла с ПК (resumable upload,
без хостинга), статус обработки, публикация, ссылка, свежие медиа, суточный лимит и
продление токена. Ошибки Graph API превращаются в исключения из ``reelsclipper.errors``.
Токен передаётся только в запросы и никогда не попадает в текст исключений.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import httpx

from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError
from reelsclipper.secrets import mask

__all__ = [
    "IgAccountNotFound",
    "IgAuthError",
    "IgError",
    "IgQuotaError",
    "IgTransientError",
    "InstagramClient",
    "is_facebook_token",
    "raise_for_graph_error",
]

GRAPH_HOST = "https://graph.instagram.com"
# Ключи «Instagram API через Facebook Login» (EAA…, в том числе бессрочный ключ системного
# пользователя бизнес-портфеля) работают только через graph.facebook.com.
FB_GRAPH_HOST = "https://graph.facebook.com"
UPLOAD_HOST = "https://rupload.facebook.com"
REQUEST_TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 600.0
CHUNK = 1024 * 1024

TRANSIENT_CODES = frozenset({1, 2, 4, 17, 32, 341, 613})
AUTH_CODES = frozenset({10, 190}) | frozenset(range(200, 300))
QUOTA_SUBCODES = frozenset({2207042})


def raise_for_graph_error(response: httpx.Response) -> dict[str, Any]:
    """JSON ответа или исключение по коду ошибки Graph API (research.md R10)."""
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict) and isinstance(body, dict):
        # rupload.facebook.com отвечает не {"error": ...}, а {"debug_info": ...}.
        debug = body.get("debug_info")
        if isinstance(debug, dict) and (response.status_code >= 400 or debug.get("message")):
            error = {
                "message": " ".join(str(debug.get(k)) for k in ("type", "message") if debug.get(k)),
                "is_transient": bool(debug.get("retriable")),
            }
    if response.status_code < 400 and not error:
        return body if isinstance(body, dict) else {}
    err: Mapping[str, Any] = error if isinstance(error, dict) else {}
    message = mask(str(err.get("error_user_msg") or err.get("message") or "").strip())
    code = err.get("code")
    subcode = err.get("error_subcode")
    code = int(code) if isinstance(code, int | str) and str(code).isdigit() else None
    subcode = int(subcode) if isinstance(subcode, int | str) and str(subcode).isdigit() else None
    text = message or f"Instagram ответил HTTP {response.status_code}"
    if subcode in QUOTA_SUBCODES:
        raise IgQuotaError(text, code, subcode)
    if code in AUTH_CODES:
        raise IgAuthError(text, code, subcode)
    if code in TRANSIENT_CODES or err.get("is_transient") or response.status_code >= 500:
        raise IgTransientError(text, code, subcode)
    if response.status_code == 429:
        raise IgTransientError(text, code, subcode)
    raise IgError(text, code, subcode)


class IgAccountNotFound(IgError):
    """По ключу Facebook Login не определить аккаунт Instagram: нужен его ID."""


def is_facebook_token(token: str) -> bool:
    """Ключ выдан через Facebook Login (а не «Instagram API with Instagram login»)."""
    return token.strip().startswith("EAA")


def _chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            yield chunk


class InstagramClient:
    """Клиент Graph API для своего профессионального аккаунта."""

    def __init__(
        self,
        token: str,
        api_version: str = "v23.0",
        *,
        user_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.token = token
        self.api_version = api_version
        self.user_id = user_id
        self.facebook = is_facebook_token(token)
        # Колбэк прогресса загрузки (отправлено, всего байт); ставит публикатор.
        self.on_upload_progress: Callable[[int, int], None] | None = None
        self.host = FB_GRAPH_HOST if self.facebook else GRAPH_HOST
        self._http = httpx.Client(transport=transport, timeout=REQUEST_TIMEOUT_S)
        self._dm_node: tuple[str, str | None] | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> InstagramClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- HTTP -------------------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.host}/{self.api_version}/{path.lstrip('/')}"

    def _send(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        params = dict(kwargs.pop("params", None) or {})
        params.setdefault("access_token", self.token)
        try:
            response = self._http.request(method, url, params=params, **kwargs)
        except httpx.TimeoutException as exc:
            raise IgTransientError(f"Instagram не ответил вовремя ({type(exc).__name__})") from None
        except httpx.TransportError as exc:
            raise IgTransientError(f"Нет связи с Instagram ({type(exc).__name__})") from None
        return raise_for_graph_error(response)

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        return self._send("GET", self._url(path), params=params)

    def _post(self, path: str, **data: Any) -> dict[str, Any]:
        return self._send("POST", self._url(path), data=data)

    def _uid(self) -> str:
        if self.user_id is None:
            self.me()
        assert self.user_id is not None
        return self.user_id

    # --- API ----------------------------------------------------------------------------

    def me(self) -> dict[str, Any]:
        """``user_id``, ``username``, ``account_type`` текущего токена."""
        if self.facebook:
            return self._me_facebook()
        data = self._get("me", fields="user_id,username,account_type")
        if data.get("user_id"):
            self.user_id = str(data["user_id"])
        return data

    def _me_facebook(self) -> dict[str, Any]:
        """Аккаунт Instagram для ключа через Facebook Login.

        Через Facebook API доступны только профессиональные аккаунты, а ``account_type``
        не отдаётся, поэтому он считается ``BUSINESS``. Без известного ID аккаунт ищется
        среди страниц Facebook ключа (нужно право ``pages_show_list``).
        """
        if self.user_id is None:
            pages = self._get("me/accounts", fields="instagram_business_account{id,username}")
            data_rows = pages.get("data")
            rows: list[Any] = data_rows if isinstance(data_rows, list) else []
            found = [
                r["instagram_business_account"]
                for r in rows
                if isinstance(r, dict) and isinstance(r.get("instagram_business_account"), dict)
            ]
            if len(found) != 1:
                raise IgAccountNotFound(
                    "Не удалось определить аккаунт Instagram по ключу: укажи ID аккаунта"
                    if not found
                    else "К ключу привязано несколько аккаунтов Instagram: укажи ID нужного"
                )
            self.user_id = str(found[0]["id"])
        try:
            data = self._get(self.user_id, fields="id,username")
        except IgAuthError:
            raise
        except IgError:
            raise IgAccountNotFound("Instagram не нашёл аккаунт с таким ID") from None
        if not data.get("id"):
            raise IgAccountNotFound("Instagram не нашёл аккаунт с таким ID")
        self.user_id = str(data["id"])
        return {
            "user_id": self.user_id,
            "username": data.get("username"),
            "account_type": "BUSINESS",
        }

    def token_expires_in(self) -> int | None:
        """Сколько секунд живёт ключ: 0 бессрочный, ``None`` неизвестно.

        Срок знает только Facebook (``debug_token``); для ключей Instagram login он
        известен заранее (60 дней) и продлевается ``refresh_token``.
        """
        if not self.facebook:
            return None
        try:
            data = self._get("debug_token", input_token=self.token).get("data") or {}
        except IgAuthError:
            raise
        except IgError:
            return None
        expires_at = data.get("expires_at")
        if not isinstance(expires_at, int):
            return None
        if expires_at == 0:
            return 0
        return max(1, expires_at - int(time.time()))

    def refresh_token(self) -> tuple[str, int]:
        """Новый долгоживущий токен и его срок в секундах; клиент переходит на него."""
        if self.facebook:
            raise IgError("Ключ через Facebook Login не продлевается автоматически")
        data = self._send(
            "GET", f"{GRAPH_HOST}/refresh_access_token", params={"grant_type": "ig_refresh_token"}
        )
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise IgError("Instagram не вернул новый токен")
        self.token = token
        return token, int(data.get("expires_in") or 0)

    def publishing_limit(self) -> tuple[int, int]:
        """Сколько публикаций за последние 24 ч использовано и сколько можно."""
        data = self._get(f"{self._uid()}/content_publishing_limit", fields="quota_usage,config")
        rows = data.get("data") or [{}]
        row = rows[0] if isinstance(rows, list) and rows else {}
        config = row.get("config") or {}
        return int(row.get("quota_usage") or 0), int(config.get("quota_total") or 100)

    def create_reel_container(self, caption: str, thumb_offset_ms: int) -> str:
        data = self._post(
            f"{self._uid()}/media",
            media_type="REELS",
            upload_type="resumable",
            caption=caption,
            thumb_offset=str(thumb_offset_ms),
            share_to_feed="true",
        )
        container_id = data.get("id")
        if not container_id:
            raise IgError("Instagram не вернул id контейнера")
        return str(container_id)

    def create_story_container(self) -> str:
        """Контейнер видеосторис (#116): без подписи, файл грузится как у Reel."""
        data = self._post(f"{self._uid()}/media", media_type="STORIES", upload_type="resumable")
        container_id = data.get("id")
        if not container_id:
            raise IgError("Instagram не вернул id контейнера сторис")
        return str(container_id)

    def create_carousel_item_container(self) -> str:
        """Контейнер видео-пункта карусели (B3): файл грузится как у Reel, без хостинга."""
        data = self._post(
            f"{self._uid()}/media",
            media_type="VIDEO",
            is_carousel_item="true",
            upload_type="resumable",
        )
        container_id = data.get("id")
        if not container_id:
            raise IgError("Instagram не вернул id пункта карусели")
        return str(container_id)

    def create_carousel_container(self, children: list[str], caption: str) -> str:
        """Контейнер карусели из готовых контейнеров пунктов (2–10 штук)."""
        data = self._post(
            f"{self._uid()}/media",
            media_type="CAROUSEL",
            children=",".join(children),
            caption=caption,
        )
        container_id = data.get("id")
        if not container_id:
            raise IgError("Instagram не вернул id контейнера карусели")
        return str(container_id)

    def upload(self, container_id: str, path: Path) -> None:
        """Загрузка файла с ПК одним запросом (research.md R2, шаг 2)."""
        size = path.stat().st_size
        url = f"{UPLOAD_HOST}/ig-api-upload/{self.api_version}/{container_id}"
        headers = {
            "Authorization": f"OAuth {self.token}",
            "offset": "0",
            "file_size": str(size),
            # Без Content-Length httpx шлёт поток как chunked, а rupload такое тело
            # не принимает (503/400). С ним поток уходит обычным телом.
            "Content-Length": str(size),
        }
        try:
            response = self._http.post(
                url, headers=headers, content=self._counted(path, size), timeout=UPLOAD_TIMEOUT_S
            )
        except httpx.TimeoutException:
            raise IgTransientError("Загрузка видео в Instagram не успела за 10 минут") from None
        except httpx.TransportError as exc:
            raise IgTransientError(
                f"Обрыв связи при загрузке видео ({type(exc).__name__})"
            ) from None
        data = raise_for_graph_error(response)
        if data.get("success") is False:
            raise IgTransientError(mask(str(data.get("message") or "Загрузка видео не принята")))

    def _counted(self, path: Path, size: int) -> Iterator[bytes]:
        sent = 0
        for chunk in _chunks(path):
            yield chunk
            sent += len(chunk)
            if self.on_upload_progress is not None:
                self.on_upload_progress(sent, size)

    def container_status(self, container_id: str) -> tuple[str, str]:
        """``status_code`` (FINISHED, IN_PROGRESS, ERROR, EXPIRED, PUBLISHED) и пояснение."""
        data = self._get(container_id, fields="status_code,status")
        return str(data.get("status_code") or ""), str(data.get("status") or "")

    def publish(self, container_id: str) -> str:
        data = self._post(f"{self._uid()}/media_publish", creation_id=container_id)
        media_id = data.get("id")
        if not media_id:
            raise IgError("Instagram не вернул id опубликованного Reel")
        return str(media_id)

    def permalink(self, media_id: str) -> str:
        return str(self._get(media_id, fields="permalink").get("permalink") or "")

    def recent_media(self, limit: int = 25) -> list[dict[str, Any]]:
        data = self._get(
            f"{self._uid()}/media", fields="id,caption,permalink,timestamp", limit=str(limit)
        )
        rows = data.get("data")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def media_stats(self, media_id: str) -> dict[str, int | None]:
        """Лайки, комментарии и просмотры своего медиа (#114).

        Просмотры берутся из insights (метрика ``views``) и требуют права
        ``instagram_manage_insights``; без него и при любой ошибке insights, кроме сети и
        недействительного ключа, ``views`` равно ``None`` («нет данных», не ноль).
        """
        data = self._get(media_id, fields="like_count,comments_count")
        stats: dict[str, int | None] = {
            "likes": _int(data.get("like_count")),
            "comments": _int(data.get("comments_count")),
            "views": None,
        }
        try:
            insights = self._get(f"{media_id}/insights", metric="views")
        except (IgTransientError, IgQuotaError):
            raise
        except IgError as exc:
            if exc.code == 190:
                raise
            return stats
        stats["views"] = _metric(insights, "views")
        return stats

    def business_discovery(self, username: str, limit: int = 50) -> list[dict[str, Any]]:
        """Последние медиа чужого Business/Creator-аккаунта (#115, Business Discovery).

        Работает только с ключом Facebook Login (EAA…): ``IgError`` с кодом ``None`` и
        пояснением для ключа Instagram Login. Не найден или не профессиональный аккаунт
        даёт ``IgError`` (код 110 или 100). Возвращает ``id``, ``permalink``, ``thumb``,
        ``caption``, ``timestamp``, ``video`` (Reel или видео), ``likes``, ``comments``,
        ``views`` (``None``, если API не отдал).
        """
        if not self.facebook:
            raise IgError("Business Discovery работает только с ключом Facebook Login (EAA…)")
        if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", username):
            raise IgError("Имя канала: буквы, цифры, точка и подчёркивание", 100)
        fields = (
            "id,permalink,thumbnail_url,media_url,caption,timestamp,media_type,"
            "media_product_type,like_count,comments_count,view_count"
        )
        data = self._get(
            self._uid(),
            fields=f"business_discovery.username({username}){{media.limit({limit}){{{fields}}}}}",
        )
        box = data.get("business_discovery")
        media = box.get("media") if isinstance(box, dict) else None
        rows = media.get("data") if isinstance(media, dict) else None
        out: list[dict[str, Any]] = []
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            out.append(
                {
                    "id": str(r["id"]),
                    "permalink": str(r.get("permalink") or ""),
                    "thumb": str(r.get("thumbnail_url") or r.get("media_url") or ""),
                    "caption": str(r.get("caption") or ""),
                    "timestamp": str(r.get("timestamp") or ""),
                    "video": r.get("media_type") == "VIDEO"
                    or r.get("media_product_type") == "REELS",
                    "likes": _int(r.get("like_count")),
                    "comments": _int(r.get("comments_count")),
                    "views": _int(r.get("view_count")),
                }
            )
        return out

    # --- Директ (#172, Instagram Messaging API) -----------------------------------------

    def _dm_route(self) -> tuple[str, str | None]:
        """Узел и ключ для Директа: Instagram Login берёт сам аккаунт, Facebook Login Страницу."""
        if self._dm_node is None:
            if not self.facebook:
                self._dm_node = (self._uid(), None)
            else:
                pages = self._get(
                    "me/accounts", fields="id,access_token,instagram_business_account{id}"
                )
                rows = pages.get("data")
                for r in rows if isinstance(rows, list) else []:
                    box = r.get("instagram_business_account") if isinstance(r, dict) else None
                    if isinstance(box, dict) and str(box.get("id")) == self._uid():
                        self._dm_node = (str(r["id"]), str(r.get("access_token") or ""))
                        break
                else:
                    raise IgError("Для Директа нужна Страница Facebook, привязанная к аккаунту")
        return self._dm_node

    def dm_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
        """Последние переписки: ``id`` и сообщения от новых к старым.

        Сообщение: ``id``, ``at`` (ISO), ``from_id``, ``text``. Нужно право
        ``instagram_business_manage_messages`` (Instagram Login) или
        ``instagram_manage_messages`` (Facebook Login).
        """
        node, token = self._dm_route()
        params: dict[str, Any] = {
            "platform": "instagram",
            "limit": limit,
            "fields": "id,updated_time,messages.limit(5){id,created_time,from,message}",
        }
        if token:
            params["access_token"] = token
        data = self._get(f"{node}/conversations", **params)
        rows = data.get("data")
        out: list[dict[str, Any]] = []
        for conv in rows if isinstance(rows, list) else []:
            if not isinstance(conv, dict) or not conv.get("id"):
                continue
            box = conv.get("messages")
            raw = box.get("data") if isinstance(box, dict) else None
            msgs = []
            for m in raw if isinstance(raw, list) else []:
                sender = m.get("from") if isinstance(m, dict) else None
                if not isinstance(m, dict) or not m.get("id") or not isinstance(sender, dict):
                    continue
                msgs.append(
                    {
                        "id": str(m["id"]),
                        "at": str(m.get("created_time") or ""),
                        "from_id": str(sender.get("id") or ""),
                        "text": str(m.get("message") or ""),
                    }
                )
            msgs.sort(key=lambda x: x["at"], reverse=True)
            out.append({"id": str(conv["id"]), "messages": msgs})
        return out

    def send_dm(self, recipient_id: str, text: str) -> str:
        """Отвечает человеку в окне 24 часа. Тег HUMAN_AGENT не используется."""
        node, token = self._dm_route()
        body: dict[str, Any] = {"recipient": {"id": recipient_id}, "message": {"text": text}}
        if self.facebook:
            body["messaging_type"] = "RESPONSE"
        params = {"access_token": token} if token else None
        data = self._send("POST", self._url(f"{node}/messages"), json=body, params=params)
        return str(data.get("message_id") or data.get("id") or "")

    def hashtag_media(self, tag: str, kind: str = "top", limit: int = 25) -> list[dict[str, Any]]:
        """Медиа по хештегу (#171, ``ig_hashtag_search`` + ``top_media``/``recent_media``).

        Только ключ Facebook Login и одобренная Meta функция Instagram Public Content
        Access. Лимит API: 30 уникальных хештегов за 7 дней (обращение к медиа тоже
        считается). Возвращает ``id``, ``permalink``, ``caption``, ``timestamp``, ``likes``,
        ``comments``.
        """
        if not self.facebook:
            raise IgError("Поиск по хештегу работает только с ключом Facebook Login (EAA…)")
        if kind not in ("top", "recent") or not re.fullmatch(r"\w{1,100}", tag):
            raise IgError("Хештег: буквы и цифры без символа #", 100)
        found = self._get("ig_hashtag_search", user_id=self._uid(), q=tag)
        rows = found.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return []
        data = self._get(
            f"{rows[0]['id']}/{kind}_media",
            user_id=self._uid(),
            fields="id,permalink,caption,timestamp,like_count,comments_count,media_type",
            limit=limit,
        )
        media = data.get("data")
        out: list[dict[str, Any]] = []
        for r in media if isinstance(media, list) else []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            out.append(
                {
                    "id": str(r["id"]),
                    "permalink": str(r.get("permalink") or ""),
                    "caption": str(r.get("caption") or ""),
                    "timestamp": str(r.get("timestamp") or ""),
                    "likes": _int(r.get("like_count")),
                    "comments": _int(r.get("comments_count")),
                }
            )
        return out


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _metric(insights: Mapping[str, Any], name: str) -> int | None:
    """Значение метрики из ответа insights: ``values[0].value`` или ``total_value.value``."""
    rows = insights.get("data")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("name") != name:
            continue
        values = row.get("values")
        if isinstance(values, list) and values and isinstance(values[0], dict):
            return _int(values[0].get("value"))
        total = row.get("total_value")
        if isinstance(total, dict):
            return _int(total.get("value"))
    return None
