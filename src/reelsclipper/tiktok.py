"""Служебный слой TikTok: клиент аккаунта, привязка, режим, повторная отправка (#164)."""

from __future__ import annotations

from reelsclipper.adapters.tiktok import MODES, PRIVACIES, Credentials, TikTokClient, TikTokError
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, PublicationStatus, TtPost, TtStatus
from reelsclipper.secrets import (
    can_store,
    delete_tt_account_token,
    get_tt_account_token,
    get_tt_credentials,
    set_tt_account_token,
)
from reelsclipper.store import Store, StoreError


def app_credentials(settings: Settings) -> tuple[str, str]:
    """Ключи приложения TikTok (client_key, client_secret); нет: ``TikTokError``."""
    found = get_tt_credentials(settings)
    if found is None:
        raise TikTokError("Ключи TikTok не заданы: reelsclipper tt login", "auth")
    return found[0], found[1]


def make_client(settings: Settings, account: IgAccount) -> TikTokClient:
    """Клиент аккаунта TikTok; нет входа: ``TikTokError``. Тесты подменяют эту функцию.

    Новый токен обновления (TikTok меняет его при каждом обновлении доступа) сразу
    записывается в хранилище, иначе следующий вход пришлось бы делать заново.
    """
    key, secret = app_credentials(settings)
    if not can_store():
        raise TikTokError(
            "TikTok меняет токен обновления при каждом входе в доступ, поэтому нужна Связка "
            "ключей (Keychain): без неё токен потеряется",
            "auth",
        )
    token = get_tt_account_token(settings, account.ig_user_id)
    if not token:
        raise TikTokError(
            f"Для @{account.username} вход в TikTok не выполнен: reelsclipper tt login", "auth"
        )

    def save(new: str) -> None:
        if not set_tt_account_token(account.ig_user_id, new):
            raise TikTokError(
                "TikTok выдал новый токен, а системного хранилища нет: он не сохранён, "
                "войди заново (tt login) и используй Keychain",
                "auth",
            )

    return TikTokClient(Credentials(key, secret, token), on_refresh=save)


def unlink(store: Store, account: IgAccount) -> bool:
    """Снимает аккаунт TikTok и токен; ``False``, если привязки не было."""
    assert account.id is not None
    had = account.tt_open_id is not None
    store.set_account_tiktok(account.id, None)
    delete_tt_account_token(account.ig_user_id)
    return had


def _linked(account: IgAccount) -> tuple[int, str]:
    if not account.tt_open_id or account.id is None:
        raise TikTokError("У аккаунта нет TikTok: reelsclipper tt login", "other")
    return account.id, account.tt_open_id


def set_mode(
    store: Store, account: IgAccount, mode: str | None = None, privacy: str | None = None
) -> IgAccount:
    """Меняет режим (draft/direct) и приватность прямой публикации."""
    mode = mode or account.tt_mode
    privacy = privacy or account.tt_privacy
    if mode not in MODES:
        raise TikTokError(f"Режим: {', '.join(MODES)}", "other")
    if privacy not in PRIVACIES:
        raise TikTokError(f"Приватность: {', '.join(PRIVACIES)}", "other")
    account_id, open_id = _linked(account)
    return store.set_account_tiktok(
        account_id, open_id, account.tt_display_name, account.tt_linked_at, mode, privacy
    )


def prepare_send(store: Store, pub_id: int, *, again: bool = False) -> TtPost:
    """Ставит Reel в очередь отправки в TikTok: после сбоя, пропуска или вручную.

    Отправленный раньше Reel повторно уходит только с ``again`` (иначе в TikTok дубль).
    """
    from reelsclipper.publisher import account_of

    try:
        pub = store.get_publication(pub_id)
    except StoreError:
        raise TikTokError(f"Нет публикации {pub_id}: reelsclipper queue", "other") from None
    if pub.status != PublicationStatus.PUBLISHED:
        raise TikTokError("Reel ещё не опубликован в Instagram", "other")
    account = store.get_account(account_of(store)(pub.account_id))
    if account is None or not account.tt_open_id:
        raise TikTokError("У аккаунта нет TikTok: reelsclipper tt login", "other")
    post = store.get_tt_post(pub_id)
    if post is None:
        store.add_tt_post(pub_id, account.tt_open_id, account.tt_mode)
        post = store.get_tt_post(pub_id)
        assert post is not None
        return post
    if post.status == TtStatus.SENT and not again:
        raise TikTokError("Уже отправлен в TikTok; чтобы продублировать, добавь --again", "other")
    if post.status in (TtStatus.PENDING, TtStatus.SENDING) and not again:
        raise TikTokError("Отправка уже в очереди или идёт", "other")
    return store.update_tt_post(
        post.id,
        status=TtStatus.PENDING,
        error=None,
        publish_id=None,
        open_id=account.tt_open_id,
        mode=account.tt_mode,
    )
