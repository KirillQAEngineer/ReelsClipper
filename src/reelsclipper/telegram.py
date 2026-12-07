"""Привязка канала Telegram к аккаунту Instagram (фича 006, issue #109)."""

from __future__ import annotations

from reelsclipper.adapters.telegram import Channel, TelegramClient, TelegramError
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, TgPost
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


def prepare_send(store: Store, pub_id: int, *, again: bool = False) -> TgPost:
    """Ставит Reel в очередь отправки в канал аккаунта: после сбоя, прерывания или вручную.

    Отправленный раньше Reel повторно уходит только с ``again`` (иначе в канале дубль).
    """
    from reelsclipper.models import PublicationStatus, TgStatus
    from reelsclipper.publisher import account_of
    from reelsclipper.store import StoreError

    try:
        pub = store.get_publication(pub_id)
    except StoreError:
        raise TelegramError(f"Нет публикации {pub_id}: reelsclipper queue", "chat") from None
    if pub.status != PublicationStatus.PUBLISHED:
        raise TelegramError("Reel ещё не опубликован в Instagram", "chat")
    owner = account_of(store)(pub.account_id)
    account = store.get_account(owner)
    if account is None or not account.tg_chat_id:
        raise TelegramError("У аккаунта нет канала: reelsclipper tg link", "chat")
    post = store.get_tg_post(pub_id)
    if post is None:
        store.add_tg_post(pub_id, account.tg_chat_id)
        post = store.get_tg_post(pub_id)
        assert post is not None
        return post
    if post.status == TgStatus.SENT and not again:
        raise TelegramError("Уже отправлен в канал; чтобы продублировать, добавь --again", "chat")
    if post.status in (TgStatus.PENDING, TgStatus.SENDING) and not again:
        raise TelegramError("Отправка уже в очереди или идёт", "chat")
    return store.update_tg_post(
        post.id,
        status=TgStatus.PENDING,
        error=None,
        message_id=None,
        chat_id=account.tg_chat_id,
    )
