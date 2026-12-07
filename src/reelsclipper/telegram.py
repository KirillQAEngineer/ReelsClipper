"""Привязка канала Telegram к аккаунту Instagram (фича 006, issue #109)."""

from __future__ import annotations

from reelsclipper.adapters.telegram import Channel, TelegramClient, TelegramError
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount
from reelsclipper.secrets import get_tg_token
from reelsclipper.store import Store

TEST_TEXT = "ReelsClipper: тестовое сообщение, канал подключён."


def make_client(settings: Settings) -> TelegramClient:
    """Клиент бота; нет токена: ``TelegramError`` с подсказкой. Тесты подменяют эту функцию."""
    token = get_tg_token(settings)
    if not token:
        raise TelegramError("Токен бота не задан: reelsclipper tg login", "auth")
    return TelegramClient(token)


def link(store: Store, client: TelegramClient, account: IgAccount, ref: str) -> Channel:
    """Привязывает канал (``@имя`` или id) к аккаунту после проверки прав бота."""
    assert account.id is not None
    channel = client.resolve(ref.strip())
    store.set_account_telegram(account.id, channel.chat_id, channel.label)
    return channel


def unlink(store: Store, account: IgAccount) -> bool:
    """Снимает привязку; ``False``, если её не было."""
    assert account.id is not None
    had = account.tg_chat_id is not None
    store.set_account_telegram(account.id, None)
    return had


def send_test(client: TelegramClient, account: IgAccount) -> None:
    if not account.tg_chat_id:
        raise TelegramError("У аккаунта нет канала: reelsclipper tg link", "chat")
    client.send_text(account.tg_chat_id, TEST_TEXT)
