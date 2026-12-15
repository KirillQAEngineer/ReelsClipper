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
    re.compile(r"((?:refresh_token|client_secret|code_verifier)=)[^&\s\"'<>]+", re.IGNORECASE),
    re.compile(r"(\"(?:refresh_token|client_secret)\"\s*:\s*\")[^\"]+", re.IGNORECASE),
    re.compile(r"(/bot)\d{5,}:[A-Za-z0-9_\-]{20,}"),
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


def _key(ig_user_id: str | None) -> str:
    """Ключ токена в хранилище: свой у каждого аккаунта (фича 005, R7)."""
    return f"{ACCOUNT}:{ig_user_id}" if ig_user_id else ACCOUNT


def set_token(token: str, ig_user_id: str | None = None) -> bool:
    """Сохраняет токен в хранилище секретов; ``False``, если хранилища нет."""
    remember(token)
    if not can_store():
        return False
    try:
        _keyring().set_password(SERVICE, _key(ig_user_id), token)
    except Exception:
        return False
    return True


def _read(key: str) -> str | None:
    try:
        value: str | None = _keyring().get_password(SERVICE, key)
    except Exception:
        return None
    return value or None


def get_token(settings: Settings | None = None, ig_user_id: str | None = None) -> str | None:
    """Токен аккаунта из хранилища секретов.

    Без ``ig_user_id`` или если ключа аккаунта ещё нет: общий ключ фичи 002, затем
    настройка ``ig_access_token``. Общий ключ принадлежит основному аккаунту, поэтому для
    других аккаунтов его не читают (см. :func:`get_account_token`).
    """
    token = _read(_key(ig_user_id)) if ig_user_id else None
    if not token:
        token = _read(ACCOUNT)
    if not token and settings is not None and settings.ig_access_token is not None:
        token = settings.ig_access_token.get_secret_value() or None
    remember(token)
    return token


def get_account_token(settings: Settings | None, ig_user_id: str, is_default: bool) -> str | None:
    """Токен конкретного аккаунта; общий ключ 002 переносится основному аккаунту."""
    token = _read(_key(ig_user_id))
    if token:
        remember(token)
        return token
    if not is_default:
        return None
    return migrate_legacy_token(ig_user_id) or get_token(settings)


def migrate_legacy_token(ig_user_id: str) -> str | None:
    """Переносит общий ключ ``instagram`` под ключ аккаунта; старый удаляется после проверки."""
    legacy = _read(ACCOUNT)
    if not legacy:
        return None
    remember(legacy)
    if not set_token(legacy, ig_user_id) or _read(_key(ig_user_id)) != legacy:
        return legacy
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, ACCOUNT)
    return legacy


def delete_token(ig_user_id: str | None = None) -> None:
    for key in {_key(ig_user_id), ACCOUNT} if ig_user_id is None else {_key(ig_user_id)}:
        with contextlib.suppress(Exception):
            _keyring().delete_password(SERVICE, key)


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


# --- токен бота Telegram (фича 006, issue #109) -----------------------------------------

TG_ACCOUNT = "telegram"


def set_tg_token(token: str) -> bool:
    """Токен бота в хранилище секретов; ``False``, если хранилища нет (тогда ``.env``)."""
    remember(token)
    if not can_store():
        return False
    try:
        _keyring().set_password(SERVICE, TG_ACCOUNT, token)
    except Exception:
        return False
    return True


def get_tg_token(settings: Settings | None = None) -> str | None:
    token = _read(TG_ACCOUNT)
    if not token and settings is not None and settings.tg_bot_token is not None:
        token = settings.tg_bot_token.get_secret_value() or None
    remember(token)
    return token


def delete_tg_token() -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, TG_ACCOUNT)


# --- ключи и токен YouTube (#142, спека #140) -------------------------------------------

YT_ACCOUNT = "youtube"


def _yt_env(settings: Settings | None) -> tuple[str, str, str | None]:
    if settings is None:
        return "", "", None
    cid = settings.yt_client_id or ""
    secret = settings.yt_client_secret.get_secret_value() if settings.yt_client_secret else ""
    token = settings.yt_refresh_token.get_secret_value() if settings.yt_refresh_token else None
    return cid, secret, token or None


def set_yt_credentials(client_id: str, client_secret: str, refresh_token: str | None) -> bool:
    """Ключи приложения Google и токен обновления одной записью; ``False``, если хранилища нет."""
    import json

    for value in (client_id, client_secret, refresh_token):
        remember(value)
    if not can_store():
        return False
    blob = json.dumps(
        {"client_id": client_id, "client_secret": client_secret, "refresh_token": refresh_token}
    )
    try:
        _keyring().set_password(SERVICE, YT_ACCOUNT, blob)
    except Exception:
        return False
    return True


def get_yt_credentials(settings: Settings | None = None) -> tuple[str, str, str | None] | None:
    """(client_id, client_secret, refresh_token) из хранилища, иначе из ``.env``; нет = ``None``."""
    import json

    blob = _read(YT_ACCOUNT)
    if blob:
        try:
            data = json.loads(blob)
            found = (
                str(data["client_id"]),
                str(data["client_secret"]),
                data.get("refresh_token") or None,
            )
        except (ValueError, KeyError, TypeError):
            found = None
        if found:
            for value in found:
                remember(value)
            return found
    cid, secret, token = _yt_env(settings)
    if cid and secret:
        for value in (cid, secret, token):
            remember(value)
        return cid, secret, token
    return None


def delete_yt_credentials() -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, YT_ACCOUNT)


def set_yt_account_token(ig_user_id: str, token: str) -> bool:
    """Токен обновления канала YouTube одного аккаунта Instagram; ``False``: нет хранилища."""
    remember(token)
    if not can_store():
        return False
    try:
        _keyring().set_password(SERVICE, f"{YT_ACCOUNT}:{ig_user_id}", token)
    except Exception:
        return False
    return True


def get_yt_account_token(settings: Settings | None, ig_user_id: str) -> str | None:
    """Токен канала аккаунта; без своего берётся общий (``.env`` или запись ``youtube``)."""
    token = _read(f"{YT_ACCOUNT}:{ig_user_id}")
    if not token:
        found = get_yt_credentials(settings)
        token = found[2] if found else None
    remember(token)
    return token


def delete_yt_account_token(ig_user_id: str) -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, f"{YT_ACCOUNT}:{ig_user_id}")


# --- ключи и токен TikTok (#164, спека #162) --------------------------------------------

TT_ACCOUNT = "tiktok"


def _tt_env(settings: Settings | None) -> tuple[str, str, str | None]:
    if settings is None:
        return "", "", None
    key = settings.tt_client_key or ""
    secret = settings.tt_client_secret.get_secret_value() if settings.tt_client_secret else ""
    token = settings.tt_refresh_token.get_secret_value() if settings.tt_refresh_token else None
    return key, secret, token or None


def set_tt_credentials(client_key: str, client_secret: str) -> bool:
    """Ключи приложения TikTok одной записью; ``False``, если хранилища нет."""
    import json

    for value in (client_key, client_secret):
        remember(value)
    if not can_store():
        return False
    blob = json.dumps({"client_key": client_key, "client_secret": client_secret})
    try:
        _keyring().set_password(SERVICE, TT_ACCOUNT, blob)
    except Exception:
        return False
    return True


def get_tt_credentials(settings: Settings | None = None) -> tuple[str, str, str | None] | None:
    """(client_key, client_secret, общий токен из .env) из хранилища, иначе из ``.env``."""
    import json

    blob = _read(TT_ACCOUNT)
    if blob:
        try:
            data = json.loads(blob)
            found = (str(data["client_key"]), str(data["client_secret"]), None)
        except (ValueError, KeyError, TypeError):
            found = None
        if found:
            for value in found:
                remember(value)
            return found
    key, secret, token = _tt_env(settings)
    if key and secret:
        for value in (key, secret, token):
            remember(value)
        return key, secret, token
    return None


def delete_tt_credentials() -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, TT_ACCOUNT)


def set_tt_account_token(ig_user_id: str, token: str) -> bool:
    """Токен обновления TikTok одного аккаунта Instagram; ``False``: нет хранилища."""
    remember(token)
    if not can_store():
        return False
    try:
        _keyring().set_password(SERVICE, f"{TT_ACCOUNT}:{ig_user_id}", token)
    except Exception:
        return False
    return True


def get_tt_account_token(settings: Settings | None, ig_user_id: str) -> str | None:
    """Токен аккаунта; без своего берётся общий из ``.env``."""
    token = _read(f"{TT_ACCOUNT}:{ig_user_id}")
    if not token:
        found = get_tt_credentials(settings)
        token = found[2] if found else None
    remember(token)
    return token


def delete_tt_account_token(ig_user_id: str) -> None:
    with contextlib.suppress(Exception):
        _keyring().delete_password(SERVICE, f"{TT_ACCOUNT}:{ig_user_id}")
