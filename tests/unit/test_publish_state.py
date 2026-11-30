"""T026: переходы публикации, восстановление после сбоя, ошибки и повторы (R9, R10)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from reelsclipper.core.publish_state import (
    ErrorKind,
    Recovery,
    TransitionError,
    check_transition,
    classify_error,
    error_phrase,
    next_retry_at,
    recovery_action,
)
from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError
from reelsclipper.models import PublicationStatus as S

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (S.QUEUED, S.UPLOADING),
        (S.UPLOADING, S.PROCESSING),
        (S.PROCESSING, S.PUBLISHING),
        (S.PUBLISHING, S.PUBLISHED),
        (S.PUBLISHING, S.QUEUED),
        (S.FAILED, S.QUEUED),
        (S.PAUSED, S.QUEUED),
        (S.QUEUED, S.REMOVED),
        (S.REMOVED, S.QUEUED),
    ],
)
def test_allowed(old: S, new: S) -> None:
    check_transition(old, new)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (S.PUBLISHED, S.QUEUED),
        (S.PUBLISHED, S.UPLOADING),
        (S.QUEUED, S.PUBLISHED),
        (S.REMOVED, S.UPLOADING),
        (S.FAILED, S.PUBLISHING),
    ],
)
def test_forbidden(old: S, new: S) -> None:
    with pytest.raises(TransitionError):
        check_transition(old, new)


@pytest.mark.parametrize(
    ("status", "container", "action"),
    [
        (S.UPLOADING, "IN_PROGRESS", Recovery.NEW_CONTAINER),
        (S.PROCESSING, None, Recovery.NEW_CONTAINER),
        (S.PROCESSING, "IN_PROGRESS", Recovery.WAIT),
        (S.PROCESSING, "FINISHED", Recovery.PUBLISH),
        (S.PUBLISHING, "FINISHED", Recovery.PUBLISH),
        (S.PUBLISHING, "PUBLISHED", Recovery.FIND_MEDIA),
        (S.PROCESSING, "ERROR", Recovery.NEW_CONTAINER),
        (S.PUBLISHING, "EXPIRED", Recovery.NEW_CONTAINER),
    ],
)
def test_recovery(status: S, container: str | None, action: Recovery) -> None:
    assert recovery_action(status, container) is action


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (IgAuthError("токен"), ErrorKind.AUTH),
        (IgQuotaError("лимит"), ErrorKind.QUOTA),
        (IgTransientError("5xx"), ErrorKind.TRANSIENT),
        (IgError("bad"), ErrorKind.FATAL),
        (FileNotFoundError("x"), ErrorKind.FATAL),
        (ConnectionResetError(), ErrorKind.TRANSIENT),
        (httpx.ConnectTimeout("t"), ErrorKind.TRANSIENT),
        (ValueError("?"), ErrorKind.FATAL),
    ],
)
def test_classify(exc: BaseException, kind: ErrorKind) -> None:
    assert classify_error(exc) is kind


def test_retry_schedule() -> None:
    assert next_retry_at(1, NOW) == NOW + timedelta(minutes=1)
    assert next_retry_at(2, NOW) == NOW + timedelta(minutes=5)
    assert next_retry_at(3, NOW) is None


def test_error_phrase() -> None:
    assert error_phrase(FileNotFoundError("/x")) == "файл Reel не найден на диске"
    assert error_phrase(IgError("Media upload has failed\nwith details")) == (
        "Media upload has failed with details"
    )
