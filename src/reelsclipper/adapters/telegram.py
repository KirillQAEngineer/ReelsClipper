"""Клиент Telegram Bot API: проверка бота, каналы, отправка (фича 006, issue #109).

Единственное сетевое обращение фичи: ``api.telegram.org``, только с токеном бота владельца.
Токен сидит в адресе запроса, поэтому тексты ошибок строятся без адреса и дополнительно
проходят через ``secrets.mask``.
"""

from __future__ import annotations

import re
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from reelsclipper.secrets import mask, remember

API = "https://api.telegram.org"
TIMEOUT_S = 30.0
ADMIN_STATUSES = frozenset({"administrator", "creator"})
TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_\-]{20,}$")
VIDEO_MAX_BYTES = 50 * 1024 * 1024  # лимит Bot API на загрузку файла
VIDEO_TARGET_BYTES = 48 * 1024 * 1024  # цель сжатия: запас до лимита
PHOTO_MAX_BYTES = 10 * 1024 * 1024
CAPTION_MAX = 1024  # лимит подписи к видео и фото
THUMB_MAX_BYTES = 200 * 1024  # больше Telegram обложку игнорирует
TEXT_MAX = 4096  # лимит sendMessage; подпись видео короче (1024), её проверяет отправка Reel


class TelegramError(RuntimeError):
    """Ошибка Telegram одной фразой; ``kind``: auth, chat, rights, net, limit, size, other."""

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(mask(" ".join(message.split())))
        self.kind = kind


@dataclass(frozen=True)
class Channel:
    chat_id: str
    title: str
    username: str | None = None

    @property
    def label(self) -> str:
        return f"{self.title} (@{self.username})" if self.username else self.title


@dataclass(frozen=True)
class BotInfo:
    bot_id: int
    username: str


def _channel(chat: dict[str, Any]) -> Channel:
    return Channel(
        chat_id=str(chat["id"]),
        title=str(chat.get("title") or chat.get("username") or chat["id"]),
        username=chat.get("username"),
    )


class TelegramClient:
    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = TIMEOUT_S,
    ) -> None:
        token = token.strip()
        remember(token)
        if not TOKEN_RE.match(token):
            raise TelegramError(
                "Токен бота выглядит неверно: он вида 123456:ABC… от @BotFather", "auth"
            )
        self._token = token
        self._http = httpx.Client(transport=transport, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> TelegramClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def call(self, method: str, *, files: dict[str, Path] | None = None, **params: Any) -> Any:
        url = f"{API}/bot{self._token}/{method}"
        try:
            if files:
                with ExitStack() as stack:
                    opened = {
                        k: (v.name, stack.enter_context(v.open("rb"))) for k, v in files.items()
                    }
                    resp = self._http.post(
                        url, data={k: str(v) for k, v in params.items()}, files=opened
                    )
            else:
                resp = self._http.post(url, json=params)
        except Exception as exc:  # адрес с токеном не должен попасть в трейсбек
            raise TelegramError(
                f"Telegram недоступен ({type(exc).__name__}): проверь интернет", "net"
            ) from None
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if isinstance(data, dict) and data.get("ok"):
            return data.get("result")
        description = str(data.get("description", "")) if isinstance(data, dict) else ""
        low = description.lower()
        if resp.status_code in (401, 404):
            raise TelegramError("Токен бота не подошёл: проверь его у @BotFather", "auth")
        if resp.status_code == 409:
            raise TelegramError(
                "У бота настроен webhook, список каналов недоступен: укажи канал через tg link",
                "chat",
            )
        if resp.status_code == 429:
            wait = (
                (data.get("parameters") or {}).get("retry_after")
                if isinstance(data, dict)
                else None
            )
            raise TelegramError(f"Telegram просит подождать {wait or 'немного'} с", "limit")
        if "chat not found" in low or "channel_invalid" in low:
            raise TelegramError("Канал не найден: проверь @имя или id и что бот добавлен", "chat")
        if resp.status_code == 403 or "not enough rights" in low or "need administrator" in low:
            raise TelegramError("У бота нет доступа к каналу: сделай его админом", "rights")
        if "file is too big" in low or resp.status_code == 413:
            raise TelegramError("Файл больше лимита Telegram 50 МБ", "size")
        raise TelegramError(f"Telegram ответил ошибкой: {description or resp.status_code}")

    def me(self) -> BotInfo:
        info = self.call("getMe")
        if not isinstance(info, dict) or "id" not in info:
            raise TelegramError("Telegram вернул непонятный ответ")
        return BotInfo(bot_id=int(info["id"]), username=str(info.get("username") or ""))

    def channels(self) -> list[Channel]:
        """Каналы, где бота недавно назначили админом (Telegram хранит такие события 24 часа)."""
        updates = self.call("getUpdates", allowed_updates=["my_chat_member"], timeout=0) or []
        state: dict[str, Channel | None] = {}
        for upd in updates:
            event = upd.get("my_chat_member") if isinstance(upd, dict) else None
            if not event or event.get("chat", {}).get("type") != "channel":
                continue
            new = event.get("new_chat_member", {})
            chat = _channel(event["chat"])
            ok = new.get("status") == "creator" or (
                new.get("status") == "administrator" and new.get("can_post_messages", True)
            )
            state[chat.chat_id] = chat if ok else None
        return [c for c in state.values() if c is not None]

    def private_chats(self) -> list[Channel]:
        """Личные чаты, где боту писали за последние 24 часа (для привязки владельца)."""
        updates = self.call("getUpdates", allowed_updates=["message"], timeout=0) or []
        found: dict[str, Channel] = {}
        for upd in updates:
            msg = upd.get("message") if isinstance(upd, dict) else None
            chat = msg.get("chat") if isinstance(msg, dict) else None
            if not isinstance(msg, dict) or not isinstance(chat, dict):
                continue
            if chat.get("type") != "private":
                continue
            if not str(msg.get("text") or "").startswith("/start"):
                continue
            name = " ".join(str(chat.get(k)) for k in ("first_name", "last_name") if chat.get(k))
            found[str(chat["id"])] = Channel(
                chat_id=str(chat["id"]),
                title=name or str(chat.get("username") or chat["id"]),
                username=chat.get("username"),
            )
        return list(found.values())

    def resolve(self, ref: str) -> Channel:
        """Канал по @имени или id; проверяет, что бот админ с правом публикации."""
        chat = self.call("getChat", chat_id=ref)
        if not isinstance(chat, dict) or chat.get("type") != "channel":
            raise TelegramError("Это не канал: нужен канал Telegram", "chat")
        bot = self.me()
        member = self.call("getChatMember", chat_id=chat["id"], user_id=bot.bot_id)
        status = member.get("status") if isinstance(member, dict) else None
        if status not in ADMIN_STATUSES:
            raise TelegramError("Бот не админ канала: добавь его администратором", "rights")
        if status == "administrator" and not member.get("can_post_messages", False):
            raise TelegramError("У бота нет права публиковать сообщения в канале", "rights")
        return _channel(chat)

    def send_text(self, chat_id: str, text: str) -> int:
        if len(text) > TEXT_MAX:
            raise TelegramError(f"Текст {len(text)} символов, лимит Telegram {TEXT_MAX}", "size")
        msg = self.call("sendMessage", chat_id=chat_id, text=text)
        return int(msg["message_id"]) if isinstance(msg, dict) and "message_id" in msg else 0

    def send_video(self, chat_id: str, video: Path, caption: str, thumb: Path | None = None) -> int:
        """Reel в канал. Лимиты проверяются до загрузки: файл до 50 МБ, подпись до 1024."""
        size = video.stat().st_size
        if size > VIDEO_MAX_BYTES:
            raise TelegramError(
                f"Файл {size / 1e6:.0f} МБ, лимит Telegram {VIDEO_MAX_BYTES // 2**20} МБ", "size"
            )
        if len(caption) > CAPTION_MAX:
            raise TelegramError(f"Подпись {len(caption)} символов, лимит {CAPTION_MAX}", "size")
        files = {"video": video}
        if thumb is not None and thumb.exists() and thumb.stat().st_size <= THUMB_MAX_BYTES:
            files["thumbnail"] = thumb
        msg = self.call(
            "sendVideo", files=files, chat_id=chat_id, caption=caption, supports_streaming="true"
        )
        return int(msg["message_id"]) if isinstance(msg, dict) and "message_id" in msg else 0

    def send_photo(self, chat_id: str, photo: Path, caption: str) -> int:
        """Обложка с описанием и ссылкой, если видео не помещается в лимит."""
        if photo.stat().st_size > PHOTO_MAX_BYTES:
            raise TelegramError("Обложка больше 10 МБ", "size")
        if len(caption) > CAPTION_MAX:
            raise TelegramError(f"Подпись {len(caption)} символов, лимит {CAPTION_MAX}", "size")
        msg = self.call("sendPhoto", files={"photo": photo}, chat_id=chat_id, caption=caption)
        return int(msg["message_id"]) if isinstance(msg, dict) and "message_id" in msg else 0
