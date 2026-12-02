# ReelsClipper

Автоматическая нарезка Reels (9:16, 5-10 клипов) из длинного ролика по ссылке, с заменой метаданных.

## Правила работы

- Общение с владельцем: по-русски, на «ты», кратко, без эмодзи.
- Конституция `docs/constitution.md` (3.0.0) главнее любого скилла, ADR и тикета.
- Новая работа: `/grill-me` → `/to-spec` → `/to-tickets` → `/implement`. Каждый тикет — отдельный issue, ветка и PR по цепочке проекта.
- Любое изменение в `main` только через issue -> ветка -> Pull Request -> code review -> merge. Прямой пуш в `main` запрещён.
- Цепочка PR: разработка → `test-runner` → `code-reviewer` → `docs-sync` → CI зелёный → ревью → squash merge.
- Каждый PR обновляет документацию (`README.md`, `docs/`): архитектура, иерархия папок, способы взаимодействия, CI/CD. `docs/specs/` — архив только для чтения.
- Прошлая работа: сначала `HANDOFF.md`, затем `docs/specs/README.md` и `GLOSSARY.md`. Полную спеку старой фичи открывать, только если задача её затрагивает. Если есть `graphify-out/`, сначала спрашивать граф.
- Не запускать `implement-spec` и не плодить параллельных субагентов без запроса владельца.
- Handoff: `/handoff save` (скилл владельца уровня пользователя, не в репо; файл `HANDOFF.md` в файлах проекта) в конце этапа, перед сменой задачи и когда контекст заполнен наполовину; посреди незаконченного шага не сохранять. /clear и /compact запускает только владелец. После этапа тред останавливается, следующий этап делает новый тред: он начинает с `/handoff` и берёт задачи из `HANDOFF.md`.
- Уведомлять владельца, когда задача закончена или нужен его ответ.
- graphify в каждом проекте (см. ниже).
- Незамеченный баг кратко упоминать в конце ответа.
- Любой новый плагин или скилл с GitHub проверять на безопасность и адаптировать, чтобы он не конфликтовал с уже установленными и с этими правилами.
- Не додумывать: если не хватает контекста, спрашивать.
- Если правило владельца противоречит скиллу Мэтта Покока, побеждает правило владельца: правится скилл (пометка `<!-- Адаптировано для ReelsClipper -->` в его SKILL.md), а не правило.

## Инструменты

- skills Мэтта Покока (github.com/mattpocock/skills, коммит fe3b143): только `grill-me`, `grilling`, `grill-with-docs`, `domain-modeling`, `to-spec`, `to-tickets`, `implement`, `triage`, `diagnosing-bugs`, `setup-matt-pocock-skills`. Вместо их `tdd` и `code-review` работают агенты `test-runner` и `code-reviewer`, вместо их `handoff` — свой `/handoff`.
- Агенты `.claude/agents/`: `test-runner`, `code-reviewer`, `docs-sync`, `ci-optimizer` (когда CI заметно замедлился).
- graphify (`pip install graphifyy`): скилл `.claude/skills/graphify`, хуки в `.claude/settings.json`. Хуки молча пропускаются, если `graphify` не установлен. Граф (`graphify-out/`) не коммитится, строится командой `graphify update .`.

## Agent skills

### Issue tracker

GitHub Issues этого репо через `gh api` (REST). See `docs/agents/issue-tracker.md`.

### Triage labels

Пять ролей по умолчанию: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix` (плюс категории `bug`, `enhancement`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` в корне, ADR в `docs/adr/`, конституция `docs/constitution.md`. See `docs/agents/domain.md`.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- When graphify-out/graph.json exists, run `graphify query "<question>"` before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. Read raw files only for lines the graph or an earlier read already located. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.
