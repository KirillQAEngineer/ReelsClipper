"""Чат-помощник на локальной модели (#174)."""

from __future__ import annotations

from pathlib import Path

import pytest

from reelsclipper import chat, worker
from reelsclipper.config import Settings
from reelsclipper.services import ServiceError
from reelsclipper.store import Store
from tests.publish_helpers import NOW, connect


class FakeBrain:
    def __init__(self, answer: str | None = "Ответ модели") -> None:
        self.answer = answer
        self.seen: list[list[dict[str, str]]] = []

    def reply(self, messages: list[dict[str, str]]) -> str | None:
        self.seen.append(messages)
        return self.answer


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "db.sqlite")


def test_ask_saves_history_and_sends_state(store: Store, settings: Settings) -> None:
    connect(store)
    brain = FakeBrain()
    assert chat.ask(store, settings, "Почему не вышел Reel?", NOW, brain) == "Ответ модели"
    system = brain.seen[0][0]
    assert system["role"] == "system" and "@kirill_reels" in system["content"]
    assert brain.seen[0][-1] == {"role": "user", "content": "Почему не вышел Reel?"}
    assert [m["role"] for m in chat.history(store)] == ["user", "assistant"]
    # Второй вопрос видит прошлый обмен.
    chat.ask(store, settings, "А ещё?", NOW, brain)
    roles = [m["role"] for m in brain.seen[1]]
    assert roles == ["system", "user", "assistant", "user"]


def test_validation_and_model_failures(store: Store, settings: Settings) -> None:
    with pytest.raises(ServiceError):
        chat.ask(store, settings, "   ", NOW, FakeBrain())
    with pytest.raises(ServiceError):
        chat.ask(store, settings, "x" * 1001, NOW, FakeBrain())
    with pytest.raises(ServiceError) as exc:
        chat.ask(store, settings, "привет", NOW, FakeBrain(None))
    assert "Ollama" in exc.value.message
    off = settings.model_copy(update={"llm_model": None})
    with pytest.raises(ServiceError):
        chat.ask(store, off, "привет", NOW)


def test_history_is_trimmed_and_cleared(store: Store) -> None:
    for i in range(210):
        store.chat_add("user", f"q{i}", NOW)
    assert len(store.chat_history(500)) <= 201
    chat.clear(store)
    assert chat.history(store) == []


def test_tokens_are_redacted_before_model_and_history(store: Store, settings: Settings) -> None:
    brain = FakeBrain()
    chat.ask(store, settings, "мой ключ IGAAsecretToken1234567890abcdef не работает", NOW, brain)
    assert "IGAAsecretToken1234567890abcdef" not in str(brain.seen)
    assert "IGAAsecretToken1234567890abcdef" not in store.chat_history()[0]["text"]


def test_worker_op_is_heavy_and_builds_command() -> None:
    assert "chat" not in worker.LIGHT_OPS
    assert worker.cli_args("chat", {"question": "Как дела?"}, "-") == [
        "chat",
        "ask",
        "--text",
        "Как дела?",
    ]
