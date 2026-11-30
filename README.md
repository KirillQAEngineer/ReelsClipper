# ReelsClipper

Автоматическая нарезка Reels (9:16) из длинных роликов по ссылке.

Статус: фича 001 реализована. Работает `reelsclipper run <ссылка>`: 5–10 клипов 9:16 с новыми метаданными и отчётом, автоматически или с ручным выбором моментов (`--pick`). После сбоя та же команда продолжает с незавершённого этапа. Приёмка на ПК владельца пройдена ([`acceptance.md`](specs/001-link-to-clips/checklists/acceptance.md)).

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
| 001 | От ссылки до готовых клипов: загрузка, поиск моментов, 5–10 клипов 9:16, замена метаданных, отчёт | готова, принята | [`spec.md`](specs/001-link-to-clips/spec.md), [`plan.md`](specs/001-link-to-clips/plan.md), [`tasks.md`](specs/001-link-to-clips/tasks.md), [`quickstart.md`](specs/001-link-to-clips/quickstart.md) |
| 002 | Публикация Reels в Instagram по расписанию: вшитые субтитры, обложка с заголовком, описание, очередь и догон пропущенного | готово в коде (US1–US3); приёмка на ПК владельца отложена до GUI | [`spec.md`](specs/002-instagram-publishing/spec.md), [`plan.md`](specs/002-instagram-publishing/plan.md), [`tasks.md`](specs/002-instagram-publishing/tasks.md), [`quickstart.md`](specs/002-instagram-publishing/quickstart.md) |
| 003 | Минималистичное приложение для Mac: окно с задачами, клипами, подготовкой, очередью публикаций, входом в Instagram и настройками | реализовано (US1–US5); совместная приёмка 001+002+003 на Mac впереди | [`spec.md`](specs/003-desktop-gui/spec.md), [`plan.md`](specs/003-desktop-gui/plan.md), [`tasks.md`](specs/003-desktop-gui/tasks.md), [`quickstart.md`](specs/003-desktop-gui/quickstart.md) |
| 004 | Шаблоны публикаций по аккаунтам: формула описания и заголовка, стиль обложки, полный предпросмотр, автозаполнение новых нарезок | задачи | [`spec.md`](specs/004-publication-templates/spec.md), [`plan.md`](specs/004-publication-templates/plan.md), [`tasks.md`](specs/004-publication-templates/tasks.md) |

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

Продукт:

```bash
git clone https://github.com/KirillQAEngineer/ReelsClipper && cd ReelsClipper
uv sync                      # Python 3.12 + зависимости из uv.lock
cp .env.example .env         # настройки REELSCLIPPER_* (по желанию)
ollama pull qwen2.5:3b       # локальная LLM (необязательно: без неё оценка эвристикой)
uv run reelsclipper doctor   # проверка ffmpeg, Ollama, моделей, места на диске
uv run reelsclipper run "https://youtu.be/..."
```

Приложение для Mac (фича 003): `uv run reelsclipper app install` кладёт `ReelsClipper.app`
в `~/Applications` (запускается из Launchpad или Dock). В окне четыре раздела: «Задачи»
(вставить ссылку, «Нарезать», этапы с оценкой времени, клипы с плеером, выбор моментов,
подготовка Reels и правка описаний), «Публикации» (план очереди, перенос, «Опубликовать
сейчас», автопубликация вкл/выкл), «Instagram» (подключение по ключу, ключ хранится в
Keychain) и «Настройки» (время публикаций, хэштеги, папка задач, модель речи, проверка
окружения). Тяжёлая работа идёт в фоне с пониженным приоритетом и не прерывается при
закрытии окна. Без установки: `uv run reelsclipper gui`; в браузере `--browser`,
демо-данные `--demo`. Всё, что делает окно, доступно и командами ниже.

Reels для Instagram (фича 002): после нарезки этап «Подготовка» кладёт в
`publish/` папки задачи Reels с крупными субтитрами по 2–4 слова, заголовком-хуком в первые
2 с (он же обложка) и описанием с хэштегами (Qwen 3B, без Ollama шаблон). Постоянные
хэштеги: `REELSCLIPPER_HASHTAGS=reels,подкаст`. Посмотреть или поправить текст клипа:
`reelsclipper caption last 2`, `... --hook "Новый хук" --text "Своё описание" --tags a,b`
(пересобирается только этот клип). Для задач, сделанных до обновления:
`reelsclipper stage prepare <id>`.

Публикация (фича 002, US2): один раз `reelsclipper ig login` (токен из панели приложения
Meta вводится скрыто и хранится в Keychain; подходит и ключ EAA… через Facebook Login, например
бессрочный ключ системного пользователя бизнес-портфеля, при необходимости с
`--ig-user-id`), потом `reelsclipper queue add last`: Reels
встают в очередь по одному в день в 18:00 (`REELSCLIPPER_PUBLISH_TIMES=12:00,18:00` для
двух). План: `reelsclipper queue`, перенос `queue move 12 "05.12 19:30"`, сразу
`queue now 12`. Публикует `reelsclipper publish --due`; чтобы он запускался сам каждые
5 минут, один раз `reelsclipper scheduler install` из папки проекта (там `.env`;
`--dry-run` покажет конфигурацию, `scheduler status` последний проход и ближайшую
публикацию). Если ПК был выключен, пропущенное выходит после включения по одному раз в
час, остальной план сдвигается. `REELSCLIPPER_AUTO_QUEUE=true` ставит задачу в очередь
сразу после нарезки.

Выбрать моменты самому: `run --pick` покажет таблицу кандидатов (№, время, длина, оценка,
уверенность, причина) и спросит номера, например `1,3,5-8` (Enter = лучшие N). Без
терминала задача ждёт выбора (код 3), выбор потом: `reelsclipper pick <id|папка|last>
--select 1,3,5-8`, `--default` или `--from-file` (флаги `selected` в `candidates.json`).
Выбрать можно от 5 до 10 клипов; повторный `pick` в готовой задаче пересобирает клипы.

Если запуск прервался (Ctrl+C, сбой, нет места), повтори ту же команду: задача найдётся по
ролику (любая форма ссылки), загрузка и готовые клипы не повторяются. Готовая задача
печатает `Задача уже готова: <путь>`; `--new` создаёт новую. Другие команды:
`reelsclipper status [id|last] [--json]` (этапы со временем и причина ошибки),
`reelsclipper jobs [--limit 20]`, `reelsclipper stage <этап> <id> [--force]`.

Нужен ffmpeg в PATH. Модели Whisper и YuNet скачиваются в кэш при первом запуске.
Результат: папка задачи в `~/Videos/ReelsClipper/<id>/` с `clips/clip_NN_<hex>.mp4`,
`report.md` и `report.json`; последняя строка вывода это путь к клипам. Коды выхода:
0 успех, 1 ошибка этапа, 2 неверные аргументы, настройки или выбор, 3 задача ждёт выбора, 4 ссылка отклонена
(плейлист, эфир, короче 5 мин, длиннее 3 ч, недоступна), 130 прервано Ctrl+C. Проверки как в CI:

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy src
uv run pytest -m "not models and not instagram and not gui" --cov=reelsclipper.core --cov-fail-under=80
uv run pytest -m gui          # smoke окна в браузере, нужен node с Playwright
```

С настоящими моделями (нужен запущенный Ollama; модели Whisper и YuNet скачаются в кэш):
`uv run pytest -m models -s`, свой ролик с речью через `REELSCLIPPER_TEST_VIDEO=/путь.mp4`.

Инструменты Spec Kit и graphify:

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
.github/workflows/ci.yml          CI: ruff, mypy, pytest + покрытие core/
pyproject.toml, uv.lock           пакет reelsclipper и зависимости
.env.example        все настройки REELSCLIPPER_* с комментариями
src/reelsclipper/   код приложения (см. docs/architecture.md); gui/ окно (фича 003)
scripts/            иконка приложения, замер нагрузки окна
tests/              unit, contract, integration; фикстуры ffmpeg и фейки
docs/               архитектура, взаимодействие, CI/CD
specs/NNN-<фича>/   спецификации фич: spec.md, plan.md, research.md, data-model.md,
                    contracts/, quickstart.md, checklists/, tasks.md
```
