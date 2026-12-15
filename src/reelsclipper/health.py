"""Здоровье аккаунтов Instagram (#134): токен, лимит публикаций, ошибки, очередь.

Вид строится из базы без запросов к API, поэтому панель открывается мгновенно. Живую
проверку токена раз в сутки делает публикатор (:func:`due_for_check`).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from reelsclipper.models import IgAccount, IgAccountStatus, PublicationStatus
from reelsclipper.store import Store

API_DAILY_LIMIT = 50  # публикаций в сутки по правилам Instagram Content Publishing API
QUOTA_WARN = 45
TOKEN_WARN = timedelta(days=7)
CHECK_EVERY = timedelta(hours=24)
WINDOW = timedelta(hours=24)
YT_DAILY_LIMIT = 100  # videos.insert в сутки на проект Google (документация, без аудита)
YT_QUOTA_WARN = 90
TT_DAILY = {"draft": 5, "direct": 15}  # лимиты TikTok на аккаунт в сутки
NEVER_DAYS = 3650  # как в services.NEVER_DAYS: токен без срока хранится с датой на 10 лет

S = PublicationStatus
LEVELS = ("ok", "warn", "bad")


def due_for_check(account: IgAccount, now: datetime) -> bool:
    """Пора ли раз в сутки спросить API про токен."""
    return account.token_checked_at is None or now - account.token_checked_at >= CHECK_EVERY


def _worse(a: str, b: str) -> str:
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def account_health(store: Store, account: IgAccount, now: datetime) -> dict[str, Any]:
    """Сводка здоровья одного аккаунта; ``level``: ok, warn или bad."""
    default = store.get_account()
    default_id = default.id if default else None
    mine = [p for p in store.list_publications() if (p.account_id or default_id) == account.id]
    left = account.token_expires_at - now
    token: dict[str, Any]
    forever = account.token_expires_at - account.token_issued_at >= timedelta(days=NEVER_DAYS - 1)
    if account.status != IgAccountStatus.ACTIVE or left <= timedelta(0):
        token = {"level": "bad", "text": "доступ потерян, войди заново", "days_left": 0}
    elif account.token_problem:
        token = {"level": "bad", "text": account.token_problem, "days_left": None}
    elif forever:
        token = {"level": "ok", "text": "бессрочный", "days_left": None}
    else:
        days = max(1, left.days + (1 if left.seconds else 0))
        level = "warn" if left < TOKEN_WARN else "ok"
        token = {"level": level, "text": f"ещё {days} дн.", "days_left": days}
    token["checked_at"] = account.token_checked_at

    used = sum(
        1
        for p in mine
        if p.status == S.PUBLISHED and p.published_at and now - p.published_at < WINDOW
    )
    quota_level = "bad" if used >= API_DAILY_LIMIT else "warn" if used >= QUOTA_WARN else "ok"
    successes = [p.published_at for p in mine if p.status == S.PUBLISHED and p.published_at]
    last_ok = max(successes) if successes else None
    failed = [p for p in mine if p.status == S.FAILED and p.error]
    last_failed = max(failed, key=lambda p: p.updated_at) if failed else None
    error: dict[str, Any] | None = None
    if last_failed is not None:
        error = {"text": last_failed.error, "at": last_failed.updated_at, "pub_id": last_failed.id}
    # Ошибка тревожит, пока после неё нет успешной публикации.
    err_level = "ok"
    if error is not None and (last_ok is None or last_ok < error["at"]):
        err_level = "warn"
    queued = sum(1 for p in mine if p.status in (S.QUEUED, S.PAUSED))
    level = _worse(_worse(str(token["level"]), quota_level), err_level)
    youtube = youtube_health(store, account, now)
    if youtube is not None:
        level = _worse(level, str(youtube["level"]))
    tiktok = tiktok_health(store, account, now)
    if tiktok is not None:
        level = _worse(level, str(tiktok["level"]))
    return {
        "youtube": youtube,
        "tiktok": tiktok,
        "level": level,
        "token": token,
        "quota": {"used": used, "total": API_DAILY_LIMIT, "level": quota_level},
        "last_error": error,
        "last_success_at": last_ok,
        "queued": queued,
    }


def youtube_health(store: Store, account: IgAccount, now: datetime) -> dict[str, Any] | None:
    """Строка YouTube (#142): канал, проблема входа, загрузки за сутки из лимита проекта."""
    if not account.yt_channel_id:
        return None
    used = store.count_yt_sent_since(now - WINDOW)
    quota_level = "bad" if used >= YT_DAILY_LIMIT else "warn" if used >= YT_QUOTA_WARN else "ok"
    level = "bad" if account.yt_problem else quota_level
    return {
        "level": level,
        "channel": account.yt_channel_title or account.yt_channel_id,
        "problem": account.yt_problem,
        "quota": {"used": used, "total": YT_DAILY_LIMIT, "level": quota_level},
    }


def tiktok_health(store: Store, account: IgAccount, now: datetime) -> dict[str, Any] | None:
    """Строка TikTok (#164): аккаунт, режим, проблема входа, отправлено за сутки из лимита."""
    if not account.tt_open_id:
        return None
    total = TT_DAILY.get(account.tt_mode, TT_DAILY["draft"])
    used = store.count_tt_sent_since(account.tt_open_id, account.tt_mode, now - WINDOW)
    quota_level = "bad" if used >= total else "ok"
    return {
        "level": "bad" if account.tt_problem else quota_level,
        "name": account.tt_display_name or account.tt_open_id,
        "mode": account.tt_mode,
        "privacy": account.tt_privacy if account.tt_mode == "direct" else None,
        "problem": account.tt_problem,
        "quota": {"used": used, "total": total, "level": quota_level},
    }
