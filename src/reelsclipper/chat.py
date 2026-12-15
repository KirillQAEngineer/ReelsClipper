"""Чат-помощник на локальной Qwen (#174, B6): вопросы по приложению и состоянию.

Только локальная Ollama (текст не уходит с ПК, конституция принцип I). Помощник ничего не
запускает сам: отвечает и подсказывает команды. Ответ делает воркер под общей блокировкой
``heavy.lock``: пока идёт рендер, вопрос ждёт, и ПК не получает вторую тяжёлую задачу.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from reelsclipper import health
from reelsclipper.config import Settings
from reelsclipper.report_bundle import redact
from reelsclipper.services import ServiceError
from reelsclipper.store import Store

MAX_QUESTION = 1000
HISTORY_TURNS = 8
GUIDE = (
    "Ты помощник приложения ReelsClipper. Оно нарезает длинное видео по ссылке на Reels 9:16, "
    "готовит описание и субтитры и публикует по расписанию в Instagram, YouTube Shorts и "
    "TikTok. Отвечай по-русски, кратко, на «ты». Не выдумывай: если не знаешь, так и скажи. "
    "Сам ты ничего не запускаешь, только подсказываешь. Основные команды: "
    "`reelsclipper run ССЫЛКА` нарезка; `queue list` очередь; `queue now НОМЕР` опубликовать "
    "сейчас; `ig status` аккаунт; `hashtags top` хештеги; `dm status` автоответ в Директе; "
    "`doctor` проверка окружения; `report` отчёт для поддержки. Разделы окна: Задачи, "
    "Очередь, Instagram, Telegram, YouTube, TikTok, Директ, Аналитика, Настройки."
)


class Brain(Protocol):
    def reply(self, messages: list[dict[str, str]]) -> str | None: ...


def state_summary(store: Store, now: datetime) -> str:
    """Короткая сводка состояния для подсказки модели: аккаунты, очередь, проблемы."""
    lines: list[str] = []
    for a in store.list_accounts():
        h = health.account_health(store, a, now)
        line = (
            f"@{a.username}: доступ {h['token']['text']}, в очереди {h['queued']}, "
            f"за сутки опубликовано {h['quota']['used']} из {h['quota']['total']}"
        )
        if h["last_error"]:
            line += f", последняя ошибка: {str(h['last_error']['text'])[:120]}"
        lines.append(line)
    if not lines:
        lines.append("аккаунтов Instagram нет")
    return "Состояние приложения сейчас:\n" + "\n".join(lines)


def history(store: Store, limit: int = 50) -> list[dict[str, Any]]:
    return store.chat_history(limit)


def clear(store: Store) -> None:
    store.chat_clear()


def _messages(store: Store, now: datetime, question: str) -> list[dict[str, str]]:
    past = store.chat_history(HISTORY_TURNS * 2)
    out = [{"role": "system", "content": f"{GUIDE}\n\n{state_summary(store, now)}"}]
    out += [{"role": m["role"], "content": str(m["text"])[:2000]} for m in past]
    out.append({"role": "user", "content": question})
    return out


def ask(
    store: Store,
    settings: Settings,
    question: str,
    now: datetime,
    brain: Brain | None = None,
) -> str:
    """Сохраняет вопрос, спрашивает модель, сохраняет и возвращает ответ."""
    question = redact(question.strip())  # вставленный в чат токен не попадает в базу и модель
    if not question:
        raise ServiceError("Напиши вопрос", 2, "question")
    if len(question) > MAX_QUESTION:
        raise ServiceError(f"Вопрос не длиннее {MAX_QUESTION} знаков", 2, "question")
    if brain is None:
        if not settings.llm_model:
            raise ServiceError("Локальная модель выключена: задай REELSCLIPPER_LLM_MODEL", 2)
        from reelsclipper.adapters.llm import OllamaLLM

        llm = OllamaLLM(settings.llm_model, settings.ollama_host)
        if not llm.available():
            raise ServiceError(
                f"Модель {settings.llm_model} не найдена в Ollama: запусти Ollama и "
                f"`ollama pull {settings.llm_model}`",
                5,
            )
        brain = llm
    messages = _messages(store, now, question)
    store.chat_add("user", question, now)
    answer = brain.reply(messages)
    if answer is None:
        raise ServiceError("Модель не ответила: проверь, что Ollama запущена", 5)
    store.chat_add("assistant", answer[:4000], now)
    return answer


__all__ = ["ask", "clear", "history", "state_summary"]
