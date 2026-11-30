"""Instagram API with Instagram Login (research.md R1, R2, R10 фичи 002).

Сейчас здесь только исключения, на которые опираются фейки и логика публикации.
HTTP-клиент на ``httpx`` добавляется в US2 (tasks.md T035).
"""

from __future__ import annotations


class IgError(RuntimeError):
    """Ошибка Graph API, после которой повтор бессмыслен; текст одной фразой."""

    def __init__(self, message: str, code: int | None = None, subcode: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.subcode = subcode


class IgTransientError(IgError):
    """Сеть, 5xx, лимит частоты запросов: можно повторить позже."""


class IgAuthError(IgError):
    """Токен недействителен, истёк или отозван (код 190): очередь на паузу."""


class IgQuotaError(IgError):
    """Суточный лимит публикаций исчерпан: перенос на следующий слот."""
