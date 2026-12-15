"""Хештеги (#171, B4): рейтинг из залетевших роликов каналов и поиск по хештегу.

Рейтинг строится из подписей роликов каналов «Аналитики» без новых прав. Поиск идёт
через официальный ``ig_hashtag_search`` (ключ Facebook Login и одобренная Meta функция
Instagram Public Content Access). Лимит API: 30 уникальных хештегов за 7 дней на аккаунт;
журнал ``hashtag_queries`` предупреждает до запроса. Ротация хештегов в описании уже есть
через спинтакс (A1), кнопка «Скопировать отмеченные» отдаёт готовую строку.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from reelsclipper.adapters.instagram import is_facebook_token
from reelsclipper.analytics import _is_viral
from reelsclipper.config import Settings
from reelsclipper.core.publish_state import error_phrase
from reelsclipper.errors import IgError
from reelsclipper.models import IgAccountStatus
from reelsclipper.services import ClientFactory, ServiceError, account_token
from reelsclipper.store import AccountNotFound, Store

WINDOW = timedelta(days=7)
LIMIT = 30
TOP = 30
HASHTAG_RE = re.compile(r"#(\w+)")
TAG_RE = re.compile(r"^\w{2,100}$")
NEED_KEY = (
    "Поиск по хештегу работает только с ключом Facebook Login (EAA…). "
    "Ключ Instagram Login (IGAA…) его не поддерживает."
)
NEED_ACCESS = (
    "Instagram не пускает к поиску по хештегу: в приложении Meta нужна функция "
    "Instagram Public Content Access (после проверки Meta). Рейтинг из твоих каналов "
    "работает и без неё."
)


def extract(caption: str) -> list[str]:
    """Хештеги подписи в нижнем регистре без повторов; цифры без букв не хештег."""
    seen: dict[str, None] = {}
    for tag in HASHTAG_RE.findall(caption or ""):
        low = tag.lower()
        if len(low) >= 2 and not low.isdigit():
            seen.setdefault(low, None)
    return list(seen)


def normalize(tag: str) -> str:
    low = tag.strip().lstrip("#").strip().lower()
    if not TAG_RE.match(low) or low.isdigit():
        raise ServiceError("Хештег: буквы и цифры без пробелов, от 2 знаков", 2, "tag")
    return low


def quota(store: Store, account_id: int, now: datetime) -> dict[str, Any]:
    recent = store.hashtag_recent(account_id, now - WINDOW)
    return {
        "used": len(recent),
        "total": LIMIT,
        "tags": sorted(recent),
        "free_at": min(recent.values()) + WINDOW if len(recent) >= LIMIT else None,
    }


def ranking(store: Store, account_id: int) -> list[dict[str, Any]]:
    """Хештеги из подписей роликов каналов аккаунта: сначала те, что у залетевших."""
    if store.get_account(account_id) is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    posts: Counter[str] = Counter()
    viral: Counter[str] = Counter()
    likes: Counter[str] = Counter()
    for channel in store.list_channels(account_id):
        media = store.channel_media(channel["id"])
        counts = [m["likes"] for m in media if m["likes"] is not None]
        median = float(statistics.median(counts)) if counts else 0.0
        for m in media:
            for tag in extract(m["caption"]):
                posts[tag] += 1
                likes[tag] += m["likes"] or 0
                if _is_viral(m["likes"], median):
                    viral[tag] += 1
    order = sorted(posts, key=lambda t: (viral[t], likes[t], posts[t], t), reverse=True)
    return [
        {"tag": t, "posts": posts[t], "viral": viral[t], "likes": likes[t]} for t in order[:TOP]
    ]


def search(
    store: Store,
    settings: Settings,
    client_factory: ClientFactory,
    account_id: int,
    tag: str,
    now: datetime,
    kind: str = "top",
) -> dict[str, Any]:
    """Топ или свежие медиа по хештегу и хештеги, которые идут рядом с ним."""
    account = store.get_account(account_id)
    if account is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    name = normalize(tag)
    token = account_token(settings, account)
    if not token or account.status != IgAccountStatus.ACTIVE or account.token_expires_at <= now:
        raise ServiceError("Доступа нет: войди в аккаунт заново", 5)
    if not is_facebook_token(token):
        raise ServiceError(NEED_KEY, 5)
    recent = store.hashtag_recent(account_id, now - WINDOW)
    if name not in recent and len(recent) >= LIMIT:
        free = min(recent.values()) + WINDOW
        raise ServiceError(
            f"Лимит Instagram: {LIMIT} разных хештегов за 7 дней. "
            f"Освободится {free:%d.%m %H:%M} UTC; уже искавшиеся хештеги доступны.",
            5,
        )
    client = client_factory(settings, token, account.ig_user_id)
    try:
        media = client.hashtag_media(name, "recent" if kind == "recent" else "top")
    except IgError as exc:
        if exc.code in (10, 200):
            raise ServiceError(NEED_ACCESS, 5) from None
        if exc.code in (4, 17, 613):
            raise ServiceError("Instagram просит подождать: слишком много запросов", 5) from None
        # Хештег мог уже засчитаться у Meta (поиск прошёл, медиа нет): считаем его занятым.
        if exc.code != 100:
            store.hashtag_add(account_id, name, now)
        raise ServiceError(f"Поиск не удался: {error_phrase(exc)}", 5) from None
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    store.hashtag_add(account_id, name, now)
    near: Counter[str] = Counter()
    for m in media:
        near.update(t for t in extract(m["caption"]) if t != name)
    return {
        "tag": name,
        "kind": "recent" if kind == "recent" else "top",
        "media": [{**m, "caption": m["caption"][:140]} for m in media],
        "near": [{"tag": t, "posts": n} for t, n in near.most_common(15)],
        "quota": quota(store, account_id, now),
    }


def as_line(tags: list[str]) -> str:
    """Строка для шаблона: ``#один #два``."""
    return " ".join("#" + t.lstrip("#") for t in tags)


__all__ = ["as_line", "extract", "normalize", "quota", "ranking", "search"]
