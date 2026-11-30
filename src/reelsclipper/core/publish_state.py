"""Конечный автомат публикации и решения после сбоя (research.md R9, R10 фичи 002).

Каждый шаг публикации фиксируется в базе до следующего вызова API. Здесь только правила:
какие переходы допустимы, что делать с прерванной публикацией, как классифицировать
ошибку и когда повторять.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum

from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError
from reelsclipper.models import MAX_PUBLISH_ATTEMPTS, PublicationStatus
from reelsclipper.secrets import mask

S = PublicationStatus

TRANSITIONS: dict[PublicationStatus, frozenset[PublicationStatus]] = {
    S.QUEUED: frozenset({S.UPLOADING, S.REMOVED, S.PAUSED, S.FAILED, S.QUEUED}),
    S.UPLOADING: frozenset({S.PROCESSING, S.QUEUED, S.FAILED, S.PAUSED}),
    S.PROCESSING: frozenset({S.PUBLISHING, S.QUEUED, S.FAILED, S.PAUSED, S.UPLOADING}),
    S.PUBLISHING: frozenset({S.PUBLISHED, S.QUEUED, S.FAILED, S.PAUSED, S.UPLOADING}),
    S.PUBLISHED: frozenset(),
    S.FAILED: frozenset({S.QUEUED, S.REMOVED}),
    S.PAUSED: frozenset({S.QUEUED, S.REMOVED}),
    S.REMOVED: frozenset({S.QUEUED}),
}
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))


class TransitionError(ValueError):
    pass


def check_transition(old: PublicationStatus, new: PublicationStatus) -> None:
    if new not in TRANSITIONS[old]:
        raise TransitionError(f"Недопустимый переход публикации {old.value} → {new.value}")


class Recovery(StrEnum):
    """Что делать с публикацией, прерванной посреди процесса."""

    FIND_MEDIA = "find_media"  # Reel уже вышел: найти его, не публиковать второй раз
    PUBLISH = "publish"  # контейнер готов: только media_publish
    WAIT = "wait"  # Instagram ещё обрабатывает видео
    NEW_CONTAINER = "new_container"  # начать заново с новым контейнером


def recovery_action(status: PublicationStatus, container_status: str | None) -> Recovery:
    """Решение по статусу публикации в базе и ``status_code`` контейнера в Instagram."""
    if status == S.UPLOADING or container_status is None:
        # Загрузка могла оборваться на середине: такой контейнер не публикуем.
        return Recovery.NEW_CONTAINER
    code = container_status.upper()
    if code == "PUBLISHED":
        return Recovery.FIND_MEDIA
    if code == "FINISHED":
        return Recovery.PUBLISH
    if code == "IN_PROGRESS":
        return Recovery.WAIT
    return Recovery.NEW_CONTAINER  # ERROR, EXPIRED


class ErrorKind(StrEnum):
    TRANSIENT = "transient"
    AUTH = "auth"
    QUOTA = "quota"
    FATAL = "fatal"


def classify_error(exc: BaseException) -> ErrorKind:
    if isinstance(exc, IgAuthError):
        return ErrorKind.AUTH
    if isinstance(exc, IgQuotaError):
        return ErrorKind.QUOTA
    if isinstance(exc, IgTransientError):
        return ErrorKind.TRANSIENT
    if isinstance(exc, IgError | FileNotFoundError):
        return ErrorKind.FATAL
    if isinstance(exc, OSError | TimeoutError | ConnectionError):
        return ErrorKind.TRANSIENT
    name = type(exc).__module__
    if name.startswith("httpx") or name.startswith("httpcore"):
        return ErrorKind.TRANSIENT
    return ErrorKind.FATAL


def next_retry_at(attempts: int, now: datetime) -> datetime | None:
    """Время следующей попытки после ``attempts`` неудачных; ``None``, если попытки кончились."""
    if attempts >= MAX_PUBLISH_ATTEMPTS:
        return None
    return now + RETRY_DELAYS[max(0, attempts - 1)]


def error_phrase(exc: BaseException) -> str:
    """Причина одной фразой для владельца (SC-007)."""
    if isinstance(exc, FileNotFoundError):
        return "файл Reel не найден на диске"
    text = mask(" ".join(str(exc).split())) or type(exc).__name__
    return text[:200]
