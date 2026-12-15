"""Уведомления владельцу в личный чат Telegram тем же ботом (#133).

Чат привязывается один раз: владелец пишет боту ``/start``, приложение показывает найденные
личные чаты, владелец выбирает свой (чужой ``/start`` сам по себе ничего не привязывает).
Пять событий с переключателями, по умолчанию включены. Сбой отправки никогда не ломает
публикацию и очередь: он только пишется в лог.
"""

from __future__ import annotations

from typing import Any

from reelsclipper import telegram
from reelsclipper.adapters.telegram import Channel, TelegramClient, TelegramError
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.secrets import mask
from reelsclipper.store import Store

EVENTS: dict[str, str] = {
    "published": "Reel опубликован",
    "publish_failed": "Ошибка публикации",
    "token": "Токен Instagram скоро истечёт или потерян",
    "job": "Нарезка готова или упала",
    "queue_empty": "Очередь публикаций опустела",
    "dm_human": "В Директе просят живого человека",
}
CHAT_KEY = "owner_tg_chat"
TITLE_KEY = "owner_tg_title"
TEST_TEXT = "ReelsClipper: уведомления подключены. Сюда будут приходить события приложения."


def _event_key(event: str) -> str:
    return f"owner_ev_{event}"


def state(store: Store) -> dict[str, Any]:
    """Привязка чата и переключатели событий для окна и CLI."""
    chat = store.pref_get(CHAT_KEY)
    prefs = store.prefs("owner_ev_")
    return {
        "linked": chat is not None,
        "chat_title": store.pref_get(TITLE_KEY),
        "events": [
            {"id": ev, "label": label, "enabled": prefs.get(_event_key(ev), "1") == "1"}
            for ev, label in EVENTS.items()
        ],
    }


def set_event(store: Store, event: str, enabled: bool) -> None:
    if event not in EVENTS:
        raise ValueError(f"Неизвестное событие {event}: можно {', '.join(EVENTS)}")
    store.pref_set(_event_key(event), "1" if enabled else "0")


def bind(store: Store, client: TelegramClient, chat: Channel) -> None:
    """Привязывает личный чат; сначала отправляет в него проверочное сообщение."""
    client.send_text(chat.chat_id, TEST_TEXT)
    store.pref_set(CHAT_KEY, chat.chat_id)
    store.pref_set(TITLE_KEY, chat.label)


def unbind(store: Store) -> None:
    store.pref_set(CHAT_KEY, None)
    store.pref_set(TITLE_KEY, None)


def send_test(store: Store, client: TelegramClient) -> None:
    chat = store.pref_get(CHAT_KEY)
    if chat is None:
        raise TelegramError("Чат владельца не привязан: reelsclipper tg notify bind", "chat")
    client.send_text(chat, TEST_TEXT)


def dispatch(
    store: Store,
    settings: Settings,
    event: str,
    text: str,
    *,
    log: JobLog | None = None,
) -> bool:
    """Отправляет событие владельцу, если чат привязан и событие включено. Не бросает."""
    try:
        chat = store.pref_get(CHAT_KEY)
        if chat is None or store.pref_get(_event_key(event)) == "0":
            return False
        client = telegram.make_client(settings)
        try:
            client.send_text(chat, mask(text))
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                close()
        return True
    except Exception as exc:  # уведомление вторично: публикация и очередь важнее
        if log is not None:
            log.warning("owner_notify.failed", kind=event, error=mask(str(exc)))
        return False
