"""Служебный слой YouTube Shorts: клиент по сохранённым ключам (#142, спека #140)."""

from __future__ import annotations

from reelsclipper.adapters.youtube import Credentials, YouTubeClient, YouTubeError
from reelsclipper.config import Settings
from reelsclipper.secrets import get_yt_credentials


def credentials(settings: Settings) -> Credentials:
    """Ключи и токен владельца; нет ключей: ``YouTubeError`` с подсказкой."""
    found = get_yt_credentials(settings)
    if found is None:
        raise YouTubeError("Ключи YouTube не заданы: reelsclipper yt login", "auth")
    client_id, client_secret, refresh_token = found
    return Credentials(client_id, client_secret, refresh_token)


def make_client(settings: Settings) -> YouTubeClient:
    """Клиент YouTube; нет входа: ``YouTubeError``. Тесты подменяют эту функцию."""
    return YouTubeClient(credentials(settings))
