"""Локальная LLM через Ollama: оценка окна по JSON-схеме (research.md R5, FR-005)."""

from __future__ import annotations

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
