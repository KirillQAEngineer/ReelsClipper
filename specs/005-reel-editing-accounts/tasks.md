# Tasks: Редактирование Reels, свои ролики, несколько аккаунтов и расписание

**Input**: Design documents from `specs/005-reel-editing-accounts/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: обязательны (конституция VI). В каждой истории тесты пишутся первыми и
должны падать до реализации. Instagram и keyring в тестах подменены.

**Порядок поставки** (plan.md › Порядок поставки), по PR на фазу: Setup + Foundational →
US1 → US4 → US3 → поправка конституции → US2 → US6 → US5 → Polish.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: можно параллельно (разные файлы, нет зависимостей)
- **[Story]**: история из spec.md (US1–US6)

---

## Phase 1: Setup

- [ ] T001 Создать пустые модули с докстрингами и `__all__`: `src/reelsclipper/core/trim.py`, `src/reelsclipper/core/banners.py`, `src/reelsclipper/edits.py`, `src/reelsclipper/banners.py`, `src/reelsclipper/accounts.py`, `src/reelsclipper/exports.py`, `src/reelsclipper/uploads.py`
- [ ] T002 [P] Добавить в `tests/conftest.py` фикстуру подменённого keyring с несколькими ключами (`fake_keyring`) и фабрику второго аккаунта для подменённого Instagram API

---

## Phase 2: Foundational (блокирует все истории)

- [ ] T003 [P] Тесты миграции схемы 3 → 4 в `tests/unit/test_store_v4.py`: строка `ig_account` переходит в `ig_accounts` с `is_default`, у `publications` появились `account_id` и `fixed`, у `jobs` `kind='link'`, таблица `banners` есть, повторное открытие ничего не меняет
- [ ] T004 [P] Тесты переноса токена в `tests/unit/test_secrets_accounts.py`: ключ `instagram` переносится в `instagram:<ig_user_id>` и удаляется только после успешного чтения; `mask` скрывает токены всех аккаунтов
- [ ] T005 Модели в `src/reelsclipper/models.py`: `IgAccount` + `id`, `is_default`, `api_host` (data-model.md › IgAccount.id, IgAccount.is_default, IgAccount.api_host); `Publication` + `account_id`, `fixed` (data-model.md › Publication.account_id, Publication.fixed); `JobKind` и `Job.kind` (data-model.md › Job.kind); `CaptionEntry.account_id` (data-model.md › CaptionEntry.account_id); `Clip.edited` (data-model.md › Clip.edited); `ClipEdit` (data-model.md › ClipEdit.index, ClipEdit.start_s, ClipEdit.end_s, ClipEdit.snap, ClipEdit.banners, ClipEdit.updated_at); `Banner`, `BannerStyle`, `BannerPlacement` (data-model.md › Banner.name, Banner.kind, Banner.image, Banner.text, Banner.style, BannerPlacement.x, BannerPlacement.y, BannerPlacement.width, BannerPlacement.start_s, BannerPlacement.end_s); `ScheduleSlot` (data-model.md › ScheduleSlot.time, ScheduleSlot.kind, ScheduleSlot.days)
- [ ] T006 Схема v4 и миграция в `src/reelsclipper/store.py`: `SCHEMA_VERSION = 4`, таблицы `ig_accounts` и `banners`, колонки `publications.account_id/fixed`, `jobs.kind`; перенос `ig_account`; методы `list_accounts`, `get_account(id)`, `default_account`, `add_or_update_account`, `set_default_account`, `delete_account(id)`; `current_account_key` по основному аккаунту; старые вызовы `get_account()` без id возвращают основной
- [ ] T007 Токены по аккаунту в `src/reelsclipper/secrets.py`: `set_token(token, ig_user_id)`, `get_token(settings, ig_user_id=None)`, `delete_token(ig_user_id)`, `migrate_legacy_token(ig_user_id)`; вызвать перенос при открытии базы после миграции в `src/reelsclipper/services.py`
- [ ] T008 Перевести существующие вызовы аккаунта на основной аккаунт без смены поведения: `src/reelsclipper/services.py`, `src/reelsclipper/publisher.py`, `src/reelsclipper/cli.py`, `src/reelsclipper/gui/server.py`; весь текущий набор тестов зелёный

**Checkpoint**: схема v4, один аккаунт работает как раньше.

---

## Phase 3: User Story 1 - Скачать Reel или сырой клип (P1) MVP

**Goal**: готовый Reel или сырой клип в «Загрузках» в 2 действия.

**Independent Test**: quickstart.md › 1.

- [ ] T009 [P] [US1] Тесты в `tests/integration/test_export.py`: готовый совпадает по sha256 с файлом публикации, сырой это `clips/clip_*.mp4` без надписей, второй экспорт получает « (2)», метаданных исходника нет, `--to` пишет в свою папку
- [ ] T010 [P] [US1] Тесты CLI `export` в `tests/contract/test_cli_export.py` и API `POST .../export`, `POST /api/reveal` (путь вне «Загрузок» и папки задач → 403/422) в `tests/contract/test_gui_api.py`
- [ ] T011 [US1] `src/reelsclipper/exports.py`: `export(job, index, variant, dest=None)`: папка `platformdirs.user_downloads_dir()`, имя `<задача>_<NN>_<reel|raw>.mp4` без перезаписи, проверка метаданных перед копией, событие `export.done` в журнал задачи (research.md R11)
- [ ] T012 [US1] CLI `reelsclipper export <JOB> <N> [--raw] [--to DIR]` в `src/reelsclipper/cli.py` (contracts/cli.md › Скачивание)
- [ ] T013 [US1] Маршруты `POST /api/jobs/<id>/clips/<n>/export` и `POST /api/reveal` (`open -R` на macOS) в `src/reelsclipper/gui/server.py`
- [ ] T014 [US1] Кнопка «Скачать» с меню «Готовый Reel» / «Сырой клип» и плашка «Сохранено … Показать в Finder» в `src/reelsclipper/gui/static/app.js` и `app.css` (contracts/screens.md › карточка Reel)

**Checkpoint**: US1 готова и проверяема отдельно.

---

## Phase 4: User Story 4 - Детальное расписание и точное время (P1)

**Goal**: слоты по дням недели и числам месяца, точное время у Reel, пояс только с ПК.

**Independent Test**: quickstart.md › 4.

- [ ] T015 [P] [US4] Unit-тесты слотов в `tests/unit/test_schedule_slots.py`: каждый день, пн/ср, 1 и 15 числа, 31 число в коротких месяцах пропускается, совпадающие времена сливаются, переход на летнее время, смена пояса меняет расчёт; разбор строк «пн,ср 18:00», «1,15 12:00», «каждый день 09:30» и ошибки
- [ ] T016 [P] [US4] Тесты точного времени в `tests/integration/test_fixed_time.py`: строка `fixed` не двигается при смене слотов и при перестройке плана, прошлое и занятое тем же аккаунтом время отклоняется, догон после выключения публикует с пометкой
- [ ] T017 [P] [US4] Контрактные тесты `schedule show/set`, `queue at` в `tests/contract/test_cli_schedule.py` и `GET/PUT /api/schedule`, `POST /api/queue/<pub>/at`, отсутствие `timezone`/`publish_times` в `/api/settings` в `tests/contract/test_gui_api.py`
- [ ] T018 [US4] `src/reelsclipper/core/schedule.py`: `iter_slots(after, slots, tz)`, `next_slots`/`assign_slots` по `ScheduleSlot` (data-model.md › ScheduleSlot.time, ScheduleSlot.kind, ScheduleSlot.days), `parse_slot`, `format_slot`, предупреждения для 29–31 (research.md R8)
- [ ] T019 [US4] Настройки в `src/reelsclipper/config.py` и `src/reelsclipper/envfile.py`: `schedule` из `REELSCLIPPER_SCHEDULE` (1–20 слотов), без него слоты `daily` из `REELSCLIPPER_PUBLISH_TIMES` (FR-034); запись слотов в `.env`; окно больше не пишет `REELSCLIPPER_TIMEZONE` и убирает его при сохранении (research.md R9)
- [ ] T020 [US4] Публикатор в `src/reelsclipper/publisher.py`: слоты по `settings.schedule`, строки `fixed` (data-model.md › Publication.fixed) не двигаются, `set_fixed_time`/`back_to_slots`, пересчёт нефиксированных строк при смене пояса (`data_dir/schedule_state.json`)
- [ ] T021 [US4] CLI `schedule show/set`, `queue at <pub> "<ДД.ММ.ГГГГ ЧЧ:ММ>" | --slot`, пометка «точно» в `queue list` в `src/reelsclipper/cli.py`
- [ ] T022 [US4] API `GET/PUT /api/schedule`, `POST /api/queue/<pub>/at`, `tz` в `/api/queue`, убрать `timezone`/`publish_times` из `/api/settings` в `src/reelsclipper/gui/server.py`
- [ ] T023 [US4] Окно: «Настройки › Расписание» (слоты, пн–вс, сетка 1–31, пояс ПК, ближайшие 14 дат), «Точное время…» и «Вернуть в слоты» в плане, строка часового пояса над планом в `src/reelsclipper/gui/static/app.js` и `app.css`

**Checkpoint**: план по слотам совпадает с календарём (SC-005).

---

## Phase 5: User Story 3 - Несколько аккаунтов и выбор аккаунта у Reel (P1)

**Goal**: N аккаунтов, общий план, каждый Reel в свой аккаунт.

**Independent Test**: quickstart.md › 3.

- [ ] T024 [P] [US3] Тесты сервиса аккаунтов в `tests/unit/test_accounts.py`: добавление второго, повторный вход обновляет токен без дубля, смена основного, удаление с Reels в плане без решения → `AccountInUse`, с `move_to` и `unqueue`, удаление убирает токен, новый аккаунт получает «Стандартный» шаблон
- [ ] T025 [P] [US3] Тесты публикатора в `tests/integration/test_publisher_accounts.py`: два Reel в один слот на разные аккаунты публикуются оба, каждый своим токеном; истёкший токен одного аккаунта ставит на паузу только его строки; суточный лимит считается на аккаунт
- [ ] T026 [P] [US3] Контрактные тесты `ig accounts/default/logout`, `queue add --account`, `queue account` в `tests/contract/test_cli_accounts.py` и `GET /api/ig`, `POST /api/ig/<aid>/default`, `DELETE /api/ig/<aid>`, `PUT .../clips/<n>/account`, `POST /api/queue/<pub>/account` в `tests/contract/test_gui_api.py`; токен не встречается ни в одном ответе и логе
- [ ] T027 [US3] `src/reelsclipper/accounts.py`: `add(settings, token, ig_user_id?)` через `/me`, `set_default`, `remove(id, move_to?, unqueue?)`, `view` без токена (research.md R7; data-model.md › IgAccount.ig_user_id, IgAccount.status, IgAccount.is_default)
- [ ] T028 [US3] `src/reelsclipper/publisher.py`: `IgClient` и токен по `Publication.account_id` (data-model.md › Publication.account_id; NULL = основной), ёмкость слота один Reel на аккаунт, пауза и лимиты на аккаунт
- [ ] T029 [US3] Выбор аккаунта у Reel: `CaptionEntry.account_id` (data-model.md › CaptionEntry.account_id) в `src/reelsclipper/services.py`, перенос в строку плана при `queue_add`, подсказка о шаблоне другого аккаунта (`template_hint`)
- [ ] T030 [US3] CLI `ig login` (добавляет или обновляет), `ig accounts`, `ig default`, `ig logout <acc> [--move-to|--unqueue]`, `ig status [acc]`, `queue add --account`, `queue account` в `src/reelsclipper/cli.py`
- [ ] T031 [US3] API аккаунтов и выбора аккаунта в `src/reelsclipper/gui/server.py` (contracts/gui-api.md › Аккаунты)
- [ ] T032 [US3] Окно: список аккаунтов, «Добавить аккаунт», «Сделать основным», «Удалить» с выбором перевода; выбор аккаунта в карточке Reel и в строке плана в `src/reelsclipper/gui/static/app.js`

**Checkpoint**: SC-004 на подменённом API.

---

## Phase 6: Поправка конституции (блокирует US2 и US5)

- [ ] T033 `/speckit-constitution`: принцип III (MINOR): «5–10 клипов и граница фразы обязательны для автоматической нарезки из ссылки; загруженный ролик даёт задачу с одним Reel; точную границу владелец может задать явно» в `.specify/memory/constitution.md`, отдельный PR

---

## Phase 7: User Story 2 - Подрезать или удлинить Reel (P1)

**Goal**: сдвиг начала и конца в пределах исходника с пересборкой одного Reel.

**Independent Test**: quickstart.md › 2.

- [ ] T034 [P] [US2] Unit-тесты в `tests/unit/test_trim.py`: `snap_to_phrase` к ближайшей паузе ≥ 0,25 с, упор в начало и конец исходника, длина вне 3 с – 15 мин → ошибка, вне 30–60 с → предупреждение, сдвиг момента обложки
- [ ] T035 [P] [US2] Интеграционные тесты в `tests/integration/test_trim_rebuild.py` на синтетическом видео: +5 с в конце и +3 с в начале дают длину ~44 с, субтитры по словам нового отрезка, другие Reels не перекодированы (mtime), описание и «Публиковать» сохранились, метаданные новые, `--reset` возвращает отрезок системы, опубликованный Reel не обрезается
- [ ] T036 [P] [US2] Контрактные тесты `trim` в `tests/contract/test_cli_trim.py` и `GET .../edit`, `POST .../trim/preview`, `PUT/DELETE .../edit` в `tests/contract/test_gui_api.py`
- [ ] T037 [US2] `src/reelsclipper/core/trim.py`: `snap_to_phrase(words, t)`, `check_bounds(start, end, source_s)` по data-model.md › ClipEdit.start_s, ClipEdit.end_s, ClipEdit.snap
- [ ] T038 [US2] Пересборка одного клипа: `render_one(job, index)` с отрезком из `ClipEdit` в `src/reelsclipper/stages/render.py`, `metadata` одного клипа в `src/reelsclipper/stages/metadata.py`, `prepare` одного клипа в `src/reelsclipper/stages/prepare.py`; `Clip.edited` (data-model.md › Clip.edited) включает проверку длины по лимитам Reels (research.md R2, R3)
- [ ] T039 [US2] `src/reelsclipper/edits.py`: `load_edit`, `retrim(job, index, start, end, snap)`, `reset`, блокировка опубликованных и публикуемых (`EditLocked`), запуск в воркере, событие `edit.trim`
- [ ] T040 [US2] CLI `trim` в `src/reelsclipper/cli.py` (contracts/cli.md › Обрезка)
- [ ] T041 [US2] API правки и предпросмотра границ (кадры на границах одним ffmpeg-кадром) в `src/reelsclipper/gui/server.py`
- [ ] T042 [US2] Окно: вкладка «Длина» в редакторе Reel: шкала исходника с ручками и засечками фраз, поля, ±1 с, «Прилипать к фразам», кадры на границах, длина и предупреждения, «Вернуть как было» в `src/reelsclipper/gui/static/app.js` и `app.css`

---

## Phase 8: User Story 6 - Рекламные баннеры (P2)

**Goal**: PNG или текстовая плашка на отрезке Reel, библиотека баннеров.

**Independent Test**: quickstart.md › 6.

- [ ] T043 [P] [US6] Unit-тесты в `tests/unit/test_banners_geometry.py`: прямоугольник по долям кадра, пересечение с зоной заголовка и субтитров, фильтр `overlay` с `enable=between`, событие ASS текстовой плашки, отрезок вне длины Reel → ошибка, больше 5 баннеров → ошибка
- [ ] T044 [P] [US6] Интеграционные тесты в `tests/integration/test_banners_render.py`: PNG виден на 7 с и не виден на 3 с, прозрачность сохраняется, плашка весь ролик, удаление из библиотеки не меняет Reel, отпечаток меняется только у Reel с баннером
- [ ] T045 [P] [US6] Контрактные тесты `banners`/`banner` в `tests/contract/test_cli_banners.py` и `/api/banners*`, `.../banners/preview` в `tests/contract/test_gui_api.py`
- [ ] T046 [US6] `src/reelsclipper/core/banners.py`: геометрия, перекрытия, фильтры и события ASS (research.md R5; data-model.md › BannerPlacement.x, BannerPlacement.y, BannerPlacement.width, BannerPlacement.start_s, BannerPlacement.end_s)
- [ ] T047 [US6] Библиотека в `src/reelsclipper/banners.py` и `src/reelsclipper/store.py`: добавить картинку (проверка PNG, размер и сторона по data-model.md › Banner.image), добавить текст (data-model.md › Banner.text, Banner.style), список, удаление с очисткой файла без ссылок (research.md R6)
- [ ] T048 [US6] Прожиг баннеров: `burn_ass(..., overlays)` в `src/reelsclipper/adapters/ffmpeg.py`, баннеры и отпечаток в `src/reelsclipper/stages/prepare.py`, `PublishAsset.banners`; баннеры на Reel в `src/reelsclipper/edits.py` (`set_banners`, событие `edit.banners`)
- [ ] T049 [US6] CLI `banners list/add-image/add-text/delete`, `banner put/remove/list` в `src/reelsclipper/cli.py`
- [ ] T050 [US6] API библиотеки и предпросмотра кадра с баннерами в `src/reelsclipper/gui/server.py`
- [ ] T051 [US6] Окно: вкладка «Баннеры»: библиотека, добавление картинки и текста, перетаскивание и размер на кадре, отрезок времени, список на Reel, предупреждения в `src/reelsclipper/gui/static/app.js` и `app.css`

---

## Phase 9: User Story 5 - Загрузить свой ролик (P2)

**Goal**: свой файл → задача с одним Reel 9:16, редактирование и публикация.

**Independent Test**: quickstart.md › 5.

- [ ] T052 [P] [US5] Интеграционные тесты в `tests/integration/test_upload_pipeline.py`: 16:9 → 1080×1920 с объектом в кадре, 9:16 масштабируется, галочка «Субтитры» даёт субтитры, без галочек нет субтитров и заголовка, ролик без звука с «Субтитрами» собирается с пояснением, метаданных исходного файла нет, описание по шаблону аккаунта
- [ ] T053 [P] [US5] Тесты отказа до обработки в `tests/unit/test_uploads.py`: не видео, повреждён, короче 3 с, длиннее 15 мин, больше 4 ГБ
- [ ] T054 [P] [US5] Контрактные тесты `upload` в `tests/contract/test_cli_upload.py` и потоковой `POST /api/uploads`, `POST /api/jobs/upload`, `DELETE /api/uploads/<id>` в `tests/contract/test_gui_api.py`
- [ ] T055 [US5] `src/reelsclipper/uploads.py`: приём потоком в `data_dir/uploads/`, проверка ffprobe, создание задачи `kind=upload` (data-model.md › Job.kind) с `source/upload.json`, очистка загрузок старше суток (research.md R10)
- [ ] T056 [US5] Ветки этапов по `job.kind`: копия файла в `src/reelsclipper/stages/download.py`, распознавание по галочке в `src/reelsclipper/stages/analyze.py`, один кандидат на весь ролик в `src/reelsclipper/stages/select.py`, лимиты числа и длины клипов не применяются в `src/reelsclipper/models.py`, пустой хук без галочки в `src/reelsclipper/stages/prepare.py`
- [ ] T057 [US5] Публикация сразу, в очередь или в точное время после обработки в `src/reelsclipper/services.py` (переиспользует US3, US4)
- [ ] T058 [US5] CLI `upload` в `src/reelsclipper/cli.py` (contracts/cli.md › Свой ролик)
- [ ] T059 [US5] API загрузки и создания задачи в `src/reelsclipper/gui/server.py`
- [ ] T060 [US5] Окно: «Загрузить свой ролик» в форме новой задачи, полоса загрузки, галочки, аккаунт, шаблон, способ публикации; метка «Свой ролик» в списке задач в `src/reelsclipper/gui/static/app.js`

---

## Phase 10: Polish & Cross-Cutting

- [ ] T061 [P] Демо: два аккаунта, баннеры в библиотеке, слоты, задача «Свой ролик», правленный Reel в `src/reelsclipper/gui/demo.py`
- [ ] T062 [P] Playwright smoke вкладок «Длина», «Баннеры», «Расписание» и аккаунтов на `--demo` в `tests/gui/smoke.js`
- [ ] T063 [P] Документация: README (новые команды, права на загружаемые ролики), `docs/architecture.md` (модули, схема v4, иерархия папок), статус 005
- [ ] T064 Проверка SC-003 по всем новым файлам: общий тест метаданных для экспорта, обрезки, баннеров и своего ролика в `tests/integration/test_metadata_005.py`
- [ ] T065 ruff, mypy strict, покрытие ядра ≥ 80%, `graphify update .`
- [ ] T066 Приёмка на Mac владельца по quickstart.md, итоги в `specs/005-reel-editing-accounts/checklists/acceptance.md`

---

## Dependencies & Execution Order

- Setup → Foundational (T003–T008) блокирует всё.
- US1 и US4 независимы после Foundational. US3 опирается на Foundational (аккаунты) и
  на US4 (ёмкость слота и точное время по аккаунту).
- T033 (поправка конституции) блокирует US2 и US5.
- US6 опирается на US2 (`edits.py`, пересборка одного клипа).
- US5 опирается на US2 (редактирование своего Reel), US3 и US4 (аккаунт, точное время).
- Внутри истории: тесты → ядро → сервис → CLI → API → окно.

## Parallel Example: User Story 4

```text
T015 tests/unit/test_schedule_slots.py
T016 tests/integration/test_fixed_time.py
T017 tests/contract/test_cli_schedule.py + test_gui_api.py
```

## Parallel Example: User Story 6

```text
T043 tests/unit/test_banners_geometry.py
T044 tests/integration/test_banners_render.py
T045 tests/contract/test_cli_banners.py
```

## Implementation Strategy

1. MVP: Setup + Foundational + US1 (скачивание): виден результат с первого PR.
2. Затем US4 и US3: план публикаций по-новому и второй аккаунт.
3. Поправка конституции, затем US2 и US6 (редактирование видео).
4. US5 (свой ролик) поверх готового редактирования, аккаунтов и точного времени.
5. Polish и приёмка на Mac.
