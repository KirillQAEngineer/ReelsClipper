"""Автоответ в Директе (#172, B5): официальный Instagram Messaging API без вебхука.

Вебхуку нужен публичный сервер, на локальном ПК его нет, поэтому переписки опрашиваются
в каждом проходе планировщика (раз в 5 минут) и по кнопке «Проверить сейчас».

Правила платформы, которые держит код: отвечаем только на последнее сообщение человека,
написавшего сам, и только в окне 24 часа от него; на одно сообщение один ответ (таблица
``dm_replies``); тег HUMAN_AGENT не используется, холодных рассылок нет; лимит ответов в час;
отвечаем только на сообщения после включения. Путь к человеку: слова «человек», «оператор» и
подобные дают ответ и уведомление владельцу в Telegram. Пометка об автоответе в тексте по
умолчанию включена (требование Meta к автоматическим сообщениям).
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from reelsclipper import owner_notify
from reelsclipper.config import Settings
from reelsclipper.core.publish_state import error_phrase
from reelsclipper.core.template import expand_spintax
from reelsclipper.errors import IgAuthError, IgError
from reelsclipper.models import IgAccount, IgAccountStatus
from reelsclipper.services import ClientFactory, ServiceError, account_token
from reelsclipper.store import AccountNotFound, Store

WINDOW = timedelta(hours=24)
MAX_PER_HOUR = 30
# Слова ищутся целиком (по границам слов), поэтому формы перечислены явно.
HUMAN_WORDS = (
    "человек",
    "человека",
    "человеку",
    "человеком",
    "оператор",
    "оператора",
    "оператору",
    "оператором",
    "живой",
    "живого",
    "живому",
    "живым",
    "менеджер",
    "менеджера",
    "менеджеру",
    "менеджером",
    "human",
    "operator",
)
HUMAN_REPLY = "Передал владельцу, он ответит сам."
DISCLOSURE = "Это автоответ."
MAX_TEXT = 1000
NEED_RIGHT = (
    "Нет права на Директ: нужны instagram_business_manage_messages (Instagram Login) или "
    "instagram_manage_messages (Facebook Login). Без Advanced Access отвечать можно только "
    "людям с ролью в приложении Meta."
)


@dataclass
class DmResult:
    checked: int = 0
    replied: int = 0
    human: int = 0
    failed: int = 0
    problem: str | None = None
    notes: list[str] = field(default_factory=list)


def _on_key(account_id: int) -> str:
    return f"dm_on_{account_id}"


def _since_key(account_id: int) -> str:
    return f"dm_since_{account_id}"


def _problem_key(account_id: int) -> str:
    return f"dm_problem_{account_id}"


def enabled(store: Store, account_id: int) -> bool:
    return store.pref_get(_on_key(account_id)) == "1"


def set_enabled(store: Store, account_id: int, on: bool, now: datetime) -> None:
    if store.get_account(account_id) is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    if on and not enabled(store, account_id):
        store.pref_set(_since_key(account_id), now.isoformat())  # старые чаты не трогаем
    store.pref_set(_on_key(account_id), "1" if on else None)
    if not on:
        store.pref_set(_problem_key(account_id), None)


def disclosure(store: Store) -> str:
    value = store.pref_get("dm_disclosure")
    return DISCLOSURE if value is None else value


def set_disclosure(store: Store, text: str | None) -> None:
    """``None`` возвращает пометку по умолчанию, пустая строка её отключает."""
    store.pref_set("dm_disclosure", None if text is None else text.strip()[:120])


def _check_formula(reply: str) -> None:
    try:
        expand_spintax(reply, lambda key, options: 0)
    except Exception as exc:
        raise ServiceError(f"Формула ответа: {exc}", 2, "reply") from None


def add_rule(
    store: Store, account_id: int, keywords: str, reply: str, human: bool = False
) -> dict[str, Any]:
    if store.get_account(account_id) is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    words = [w.strip().lower() for w in keywords.replace("\n", ",").split(",") if w.strip()]
    if any(len(w) > 40 for w in words):
        raise ServiceError("Ключевое слово не длиннее 40 знаков", 2, "keywords")
    reply = reply.strip()
    if not reply or len(reply) > 800:
        raise ServiceError("Текст ответа: от 1 до 800 знаков", 2, "reply")
    _check_formula(reply)
    existing = store.dm_rules(account_id)
    if len(existing) >= 30:
        raise ServiceError("Правил не больше 30 на аккаунт", 2)
    if not words and any(not r["keywords"] for r in existing):
        raise ServiceError("Ответ по умолчанию (без слов) уже есть", 2, "keywords")
    if not words and human:
        raise ServiceError("Ответ для «позвать человека» нужен с ключевыми словами", 2)
    rid = store.dm_add_rule(account_id, words, reply, human)
    return next(r for r in store.dm_rules(account_id) if r["id"] == rid)


def remove_rule(store: Store, account_id: int, rule_id: int) -> None:
    if not store.dm_remove_rule(account_id, rule_id):
        raise ServiceError("Правило не найдено", 2)


def _choose(key: str, options: Sequence[str]) -> int:
    return random.randrange(len(options))


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def has_word(low: str, word: str) -> bool:
    """Слово или фраза ``word`` есть в ``low`` как целое: «цена» не найдёт «ценам» и «молоцена»."""
    needle = _norm(word)
    if not needle:
        return False
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", _norm(low)) is not None


def match(rules: list[dict[str, Any]], text: str) -> tuple[dict[str, Any] | None, bool]:
    """Правило для текста и признак «просит человека».

    Сначала слова правил «позвать человека» и встроенные («человек», «оператор»), затем
    обычные правила по порядку, затем ответ по умолчанию (правило без слов).
    """
    low = text.lower()
    for r in rules:
        if r["human"] and any(has_word(low, w) for w in r["keywords"]):
            return r, True
    if any(has_word(low, w) for w in HUMAN_WORDS):
        return None, True
    for r in rules:
        if not r["human"] and r["keywords"] and any(has_word(low, w) for w in r["keywords"]):
            return r, False
    default = next((r for r in rules if not r["keywords"]), None)
    return default, False


def _parse(value: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00").replace("+0000", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _compose(store: Store, reply: str) -> str:
    text = expand_spintax(reply, _choose)
    note = disclosure(store)
    if note:
        text = f"{text}\n\n{note}"
    return text[:MAX_TEXT]


def run_account(
    store: Store,
    client: Any,
    account: IgAccount,
    now: datetime,
    notify: Callable[[str], object] | None = None,
) -> DmResult:
    """Один проход по Директу аккаунта. Ничего не бросает, кроме потери доступа."""
    result = DmResult()
    assert account.id is not None
    aid = account.id
    if not enabled(store, aid):
        return result
    since = _parse(store.pref_get(_since_key(aid)) or "") or now
    rules = store.dm_rules(aid)
    try:
        conversations = client.dm_conversations()
    except IgAuthError:
        raise
    except IgError as exc:
        result.problem = NEED_RIGHT if exc.code in (10, 200, 3) else error_phrase(exc)
        store.pref_set(_problem_key(aid), result.problem)
        return result
    store.pref_set(_problem_key(aid), None)
    for conv in conversations:
        msgs = conv["messages"]
        if not msgs:
            continue
        last = msgs[0]
        result.checked += 1
        if last["from_id"] == account.ig_user_id or not last["text"].strip():
            continue
        at = _parse(last["at"])
        if at is None or at < since or now - at > WINDOW:
            continue
        if store.dm_reply_exists(aid, last["id"]):
            continue
        rule, human = match(rules, last["text"])
        if rule is None and not human:
            continue
        if store.dm_count_sent_since(aid, now - timedelta(hours=1)) >= MAX_PER_HOUR:
            result.notes.append("лимит ответов в час")
            break
        text = _compose(store, rule["reply"] if rule else HUMAN_REPLY)
        rule_id = rule["id"] if rule else None
        # Место резервируется до отправки: два процесса или обрыв после отправки не дают дубля.
        if not store.dm_reply_add(
            aid, last["id"], last["from_id"], rule_id, "pending", text, None, now
        ):
            continue
        if human and notify is not None:
            result.human += 1
            notify(
                f"Директ @{account.username}: просят живого ответа. Сообщение: "
                f"«{last['text'][:200]}». Ответь в приложении Instagram."
            )
        try:
            client.send_dm(last["from_id"], text)
        except IgAuthError:
            store.dm_reply_finish(aid, last["id"], "failed", "доступ отклонён")
            raise
        except IgError as exc:
            result.failed += 1
            store.dm_reply_finish(aid, last["id"], "failed", error_phrase(exc))
            continue
        store.dm_reply_finish(aid, last["id"], "sent", None)
        result.replied += 1
    return result


def check_now(
    store: Store,
    settings: Settings,
    client_factory: ClientFactory,
    account_id: int,
    now: datetime,
) -> DmResult:
    """Проход по Директу одного аккаунта по кнопке или команде ``dm check``."""
    account = store.get_account(account_id)
    if account is None:
        raise AccountNotFound(f"Аккаунт не найден: {account_id}")
    token = account_token(settings, account)
    if not token or account.status != IgAccountStatus.ACTIVE or account.token_expires_at <= now:
        raise ServiceError("Доступа нет: войди в аккаунт заново", 5)
    if not enabled(store, account_id):
        raise ServiceError("Автоответ выключен у этого аккаунта", 2)
    client = client_factory(settings, token, account.ig_user_id)
    try:
        return run_account(
            store,
            client,
            account,
            now,
            notify=lambda text: owner_notify.dispatch(store, settings, "dm_human", text),
        )
    except IgAuthError as exc:
        raise ServiceError(f"Доступ отклонён: {error_phrase(exc)}", 5) from None
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()


def status(store: Store, account_id: int, now: datetime) -> dict[str, Any]:
    return {
        "enabled": enabled(store, account_id),
        "problem": store.pref_get(_problem_key(account_id)),
        "disclosure": disclosure(store),
        "rules": store.dm_rules(account_id),
        "recent": store.dm_recent(account_id, 10),
        "sent_hour": store.dm_count_sent_since(account_id, now - timedelta(hours=1)),
        "max_per_hour": MAX_PER_HOUR,
    }


__all__ = [
    "DmResult",
    "add_rule",
    "check_now",
    "enabled",
    "match",
    "remove_rule",
    "run_account",
    "set_disclosure",
    "set_enabled",
    "status",
]
