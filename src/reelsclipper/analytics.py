"""Раздел «Аналитика» (#115): каналы аккаунта и карусель залетевших роликов.

У каждого аккаунта свой список каналов (@username, вводит владелец вручную: список подписок
Instagram API не отдаёт). Ролики канала берутся через Business Discovery (только ключ
Facebook Login, только Business/Creator-каналы) и сохраняются в базе. Данные старше суток
обновляются при открытии раздела, остальные только по кнопке «Обновить».

Залетевший ролик: видео или Reel, у которого лайков не меньше ``VIRAL_FACTOR`` медиан лайков
последних ``MEDIAN_OF`` видео канала. В карусели ``TOP`` лучших по всем каналам аккаунта.
"""

from __future__ import annotations

import re
import statistics
from datetime import datetime, timedelta
from typing import Any

from reelsclipper.adapters.instagram import is_facebook_token
from reelsclipper.config import Settings
from reelsclipper.core.publish_state import error_phrase
from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError
from reelsclipper.models import IgAccountStatus
from reelsclipper.services import ClientFactory, ServiceError, account_token
from reelsclipper.store import AccountNotFound, ChannelNotFound, Store

TTL = timedelta(hours=24)
VIRAL_FACTOR = 2
MEDIAN_OF = 25
TOP = 10
FETCH = 50  # медиа за один запрос: из них берутся первые MEDIAN_OF видео
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
NEED_FACEBOOK = (
    "Аналитика каналов работает только с ключом Facebook Login (EAA…). "
    "Ключ Instagram Login (IGAA…) чужие каналы не отдаёт."
)


def normalize(username: str) -> str:
    name = username.strip().lstrip("@").strip().lower()
    if not USERNAME_RE.match(name):
        raise ServiceError(
            "Имя канала: буквы, цифры, точка и подчёркивание, до 30 символов", 2, "username"
        )
    return name


def add_channel(store: Store, account_id: int, username: str) -> dict[str, Any]:
    if store.get_account(account_id) is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    name = normalize(username)
    store.add_channel(account_id, name)
    return next(c for c in store.list_channels(account_id) if c["username"] == name)


def remove_channel(store: Store, channel_id: int) -> None:
    store.delete_channel(channel_id)


def _is_viral(likes: int | None, median: float) -> bool:
    return likes is not None and median > 0 and likes >= VIRAL_FACTOR * median


# Коды Graph API «не найден» и «не профессиональный аккаунт»: канал недоступен для Discovery.
UNAVAILABLE_CODES = frozenset({100, 110})


def _refresh_channel(
    store: Store, client: Any, channel: dict[str, Any], now: datetime
) -> str | None:
    """Обновляет один канал. Возвращает причину сбоя, который оставил прежние данные.

    Ключ и дневная квота (``IgAuthError``, ``IgQuotaError``) обрывают весь проход.
    """
    try:
        media = client.business_discovery(channel["username"], FETCH)
    except (IgAuthError, IgQuotaError):
        raise
    except IgTransientError as exc:
        reason = error_phrase(exc)
        store.save_channel(channel["id"], "error", reason, None, now)
        return f"@{channel['username']}: {reason}"
    except IgError as exc:
        if exc.code not in UNAVAILABLE_CODES and exc.code is not None:
            reason = error_phrase(exc)
            store.save_channel(channel["id"], "error", reason, None, now)
            return f"@{channel['username']}: {reason}"
        # Не найден, не Business/Creator или возрастное ограничение.
        store.save_channel(channel["id"], "unavailable", error_phrase(exc), [], now)
        return None
    videos = [m for m in media if m["video"]][:MEDIAN_OF]
    store.save_channel(channel["id"], "ok", None, videos, now)
    return None


def view(
    store: Store,
    settings: Settings,
    client_factory: ClientFactory,
    account_id: int,
    now: datetime,
    refresh: bool = False,
) -> dict[str, Any]:
    """Каналы и карусель аккаунта; устаревшие каналы обновляются перед ответом."""
    account = store.get_account(account_id)
    if account is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    token = account_token(settings, account)
    usable = (
        bool(token) and account.status == IgAccountStatus.ACTIVE and account.token_expires_at > now
    )
    discovery = bool(token) and is_facebook_token(token or "")
    problem: str | None = None
    channels = store.list_channels(account_id)

    stale = [
        c for c in channels if refresh or c["updated_at"] is None or now - c["updated_at"] >= TTL
    ]
    if stale:
        if not usable:
            problem = "Доступа нет: войди в аккаунт заново"
        elif not discovery:
            problem = NEED_FACEBOOK
        else:
            client = client_factory(settings, token, account.ig_user_id)
            failed: list[str] = []
            try:
                for c in stale:
                    reason = _refresh_channel(store, client, c, now)
                    if reason:
                        failed.append(reason)
            except IgError as exc:
                problem = f"Не обновилось: {error_phrase(exc)}"
            else:
                if failed:
                    problem = "Не обновилось: " + "; ".join(failed[:3])
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            channels = store.list_channels(account_id)

    viral: list[dict[str, Any]] = []
    out_channels = []
    for c in channels:
        media = store.channel_media(c["id"])
        likes = [m["likes"] for m in media if m["likes"] is not None]
        median = float(statistics.median(likes)) if likes else 0.0
        for m in media:
            if _is_viral(m["likes"], median):
                viral.append(
                    {
                        "channel": c["username"],
                        "media_id": m["media_id"],
                        "permalink": m["permalink"],
                        "thumb": m["thumb"],
                        "caption": m["caption"][:140],
                        "posted_at": m["posted_at"],
                        "likes": m["likes"],
                        "comments": m["comments"],
                        "views": m["views"],
                        "times": round(m["likes"] / median, 1),
                    }
                )
        out_channels.append({**c, "videos": len(media), "median": median})
    viral.sort(key=lambda m: m["likes"], reverse=True)
    updated = [c["updated_at"] for c in channels if c["updated_at"]]
    return {
        "account_id": account_id,
        "discovery": discovery,
        "problem": problem,
        "channels": out_channels,
        "viral": viral[:TOP],
        "updated_at": min(updated) if updated else None,
        "rule": (
            f"лайков не меньше чем в {VIRAL_FACTOR} раза больше медианы "
            f"последних {MEDIAN_OF} видео канала"
        ),
    }


__all__ = ["ChannelNotFound", "add_channel", "normalize", "remove_channel", "view"]
