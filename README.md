# ReelsClipper

Автоматическая нарезка Reels (9:16) из длинных роликов по ссылке.

Статус: проектирование. Приняты конституция, спецификация и план первой фичи, кода продукта пока нет.

Используй только ролики, на которые у тебя есть права.

## Принципы (кратко)

Полный текст: [`.specify/memory/constitution.md`](.specify/memory/constitution.md), версия 1.0.0.

1. Сквозной автоматический конвейер: ссылка → загрузка → транскрипция → выбор моментов → нарезка 9:16 → замена метаданных → публикация → уведомление. Этапы независимые и перезапускаемые.
2. Локальный запуск на ПК владельца, бесплатно по умолчанию. Вирусные моменты ищутся только локально (Whisper, эвристики, локальная LLM), без облачных AI-сервисов. Публикация по расписанию работает, пока ПК включён; пропущенные публикации догоняются при запуске.
3. Клипы 9:16 (1080×1920), от 5 до 10 штук в зависимости от длины исходника, резка по границам фраз.
4. Все исходные метаданные удаляются и пишутся заново, это проверяет автотест.
5. Публикация только через официальный Instagram Graph API. Секреты только в `.env`. Используй ролики, на которые у тебя есть права.
6. Тесты pytest обязательны, CI (ruff, mypy, тесты) зелёный перед merge, покрытие ядра от 80%.
7. Структурированные логи, отчёт по каждой задаче, уведомления владельцу, никакой лишней сложности.

## Фичи

| № | Фича | Статус | Спека |
|---|---|---|---|
| 001 | От ссылки до готовых клипов: загрузка, поиск моментов, 5–10 клипов 9:16, замена метаданных, отчёт | задачи | [`spec.md`](specs/001-link-to-clips/spec.md), [`plan.md`](specs/001-link-to-clips/plan.md), [`tasks.md`](specs/001-link-to-clips/tasks.md), [`quickstart.md`](specs/001-link-to-clips/quickstart.md) |

Архитектура, папка задачи, способы взаимодействия и CI/CD: [`docs/architecture.md`](docs/architecture.md).

## Стек (план фичи 001)

Python 3.12 + uv, yt-dlp, ffmpeg, faster-whisper (`small`), Ollama с `qwen2.5:3b`, OpenCV YuNet, SQLite, Typer. Всё бесплатно и работает на ПК без видеокарты; сеть нужна только для загрузки ролика и моделей.

## Как ведётся разработка

Spec Kit: `/speckit-specify` → `/speckit-plan` → `/speckit-tasks` → `/speckit-implement`. Любое изменение в `main` только через issue → ветка → PR → review → merge.

## Инструменты разработки

| Инструмент | Зачем | Где |
|---|---|---|
| [Spec Kit](https://github.com/github/spec-kit) v1.4.5 | Spec-driven разработка с Claude Code | `.specify/`, `.claude/skills/speckit-*` |
| [graphify](https://github.com/Graphify-Labs/graphify) 0.9.123 | Граф знаний по коду для Claude | `.claude/skills/graphify`, `.claude/settings.json` |

### Установка локально

```bash
uv tool install specify-cli --from git+https://github.com/github/spec-kit.git@v1.4.5
uv tool install graphifyy==0.9.123   # даёт команду graphify
graphify update .                    # построить граф в graphify-out/
```

## Структура

```
.claude/            скиллы и хуки Claude Code
.specify/           шаблоны, скрипты Spec Kit
.specify/memory/constitution.md   конституция проекта
CLAUDE.md           правила для агента
docs/               архитектура, взаимодействие, CI/CD
specs/NNN-<фича>/   спецификации фич: spec.md, plan.md, research.md, data-model.md,
                    contracts/, quickstart.md, checklists/, tasks.md
```
