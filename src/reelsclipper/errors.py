"""Исключения и тексты отказа для владельца (contracts/cli.md, «Тексты отказа»)."""

from __future__ import annotations


def fmt_duration(seconds: float) -> str:
    """``192`` → ``3:12``, ``13205`` → ``3:40:05``."""
    total = round(seconds)
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class SourceRejected(Exception):
    """Ссылка отклонена до загрузки (код выхода 4). ``str(exc)`` это фраза для владельца."""

    @classmethod
    def too_short(cls, duration_s: float) -> SourceRejected:
        return cls(f"Ролик слишком короткий: {fmt_duration(duration_s)}. Нужно от 5 минут.")

    @classmethod
    def too_long(cls, duration_s: float) -> SourceRejected:
        return cls(f"Ролик слишком длинный: {fmt_duration(duration_s)}. Максимум 3 часа.")

    @classmethod
    def playlist(cls) -> SourceRejected:
        return cls("Это плейлист. Дай ссылку на один записанный ролик.")

    @classmethod
    def live(cls) -> SourceRejected:
        return cls("Это прямой эфир, он ещё не записан. Дай ссылку на один записанный ролик.")

    @classmethod
    def login_required(cls) -> SourceRejected:
        return cls("Ролик требует входа в аккаунт (приватный или 18+), такие не поддерживаются.")

    @classmethod
    def geo_blocked(cls) -> SourceRejected:
        return cls("Ролик недоступен в твоём регионе.")

    @classmethod
    def not_found(cls) -> SourceRejected:
        return cls("Ролик удалён или ссылка неверная.")


def disk_full_message(folder: object) -> str:
    return f"Закончилось место на диске в {folder}. Освободи место и запусти ту же команду снова."


# --- Instagram (фича 002, research.md R10) ------------------------------------------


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
