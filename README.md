# ReelsClipper

Автоматическая нарезка Reels (9:16) из длинных роликов по ссылке.

Статус: подготовка. Подключены инструменты разработки, кода продукта пока нет.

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
.specify/           шаблоны, скрипты и конституция Spec Kit
CLAUDE.md           правила для агента
```
