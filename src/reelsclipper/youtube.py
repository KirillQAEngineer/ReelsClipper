"""Служебный слой YouTube Shorts: клиент аккаунта, привязка канала, повторная отправка (#143)."""

from __future__ import annotations

from reelsclipper.adapters.youtube import (
    PRIVACIES,
    Credentials,
    YouTubeClient,
    YouTubeError,
)
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, PublicationStatus, YtPost, YtStatus
from reelsclipper.secrets import (
    delete_yt_account_token,
    get_yt_account_token,
    get_yt_credentials,
)
from reelsclipper.store import Store, StoreError


def app_credentials(settings: Settings) -> tuple[str, str]:
    """Ключи приложения Google (client_id, client_secret); нет: ``YouTubeError``."""
    found = get_yt_credentials(settings)
    if found is None:
        raise YouTubeError("Ключи YouTube не заданы: reelsclipper yt login", "auth")
    return found[0], found[1]


def make_client(settings: Settings, account: IgAccount) -> YouTubeClient:
    """Клиент канала аккаунта; нет входа: ``YouTubeError``. Тесты подменяют эту функцию."""
    client_id, client_secret = app_credentials(settings)
    token = get_yt_account_token(settings, account.ig_user_id)
    if not token:
        raise YouTubeError(
            f"Для @{account.username} вход в YouTube не выполнен: reelsclipper yt login", "auth"
        )
    return YouTubeClient(Credentials(client_id, client_secret, token))


def unlink(store: Store, account: IgAccount) -> bool:
    """Снимает канал и токен аккаунта; ``False``, если привязки не было."""
    assert account.id is not None
    had = account.yt_channel_id is not None
    store.set_account_youtube(account.id, None)
    delete_yt_account_token(account.ig_user_id)
    return had


def set_privacy(store: Store, account: IgAccount, privacy: str) -> IgAccount:
    if privacy not in PRIVACIES:
        raise YouTubeError(f"Приватность: {', '.join(PRIVACIES)}", "other")
    if not account.yt_channel_id:
        raise YouTubeError("У аккаунта нет канала YouTube: reelsclipper yt login", "other")
    assert account.id is not None
    return store.set_account_youtube(
        account.id,
        account.yt_channel_id,
        account.yt_channel_title,
        account.yt_linked_at,
        privacy,
        account.yt_category,
    )


def prepare_send(store: Store, pub_id: int, *, again: bool = False) -> YtPost:
    """Ставит Reel в очередь отправки на канал: после сбоя, пропуска или вручную.

    Отправленный раньше Reel повторно уходит только с ``again`` (иначе на канале дубль).
    """
    from reelsclipper.publisher import account_of

    try:
        pub = store.get_publication(pub_id)
    except StoreError:
        raise YouTubeError(f"Нет публикации {pub_id}: reelsclipper queue", "other") from None
    if pub.status != PublicationStatus.PUBLISHED:
        raise YouTubeError("Reel ещё не опубликован в Instagram", "other")
    account = store.get_account(account_of(store)(pub.account_id))
    if account is None or not account.yt_channel_id:
        raise YouTubeError("У аккаунта нет канала YouTube: reelsclipper yt login", "other")
    post = store.get_yt_post(pub_id)
    if post is None:
        store.add_yt_post(pub_id, account.yt_channel_id)
        post = store.get_yt_post(pub_id)
        assert post is not None
        return post
    if post.status == YtStatus.SENT and not again:
        raise YouTubeError("Уже отправлен на канал; чтобы продублировать, добавь --again", "other")
    if post.status in (YtStatus.PENDING, YtStatus.SENDING) and not again:
        raise YouTubeError("Отправка уже в очереди или идёт", "other")
    return store.update_yt_post(
        post.id,
        status=YtStatus.PENDING,
        error=None,
        video_id=None if post.status != YtStatus.SENT else post.video_id,
        channel_id=account.yt_channel_id,
    )
