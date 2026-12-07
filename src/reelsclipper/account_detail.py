"""Окно аккаунта Instagram (#114): доступ, лимит, Reels, опубликованные приложением, и их
статистика.

Статистика хранится в таблице ``media_stats`` и обновляется по кнопке или сама, если ей
больше суток (``STATS_TTL``). Ошибка Instagram не роняет окно: оно показывает сохранённые
данные и причину в ``stats_problem``. Ключа доступа в ответе нет.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from reelsclipper import accounts
from reelsclipper.adapters.instagram import is_facebook_token
from reelsclipper.config import Settings
from reelsclipper.core.publish_state import error_phrase
from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError
from reelsclipper.models import IgAccount, IgAccountStatus, PublicationStatus
from reelsclipper.publisher import account_of
from reelsclipper.services import (
    ClientFactory,
    ServiceError,
    account_token,
    ig_check,
    plan_rows,
)
from reelsclipper.store import AccountNotFound, Store

STATS_TTL = timedelta(hours=24)
MAX_REELS = 50  # статистика по последним 50 Reels: один-два запроса на Reel


def _login_label(token: str | None) -> str | None:
    if not token:
        return None
    return "Facebook Login (EAA…)" if is_facebook_token(token) else "Instagram Login (IGAA…)"


def _published(store: Store, account: IgAccount) -> list[dict[str, Any]]:
    owner = account_of(store)
    pubs = [
        p
        for p in store.list_publications((PublicationStatus.PUBLISHED,))
        if p.media_id and owner(p.account_id) == account.id
    ]
    pubs.sort(key=lambda p: p.published_at or p.slot_at, reverse=True)
    return plan_rows(store, pubs[:MAX_REELS])


def _usable(account: IgAccount, token: str | None, now: datetime) -> bool:
    active = account.status == IgAccountStatus.ACTIVE
    return bool(token) and active and account.token_expires_at > now


def detail(
    store: Store,
    settings: Settings,
    client_factory: ClientFactory,
    account_id: int,
    now: datetime,
    refresh: bool = False,
) -> dict[str, Any]:
    """Вид окна аккаунта. ``refresh`` обновляет статистику, даже если ей меньше суток."""
    account = store.get_account(account_id)
    if account is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    token = account_token(settings, account)
    rows = _published(store, account)
    ids = [r["pub"].media_id for r in rows]
    saved = store.media_stats(ids)
    stale = refresh or any(
        mid not in saved or now - saved[mid]["updated_at"] >= STATS_TTL for mid in ids
    )

    quota = None
    problem = None
    if _usable(account, token, now):
        try:
            _, used, total = ig_check(settings, client_factory, now, account.id)
            quota = {"used": used, "total": total}
        except ServiceError as exc:
            problem = exc.message.replace(": reelsclipper ig login", "")
    else:
        problem = "Доступа нет: войди заново"

    stats_problem = None
    if stale and ids:
        if problem is None and token:
            client = client_factory(settings, token, account.ig_user_id)
            fresh: dict[str, dict[str, Any]] = {}
            try:
                for mid in ids:
                    try:
                        fresh[mid] = client.media_stats(mid)
                    except (IgAuthError, IgTransientError, IgQuotaError):
                        raise
                    except IgError:
                        # Reel удалён или недоступен: пустая строка, чтобы не опрашивать
                        # его при каждом открытии окна и не обрывать остальные.
                        fresh[mid] = {"likes": None, "comments": None, "views": None}
            except IgError as exc:
                stats_problem = f"Статистика не обновилась: {error_phrase(exc)}"
            finally:
                if fresh:
                    store.save_media_stats(fresh, now)
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            saved = store.media_stats(ids)
        else:
            stats_problem = "Статистика не обновилась: нет доступа к аккаунту"

    reels = []
    for r in rows:
        pub = r["pub"]
        st = saved.get(pub.media_id) or {}
        reels.append(
            {
                "pub_id": pub.id,
                "job_id": pub.job_id,
                "clip": pub.clip_index,
                "hook": r["hook"],
                "caption": (r["caption"] or "")[:140],
                "permalink": pub.permalink,
                "published_at": pub.published_at,
                "likes": st.get("likes"),
                "comments": st.get("comments"),
                "views": st.get("views"),
            }
        )

    def summed(key: str) -> int | None:
        values = [x[key] for x in reels if x[key] is not None]
        return sum(values) if values else None

    updated = [v["updated_at"] for v in saved.values()]
    return {
        "account": accounts.view(store, settings, account, now),
        "login": _login_label(token),
        "quota": quota,
        "problem": problem,
        "stats_problem": stats_problem,
        "stats_updated_at": min(updated) if updated else None,
        "totals": {
            "reels": len(reels),
            "likes": summed("likes"),
            "comments": summed("comments"),
            "views": summed("views"),
            # Сторис, опубликованные приложением (автосторис, #116).
            "stories": store.count_stories(account.id or 0),
        },
        "reels": reels,
    }
