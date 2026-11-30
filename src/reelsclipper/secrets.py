"""Токен Instagram: системное хранилище секретов и маскирование (research.md R11, FR-012).

Токен лежит в Keychain / Credential Manager / Secret Service через ``keyring``. Если
хранилища нет (Linux без рабочего стола), токен берётся из ``REELSCLIPPER_IG_ACCESS_TOKEN``
в ``.env``. В базу, логи, отчёты и уведомления токен не пишется: ``mask`` убирает его из
любого текста, а ``JsonLinesFormatter`` пропускает через неё каждую строку лога.
"""

from __future__ import annotations

import contextlib
import re
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from reelsclipper.config import Settings

SERVICE = "reelsclipper"
ACCOUNT = "instagram"
MASK = "***"

_PATTERNS = (
    re.compile(r"((?:access|input)_token=)[^&\s\"'<>]+", re.IGNORECASE),
    re.compile(r"(\"access_token\"\s*:\s*\")[^\"]+", re.IGNORECASE),
    re.compile(r"((?:OAuth|Bearer)\s+)[A-Za-z0-9._\-|]{8,}"),
    re.compile(r"(api_key=)[^&\s\"'<>]+", re.IGNORECASE),
)
_known: set[str] = set()


def remember(token: str | None) -> None:
    """Запоминает значение токена, чтобы вырезать его из текста дословно."""
    if token and len(token) >= 8:
        _known.add(token)


def mask(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + MASK, text)
    for token in _known:
        text = text.replace(token, MASK)
    return text


def _keyring() -> ModuleType:
    import keyring

    return keyring


def can_store() -> bool:
    """Есть ли рабочее системное хранилище секретов."""
    try:
        backend = _keyring().get_keyring()
    except Exception:
        return False
    priority = getattr(backend, "priority", 0)
    try:
        return float(priority) > 0
    except (TypeError, ValueError):
        return False


def set_token(token: str) -> bool:
    """Сохраняет токен в хранилище секретов; ``False``, если хранилища нет."""
    remember(token)
    if not can_store():
        return False
    try:
        _keyring().set_password(SERVICE, ACCOUNT, token)
    except Exception:
        return False
    return True


def get_token(settings: Settings | None = None) -> str | None:
    """Токен из хранилища секретов, иначе из настройки ``ig_access_token``."""
    token: str | None = None
    try:
        token = _keyring().get_password(SERVICE, ACCOUNT)
    except Exception:
        token = None
    if not token and settings is not None and settings.ig_access_token is not None:
        token = settings.ig_access_token.get_secret_value() or None
    remember(token)
    return token


def delete_token() -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, ACCOUNT)


# --- ключ TMDB (фича 004, research.md R12) --------------------------------------------

TMDB_ACCOUNT = "tmdb"


def set_tmdb_key(key: str) -> bool:
    """Ключ TMDB в хранилище секретов; ``False``, если хранилища нет (тогда ``.env``)."""
    remember(key)
    if not can_store():
        return False
    try:
        _keyring().set_password(SERVICE, TMDB_ACCOUNT, key)
    except Exception:
        return False
    return True


def get_tmdb_key(settings: Settings | None = None) -> str | None:
    key: str | None = None
    try:
        key = _keyring().get_password(SERVICE, TMDB_ACCOUNT)
    except Exception:
        key = None
    if not key and settings is not None and settings.tmdb_token is not None:
        key = settings.tmdb_token.get_secret_value() or None
    remember(key)
    return key


def delete_tmdb_key() -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, TMDB_ACCOUNT)
