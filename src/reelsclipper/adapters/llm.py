"""Локальная LLM через Ollama: оценка окна (R5 фичи 001) и описание Reel (R5 фичи 002).

Только локальный адрес Ollama (FR-005): текст ролика не уходит с ПК.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from reelsclipper.models import Language, LLMVerdict

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "reason": {"type": "string", "maxLength": 120},
        "hook": {"type": "boolean"},
        "complete": {"type": "boolean"},
    },
    "required": ["score", "reason", "hook", "complete"],
}

SYSTEM_PROMPT = (
    "Ты редактор коротких вертикальных видео (Reels). Оцени фрагмент расшифровки длинного "
    "ролика: насколько он запомнится и разойдётся как отдельный клип 30–60 секунд. "
    "Высокая оценка: сильное начало, цепляющий вопрос или факт, эмоции, юмор, законченная "
    "история или мысль, неожиданная концовка. Низкая: обрывки, вступления, технические "
    "паузы, реклама. Ответь строго JSON: score (0–100), reason (одна короткая фраза "
    "по-русски, до 120 символов), hook (есть ли крючок в первых 3 секундах), complete "
    "(законченная ли мысль)."
)


CAPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "hook": {"type": "string", "maxLength": 40},
        "caption": {"type": "string", "maxLength": 220},
        "hashtags": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5},
    },
    "required": ["hook", "caption", "hashtags"],
}

CAPTION_PROMPT = (
    "Ты автор подписей к Reels в Instagram. По расшифровке короткого клипа напиши: "
    "hook — цепляющий заголовок на экран, до 6 слов, без хэштегов и эмодзи; "
    "caption — 1–2 коротких предложения о сути клипа, до 220 символов, без ссылок, "
    "упоминаний и хэштегов; hashtags — 3–5 тематических хэштегов без символа #. "
    "Пиши на языке клипа. Не пересказывай текст дословно. Ответь строго JSON."
)


class OllamaLLM:
    def __init__(self, model: str, host: str, client: Any | None = None) -> None:
        self.model = model
        self.host = host
        if client is None:
            import ollama

            client = ollama.Client(host=host)
        self._client = client

    def available(self) -> bool:
        try:
            listing = self._client.list()
        except Exception:
            return False
        models = listing.get("models", []) if isinstance(listing, dict) else listing.models
        names: set[str] = set()
        for m in models:
            name = m.get("model") or m.get("name") if isinstance(m, dict) else m.model
            if name:
                names.add(str(name))
                names.add(str(name).removesuffix(":latest"))
        wanted = self.model.removesuffix(":latest")
        return wanted in names or any(n.startswith(wanted + "-") for n in names)

    def score(self, text: str, language: Language | None = None) -> LLMVerdict | None:
        lang = {"ru": "русском", "en": "английском"}.get(language or "", "языке ролика")
        prompt = f"Фрагмент на {lang} языке:\n\n{text.strip()[:6000]}"
        for _ in range(2):  # один повтор при невалидном ответе
            try:
                resp = self._client.chat(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    format=RESPONSE_SCHEMA,
                    options={"temperature": 0, "num_ctx": 4096},
                )
            except Exception:
                return None
            content = resp["message"]["content"] if isinstance(resp, dict) else resp.message.content
            try:
                verdict = LLMVerdict.model_validate_json(content or "")
            except ValidationError:
                continue
            return verdict.model_copy(update={"reason": verdict.reason.strip()[:120]})
        return None

    def caption(self, text: str, language: Language | None = None) -> dict[str, Any] | None:
        """Хук, описание и хэштеги клипа (сырой JSON; проверка в ``core.caption``)."""
        lang = {"ru": "русском", "en": "английском"}.get(language or "", "языке клипа")
        prompt = f"Клип на {lang} языке. Расшифровка:\n\n{text.strip()[:4000]}"
        for _ in range(2):  # один повтор при невалидном ответе
            try:
                resp = self._client.chat(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": CAPTION_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    format=CAPTION_SCHEMA,
                    options={"temperature": 0.3, "num_ctx": 4096},
                )
            except Exception:
                return None
            content = resp["message"]["content"] if isinstance(resp, dict) else resp.message.content
            try:
                data = json.loads(content or "")
            except ValueError:
                continue
            if isinstance(data, dict) and all(k in data for k in CAPTION_SCHEMA["required"]):
                return data
        return None

    def reply(self, messages: list[dict[str, str]]) -> str | None:
        """Свободный ответ чата (#174): ``messages`` как у Ollama (system, user, assistant)."""
        try:
            resp = self._client.chat(
                model=self.model,
                messages=messages,
                options={"temperature": 0.3, "num_ctx": 4096},
            )
        except Exception:
            return None
        content = resp["message"]["content"] if isinstance(resp, dict) else resp.message.content
        text = (content or "").strip()
        return text or None
