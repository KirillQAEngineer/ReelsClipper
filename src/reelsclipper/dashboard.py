"""Единый дашборд аккаунтов (#185): здоровье, лимит Meta, очередь, аналитика, прогрев.

Всё строится из базы без запросов к API, поэтому экран открывается мгновенно. Здоровье берётся
из :func:`reelsclipper.health.account_health`, статистика из сохранённой ``media_stats`` (её
обновляют окно аккаунта и кнопка «Обновить» там же), прогрев из :mod:`reelsclipper.warmup`.
Ключей доступа в ответе нет.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from reelsclipper import warmup
from reelsclipper.config import Settings
from reelsclipper.health import API_DAILY_LIMIT, QUOTA_WARN, account_health
from reelsclipper.models import IgAccount, Publication, PublicationStatus
from reelsclipper.publisher import account_of
from reelsclipper.store import Store

S = PublicationStatus
STATS_DAYS = 30
PLAN_WINDOW = timedelta(hours=24)
_ORDER = {"bad": 0, "warn": 1, "ok": 2}


def _analytics(store: Store, pubs: list[Publication], now: datetime) -> dict[str, Any]:
    since = now - timedelta(days=STATS_DAYS)
    recent = [
        p
        for p in pubs
        if p.status == S.PUBLISHED and p.media_id and (p.published_at or now) >= since
    ]
    saved = store.media_stats([p.media_id for p in recent if p.media_id])

    def total(key: str) -> int | None:
        values = [
            saved[p.media_id][key]
            for p in recent
            if p.media_id in saved and saved[p.media_id][key] is not None
        ]
        return sum(values) if values else None

    views = total("views")
    updated = [v["updated_at"] for v in saved.values()]
    return {
        "days": STATS_DAYS,
        "reels": len(recent),
        "views": views,
        "likes": total("likes"),
        "comments": total("comments"),
        "avg_views": round(views / len(recent)) if views is not None and recent else None,
        "with_stats": len(saved),
        "updated_at": min(updated) if updated else None,
    }


def _meta_limit(used: int, planned: int) -> dict[str, Any]:
    """Лимит Meta: вышло за 24 ч и сколько стоит в плане на ближайшие 24 ч."""
    expected = used + planned
    level = "bad" if expected > API_DAILY_LIMIT else "warn" if expected >= QUOTA_WARN else "ok"
    return {"used": used, "planned": planned, "total": API_DAILY_LIMIT, "level": level}


def account_row(
    store: Store, settings: Settings, account: IgAccount, now: datetime, mine: list[Publication]
) -> dict[str, Any]:
    health = account_health(store, account, now)
    upcoming = sorted(
        (p for p in mine if p.status in (S.QUEUED, S.PAUSED)), key=lambda p: (p.slot_at, p.id)
    )
    planned = sum(1 for p in upcoming if now < p.slot_at <= now + PLAN_WINDOW)
    meta = _meta_limit(health["quota"]["used"], planned)
    level = health["level"]
    if _ORDER[meta["level"]] < _ORDER[level]:
        level = meta["level"]
    assert account.id is not None
    return {
        "id": account.id,
        "username": account.username,
        "is_default": account.is_default,
        "level": level,
        "health": health,
        "meta_limit": meta,
        "queue": {
            "queued": health["queued"],
            "paused": sum(1 for p in upcoming if p.status == S.PAUSED),
            "next_slot_at": upcoming[0].slot_at if upcoming else None,
        },
        "analytics": _analytics(store, mine, now),
        "warmup": warmup.status(store, account.id, mine, now, settings.tz),
    }


def build_one(
    store: Store, settings: Settings, account: IgAccount, now: datetime
) -> dict[str, Any]:
    """Строка дашборда одного аккаунта (ответ на запуск и остановку прогрева)."""
    owner = account_of(store)
    mine = [p for p in store.list_publications() if owner(p.account_id) == account.id]
    return account_row(store, settings, account, now, mine)


def build(store: Store, settings: Settings, now: datetime) -> dict[str, Any]:
    owner = account_of(store)
    pubs = store.list_publications()
    rows = []
    for account in store.list_accounts():
        mine = [p for p in pubs if owner(p.account_id) == account.id]
        rows.append(account_row(store, settings, account, now, mine))
    rows.sort(key=lambda r: (_ORDER[r["level"]], r["username"].lower()))
    return {
        "accounts": rows,
        "totals": {
            "accounts": len(rows),
            "attention": sum(1 for r in rows if r["level"] != "ok"),
            "queued": sum(r["queue"]["queued"] for r in rows),
            "views": sum(r["analytics"]["views"] or 0 for r in rows),
            "reels": sum(r["analytics"]["reels"] for r in rows),
        },
        "generated_at": now,
    }
