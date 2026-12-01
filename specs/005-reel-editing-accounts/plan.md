# Implementation Plan: Редактирование Reels, свои ролики, несколько аккаунтов и расписание

**Branch**: `claude/project-thread-xgzfpf` | **Date**: 2026-12-01 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/005-reel-editing-accounts/spec.md`

## Summary

Фича расширяет готовый Reel и публикацию, не меняя основной конвейер 001–004.

- **Скачивание** (US1): копия файла публикации или сырого клипа (`clips/clip_*.mp4`, уже
  с заменой метаданных) в «Загрузки», без перезаписи и без буфера обмена (R11).
- **Обрезка** (US2): правка отрезка хранится в `publish/edits/clip_NN.json` поверх выбора
  системы; пересобирается один клип теми же функциями `render` → `metadata` → `prepare`.
  Граница по умолчанию прилипает к фразе; длина проверяется по лимитам Reels, а 30–60 с
  дают только предупреждение (R1–R4).
- **Аккаунты** (US3): таблица `ig_accounts` вместо одной строки, токен каждого аккаунта
  под своим ключом keyring, у строки плана `account_id`. План один, ёмкость слота один
  Reel на аккаунт, сбой одного аккаунта не трогает другой (R7).
- **Расписание** (US4): слоты «время + каждый день / дни недели / числа месяца» в `.env`
  (`REELSCLIPPER_SCHEDULE`), точное время у строки плана (`fixed`). Часовой пояс только
  с ПК, поле выбора убирается; старые `PUBLISH_TIMES` читаются как ежедневные слоты (R8,
  R9).
- **Свой ролик** (US5): задача `kind=upload` с одним Reel, тот же конвейер с другим
  поведением этапов: копирование файла, распознавание речи по галочке, один кандидат на
  весь ролик, рефрейм к 9:16 (R10).
- **Баннеры** (US6): библиотека в SQLite и `data_dir/banners/`, на Reel копия параметров;
  PNG накладывается `overlay` с `enable=between`, текст как событие ASS; отпечаток Reel
  учитывает баннеры (R5, R6).

Перед реализацией US2 и US5 нужна поправка конституции III (MAJOR, конституция 2.0.0, отдельный PR через
`/speckit-constitution`): правило 5–10 клипов и обязательная граница фразы относятся к
автоматической нарезке из ссылки; загруженный ролик это задача с одним Reel, а точную
границу владелец может задать явно (R4, R10).

## Technical Context

**Language/Version**: Python 3.12+; интерфейс HTML5, CSS, ES2020 без сборки (как 003)

**Primary Dependencies**: без новых. ffmpeg + libass (обрезка, баннеры, оверлей PNG),
cv2 (рефрейм, кадры), faster-whisper (субтитры своего ролика, локально), keyring
(токены аккаунтов), httpx (Instagram Graph API), platformdirs (`user_downloads_dir`),
bottle + pywebview (окно)

**Storage**: SQLite схема версии 4: `ig_accounts` (вместо `ig_account`), `banners`,
`publications.account_id`, `publications.fixed`, `jobs.kind`; файлы задачи
`publish/edits/clip_NN.json`, `source/upload.json`; `data_dir/banners/*.png`,
`data_dir/uploads/` (временные загрузки), `data_dir/schedule_state.json`; `.env`:
`REELSCLIPPER_SCHEDULE`

**Testing**: pytest. Unit: слоты расписания (дни недели, числа, 29–31, слияние, смена
пояса), прилипание к фразе, проверки обрезки, геометрия баннеров и перекрытий, миграция
схемы 3 → 4 и ключа keyring (подменённый keyring). Интеграция: обрезка одного клипа на
синтетическом видео (длина, субтитры, другие клипы не тронуты, метаданные), баннер PNG и
текст (кадры до и внутри отрезка), свой ролик 16:9 и 9:16, публикатор с двумя
аккаунтами (подменённый API: каждый в свой, пауза одного не держит другой), точное
время. Контракт: CLI (`export`, `trim`, `banners`, `banner`, `ig accounts/default/logout`,
`queue account/at`, `schedule`, `upload`) и HTTP API окна. Playwright smoke (маркер
`gui`, вне CI).

**Target Platform**: macOS 12+ (Apple Silicon), код кроссплатформенный

**Project Type**: desktop-app поверх CLI-пакета (один Python-пакет)

**Performance Goals**: обрезка клипа до 60 с ≤ 2 мин на Mac владельца (SC-002);
скачивание ≤ 10 с (SC-001); свой ролик 60 с без субтитров ≤ 3 мин (SC-006); предпросмотр
границы и баннера одним кадром ffmpeg ≤ 1 с

**Constraints**: токены только в keyring/.env, маскируются (`secrets.mask`); лимиты Reels
(3 с – 15 мин, 300 МБ, суточный лимит на аккаунт) проверяются до загрузки;
опубликованные и публикуемые Reels не меняются; загрузка своего файла потоком, без
base64, до 4 ГБ; правки и баннеры пишутся атомарно; все долгие действия в воркерах
(`heavy.lock`, nice 10)

**Scale/Scope**: один пользователь, до 5 аккаунтов, до 20 слотов, до 5 баннеров на Reel,
десятки баннеров в библиотеке; 3 новых экрана-вкладки в окне, 7 групп команд CLI

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Принцип | Как выполняется в плане | Статус |
|---|---|---|
| I. Сквозной конвейер | Свой ролик идёт по тем же этапам; обрезка и баннеры пересобирают один клип теми же функциями этапов, перезапуск после сбоя продолжает с того же места (атомарные файлы). | PASS |
| II. Локально и бесплатно | Вся обработка локальная (ffmpeg, cv2, faster-whisper). Новых сетевых обращений нет, кроме Graph API для новых аккаунтов. | PASS |
| III. Формат и качество | 9:16, H.264 + AAC, лимиты Reels соблюдаются. **Отклонения**: свой ролик даёт 1 Reel (правило 5–10 клипов), владелец может отключить прилипание к фразе. Решение: поправка III (MAJOR, 2.0.0) до US2/US5, см. Complexity Tracking. | PASS после поправки |
| IV. Метаданные | Каждый новый файл (обрезанный, с баннером, свой ролик, сырой клип при скачивании) проходит `metadata`/`clean_and_check`; тесты сравнивают с исходником (SC-003). | PASS |
| V. Официальные API, секреты | Публикация только Graph API; токен каждого аккаунта в keyring под своим ключом, перенос старого ключа без вывода токена; лимиты проверяются до загрузки на аккаунт. README: права на загружаемые ролики. | PASS |
| VI. Тесты | Новое ядро (слоты, прилипание, баннеры, миграция) unit-тестами, обрезка/баннеры/свой ролик/два аккаунта интеграционными, CLI и API контрактными. ruff, mypy strict, покрытие ядра ≥ 80%. | PASS |
| VII. Наблюдаемость и простота | Новых зависимостей нет. События `edit.trim`, `edit.banners`, `export.done`, `upload.accepted`, `account.added/removed` в журнале задачи или приложения, ошибки одной фразой. | PASS |
| Технологические ограничения | CLI остаётся основным интерфейсом: всё из окна доступно командами (FR-060). | PASS |
| Процесс | Spec Kit; поправка конституции отдельным PR; issue → ветка → PR → review → merge; документация в каждом PR. | PASS |

Повторная проверка после Phase 1: data-model и контракты других нарушений не добавили.

## Project Structure

### Documentation (this feature)

```text
specs/005-reel-editing-accounts/
├── plan.md
├── research.md          # R1–R12
├── data-model.md        # ig_accounts, Publication, ClipEdit, Banner, ScheduleSlot, Job.kind
├── quickstart.md        # проверка на демо и на Mac
├── contracts/
│   ├── cli.md           # export, trim, banners, banner, ig accounts, queue account/at,
│   │                    #   schedule, upload
│   ├── gui-api.md       # /api/.../export, edit, banners, ig, queue, schedule, uploads
│   └── screens.md       # вкладки «Длина», «Баннеры», «Свой ролик», аккаунты, расписание
├── checklists/requirements.md
└── tasks.md             # /speckit-tasks
```

### Source Code (repository root)

```text
src/reelsclipper/
├── models.py            # + ClipEdit, Banner, BannerPlacement, BannerStyle, ScheduleSlot,
│                        #   JobKind; IgAccount + id/is_default; Publication +
│                        #   account_id/fixed; CaptionEntry + account_id; Clip + edited
├── config.py            # schedule (REELSCLIPPER_SCHEDULE), slots из publish_times,
│                        #   timezone только переопределение
├── secrets.py           # токен по аккаунту: instagram:<ig_user_id>, перенос старого ключа
├── store.py             # схема v4: ig_accounts, banners, publications.account_id/fixed,
│                        #   jobs.kind; миграция 3 → 4; CRUD аккаунтов и баннеров
├── core/
│   ├── schedule.py      # iter_slots по ScheduleSlot, слияние, 29–31; разбор «пн,ср 18:00»
│   ├── trim.py          # НОВОЕ: snap_to_phrase, проверка границ и длины
│   └── banners.py       # НОВОЕ: геометрия, перекрытия, фильтры overlay, события ASS
├── adapters/ffmpeg.py   # burn_ass(+overlays), кадр предпросмотра с баннерами
├── edits.py             # НОВОЕ: правки Reel: retrim, баннеры на Reel, пересборка одного клипа
├── banners.py           # НОВОЕ: библиотека баннеров (файлы, проверки PNG)
├── accounts.py          # НОВОЕ: аккаунты: добавить, основной, удалить с переводом плана
├── exports.py           # НОВОЕ: скачивание готового/сырого, имена без перезаписи
├── uploads.py           # НОВОЕ: приём файла, проверка ffprobe, создание задачи upload
├── stages/
│   ├── download.py      # kind=upload: копия файла вместо yt-dlp
│   ├── analyze.py       # kind=upload: распознавание только с галочкой
│   ├── select.py        # kind=upload: один кандидат на весь ролик
│   ├── render.py        # отрезок из ClipEdit; render_one(job, index)
│   ├── metadata.py      # один клип по номеру
│   └── prepare.py       # баннеры в прожиг и отпечаток; account_id в CaptionEntry
├── publisher.py         # клиент и лимиты на аккаунт строки; ёмкость слота по аккаунту;
│                        #   fixed не двигается; пересчёт плана при смене пояса
├── services.py          # обёртки для CLI и окна
├── cli.py               # export, trim, banners, banner, ig accounts/default/logout,
│                        #   queue account/at, schedule, upload
└── gui/
    ├── server.py        # маршруты из contracts/gui-api.md, потоковая загрузка
    ├── demo.py          # два аккаунта, баннеры, слоты, свой ролик
    └── static/          # вкладки «Длина», «Баннеры», свой ролик, аккаунты, расписание

tests/
├── unit/                # test_schedule_slots, test_trim, test_banners_geometry,
│                        # test_store_v4 (миграция, аккаунты, баннеры), test_secrets_accounts
├── integration/         # test_trim_rebuild, test_banners_render, test_upload_pipeline,
│                        # test_publisher_accounts, test_fixed_time
├── contract/            # test_cli_export/trim/banners/accounts/schedule/upload, test_gui_api
└── gui/                 # smoke.js: вкладки редактора и расписание на --demo
```

**Structure Decision**: один пакет, как в 001–004. Чистая логика (слоты, прилипание,
геометрия баннеров) в `core/` без ввода-вывода; сервисные модули верхнего уровня
(`edits`, `banners`, `accounts`, `exports`, `uploads`) общие для CLI и окна; этапы
конвейера получают ветки по `job.kind` и правкам, а не копии.

## Порядок поставки

Фазы, по PR на фазу: Foundational (схема v4, модели, миграция аккаунтов и ключа, слоты в
настройках) → US1 скачивание → US4 расписание и точное время → US3 аккаунты →
поправка конституции III → US2 обрезка → US6 баннеры → US5 свой ролик → Polish
(документация, демо, smoke, приёмка на Mac).

## Complexity Tracking

| Отклонение | Зачем нужно | Почему проще нельзя |
|---|---|---|
| Свой ролик даёт 1 Reel при правиле 5–10 клипов (III) | Ответ владельца: загрузка готового ролика с публикацией | Резать свой готовый ролик на 5–10 частей бессмысленно; отдельный конвейер без этапов дублировал бы рефрейм, метаданные и подготовку |
| Точная граница без прилипания к фразе (III) | Ответ владельца: обрезка с начала и конца, прилипание только по умолчанию | Отрезать заставку или музыку без речи прилипанием невозможно; выключение явное и записывается в правку |
