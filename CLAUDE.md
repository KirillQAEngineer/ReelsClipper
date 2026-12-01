# ReelsClipper

Автоматическая нарезка Reels (9:16, 5-10 клипов) из длинного ролика по ссылке, с заменой метаданных.

## Правила работы

- Общение с владельцем: по-русски, на «ты», кратко.
- Разработка идёт по Spec Kit: `/speckit-constitution` -> `/speckit-specify` -> `/speckit-plan` -> `/speckit-tasks` -> `/speckit-implement`. Спеки лежат в `specs/`, принципы проекта в `.specify/memory/constitution.md`.
- Любое изменение в `main` только через issue -> ветка -> Pull Request -> code review -> merge. Прямой пуш в `main` запрещён.
- Каждый PR обновляет документацию (`README.md`, `docs/`): архитектура, иерархия папок, способы взаимодействия, CI/CD.
- Handoff: после каждого завершённого этапа тред сохраняет контекст (`/handoff save`, файл `HANDOFF.md` в файлах проекта) со следующими задачами и останавливается. Следующий этап делает новый тред: он начинает с `/handoff` и берёт задачи из `HANDOFF.md`.

## Инструменты

- Spec Kit (github/spec-kit v1.4.5): скиллы `.claude/skills/speckit-*`, скрипты и шаблоны в `.specify/`.
- graphify (`pip install graphifyy`): скилл `.claude/skills/graphify`, хуки в `.claude/settings.json`. Хуки молча пропускаются, если `graphify` не установлен. Граф (`graphify-out/`) не коммитится, строится командой `graphify update .`.
- Скиллы не пересекаются по именам: Spec Kit отвечает за спецификации и план, graphify за навигацию по коду.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- When graphify-out/graph.json exists, run `graphify query "<question>"` before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. Read raw files only for lines the graph or an earlier read already located. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.
