# Implementation Plan: Публикация Reels в Instagram по расписанию

**Branch**: `claude/project-thread-oqf1xv` | **Date**: 2026-11-30 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/002-instagram-publishing/spec.md`

## Summary

Готовые клипы фичи 001 превращаются в опубликованные Reels. Новый этап задачи `prepare`
делает из каждого клипа Reel: вшивает крупные субтитры по 2–4 слова из уже готового
транскрипта, накладывает заголовок-хук на первые 2 с (этот кадр становится обложкой) и
пишет описание с хэштегами локальной Qwen2.5 3B с шаблоном про запас. Метаданные
проверяются так же, как в 001. Подготовленная задача встаёт в общую очередь со слотами
по расписанию (по умолчанию 1 Reel в день в 18:00). Планировщик ОС каждые 5 минут
запускает короткий проход `reelsclipper publish --due`, который публикует то, что пора,
через Instagram API with Instagram Login: resumable upload файла прямо с ПК,
`thumb_offset` для обложки, конечный автомат в SQLite против дублей, повторы, догон
пропущенного и уведомления.

## Technical Context

**Language/Version**: Python 3.12+ (как в 001)

**Primary Dependencies**: всё из 001 плюс `httpx` (Graph API, уже транзитивно через
`ollama`, объявляем явно) и `keyring` (Keychain / Credential Manager / Secret Service для
токена). Шрифт Montserrat ExtraBold (OFL) в пакете. ffmpeg должен быть собран с libass.

**Storage**: SQLite из 001 + таблицы `ig_account`, `publications`; файлы этапа `prepare`
в `publish/` папки задачи; токен в системном хранилище секретов

**Testing**: pytest; синтетические ролики из фикстур 001; `FakeInstagram` с внедрением
сбоев; `httpx.MockTransport` для адаптера; фиктивные часы для расписания; маркер
`instagram` для ручной боевой публикации на ПК владельца

**Target Platform**: ПК владельца (основной: MacBook Air 15, Apple Silicon, macOS);
Windows и Linux поддерживаются планировщиком ОС тем же контрактом

**Project Type**: CLI-приложение (один Python-пакет), как в 001

**Performance Goals**: подготовка одного клипа ≤ 2 мин на MacBook Air (кодирование
60 с 1080×1920 ~40–60 с, LLM ~10–20 с); проход `publish --due` без работы < 1 с;
публикация одного Reel ≤ 5 мин после слота

**Constraints**: текст, звук и видео не уходят во внешние AI-сервисы; в Instagram уходит
только готовый Reel и описание; ffmpeg с пониженным приоритетом и половиной ядер; ничего
не висит в памяти между публикациями; токен не попадает в git, логи, отчёты, уведомления

**Scale/Scope**: один аккаунт, 1–3 публикации в день, очередь до сотен клипов

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Принцип | Как выполняется в плане | Статус |
|---|---|---|
| I. Сквозной конвейер | `prepare` это отдельный модуль `stages/prepare.py` с входом `reelsclipper stage prepare`; публикация это отдельный модуль `publisher.py` с входом `reelsclipper publish --due`, идемпотентный по конечному автомату (R9), повторный запуск не дублирует публикации. Ручная правка описания опциональна. | PASS |
| II. Локально и бесплатно | Субтитры, хук и описание делаются на ПК (транскрипт 001, локальный Ollama). Instagram API бесплатен. Расписание ведёт ОС, пропущенное догоняется (R7, R8), как требует принцип. | PASS |
| III. Формат и качество | Reel остаётся 1080×1920 H.264+AAC MP4, ограничения Reels (3 с–15 мин, ≤ 300 МБ, 23–60 fps, closed GOP) проверяются до загрузки. | PASS |
| IV. Метаданные (NON-NEGOTIABLE) | Перекодированный Reel проходит ту же перепаковку и автопроверку, что клипы 001; брак не публикуется; тест сравнивает исходник и Reel. | PASS |
| V. Официальные API, права, секреты | Только Instagram API with Instagram Login (R1). Токен в keyring, `.env` только запасной вариант, `.env.example` без значений; маскирование в логах и тест на утечку (R11). Лимиты API проверяются до загрузки (R10). | PASS |
| VI. Тестирование | Юнит-тесты ядра (`subtitles`, `caption`, `schedule`, `publish_state`) до кода, интеграционный `prepare` на синтетическом ролике, публикация и догон с фейковым Instagram без сети, сбои в каждой точке; CI ruff, mypy, pytest, покрытие `core/` ≥ 80%. | PASS |
| VII. Наблюдаемость и простота | Статус каждой публикации в базе и отчёте, `publish.log` JSONL, уведомления на каждое событие (FR-025). Нет демона, веб-сервера и библиотеки расписаний: планировщик ОС + чистая функция. | PASS |
| Технологические ограничения | Python 3.12, uv, ffmpeg, Ollama, SQLite, CLI, конфиг `REELSCLIPPER_*`. Публикация через Instagram Graph API, уведомления на ПК (канал из 001). | PASS |

Повторная проверка после Phase 1: нарушений нет. Новые зависимости и решения обоснованы
в Complexity Tracking.

## Project Structure

### Documentation (this feature)

```text
specs/002-instagram-publishing/
├── plan.md              # этот файл
├── research.md          # Phase 0: API Instagram, обложка, субтитры, LLM, расписание, дубли
├── data-model.md        # Phase 1: PublishAsset, IgAccount, Publication, переходы
├── quickstart.md        # Phase 1: подключение аккаунта и сценарии приёмки
├── contracts/
│   ├── cli.md           # новые команды, коды выхода, уведомления, настройки
│   └── job-folder.md    # папка publish/ и файлы в data_dir
├── checklists/requirements.md
└── tasks.md             # Phase 2: /speckit-tasks
```

### Source Code (repository root)

```text
src/reelsclipper/
├── assets/fonts/            # Montserrat-ExtraBold.ttf + OFL.txt
├── cli.py                   # + caption, ig, queue, publish, scheduler; stage prepare
├── config.py                # + PUBLISH_TIMES, TIMEZONE, CATCHUP_GAP_MIN, AUTO_QUEUE,
│                            #   HASHTAGS, IG_API_VERSION, IG_ACCESS_TOKEN
├── models.py                # + Stage.PREPARE, PublishAsset, Captions, IgAccount,
│                            #   Publication, PublicationStatus
├── store.py                 # + таблицы ig_account, publications, миграция схемы
├── pipeline.py              # + prepare в порядке этапов, автопостановка в очередь
├── publisher.py             # проход publish --due: блокировка, токен, восстановление,
│                            #   догон, публикация, отчёты, уведомления
├── secrets.py               # keyring + фолбэк на .env, маскирование токена в логах
├── osscheduler.py           # LaunchAgent / systemd timer / schtasks: install, uninstall, status
├── core/
│   ├── subtitles.py         # фрагменты 2–4 слова, тайминг, перенос строк, ASS
│   ├── caption.py           # валидация ответа LLM, шаблон, хэштеги, лимиты Instagram
│   ├── schedule.py          # слоты, постановка в очередь, догон, перенос
│   ├── publish_state.py     # переходы статусов публикации, решение при восстановлении
│   └── reels_limits.py      # проверки требований Reels до загрузки
├── adapters/
│   ├── ffmpeg.py            # + burn_ass (nice, threads), extract_frame
│   ├── llm.py               # + caption() со своей JSON-схемой
│   └── instagram.py         # Graph API: me, refresh, create container, upload, status,
│                            #   publish, permalink, recent media, publishing limit
└── stages/
    ├── prepare.py           # captions.json → ASS → Reel → remux+проверка → cover
    └── report.py            # + хук, описание, источник, статус публикации

tests/
├── fakes.py                 # + FakeLLM.caption, FakeInstagram (сбои по точкам)
├── unit/                    # core/subtitles, caption, schedule, publish_state,
│                            #   reels_limits; secrets (маскирование); instagram (MockTransport);
│                            #   osscheduler (генерация plist/unit/schtasks)
├── contract/                # CLI caption/ig/queue/publish/scheduler, схема report
└── integration/             # prepare на синтетическом ролике; публикация, повторы,
                             #   догон, пауза токена, без дублей; test_real_instagram (маркер)

.env.example                 # + переменные публикации без значений
docs/architecture.md         # + этап prepare, публикация, планировщик, хранение токена
```

**Structure Decision**: тот же пакет и то же деление `core/` / `adapters/` / `stages/`.
Публикация не этап задачи, потому что идёт по клипам и по времени, а не один раз на
задачу; поэтому она в отдельном модуле `publisher.py`, а состояние в таблице
`publications`. Подготовка это обычный этап задачи.

## Delivery

Одна PR на фазу задач, как в 001: Setup + Foundational, US1 (подготовка, MVP: Reels
можно выкладывать руками), US2 (аккаунт, очередь, публикация), US3 (догон и планировщик
ОС), Polish. Боевая проверка публикации на ПК владельца через Remote Control в конце.

## Complexity Tracking

Нарушений конституции нет. Обоснование новых зависимостей и решений (принцип VII):

| Решение | Зачем нужно | Почему проще не подходит |
|---|---|---|
| `keyring` | FR-012, FR-013: токен продлевается каждые ~30 дней, новый надо сохранить | Переписывать `.env` из программы хрупко и рискованно (потеря файла = потеря доступа); хранилище ОС штатно и разрешено конституцией |
| Шрифт в пакете (~200 КБ, OFL) | FR-002, FR-003: одинаковые крупные субтитры с кириллицей на любой ОС | Системные шрифты разные на macOS, Windows и Linux, а на голом Linux может не быть кириллицы |
| Планировщик ОС вместо демона | FR-021: ничего не держать в памяти, переживать сон и перезагрузку | Постоянный процесс тратит память и сам должен ловить сон; APScheduler это лишняя зависимость ради того, что ОС уже умеет |
| `thumb_offset` + хук в кадре вместо отдельной обложки | FR-004, FR-014 | `cover_url` требует публичный хостинг картинки |
