---

description: "Задачи реализации фичи 004 «Шаблоны публикаций для аккаунтов»"
---

# Tasks: Шаблоны публикаций для аккаунтов

**Input**: Design documents from `specs/004-publication-templates/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: обязательны (конституция, принцип VI). Ядро шаблонов, хранение, `prepare`,
очередь, CLI и HTTP API тестируются pytest в CI. Интерфейс проверяется Playwright
smoke-тестом на демо-данных (маркер `gui`, вне CI). Реальная публикация и обложка в
Instagram проверяются при приёмке на Mac.

**Organization**: по историям spec.md: US1 (P1, шаблоны), US2 (P1, предпросмотр), US3 (P1,
автозаполнение), US6 (P1, выбор нарезок для очереди), US4 (P2, стиль обложки), US7 (P2,
варианты обложки), US5 (P3, основа под несколько аккаунтов). Порядок фаз ниже это порядок
PR.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: можно параллельно (другой файл, нет зависимости от незавершённых задач)
- **[Story]**: история из spec.md

## Path Conventions

Пакет `src/reelsclipper/`, окно `src/reelsclipper/gui/`, тесты `tests/`. Ссылки вида
`data-model.md › Entity.field` ведут в [data-model.md](data-model.md).

---

## Phase 1: Setup

- [X] T001 Встроенный образец кадра 1080×1920 без чужих прав (градиент + силуэт):
  генерируется при первом предпросмотре (`templates.sample_frame`, cv2) в
  `data_dir/preview/sample.jpg`, в репозиторий бинарник не кладётся
- [X] T002 [P] Тесты рендера одного кадра и стоп-кадра идут на настоящем ffmpeg с libass
  (он есть в CI); без ffmpeg тесты пропускаются, как остальные тесты рендера

---

## Phase 2: Foundational (блокирует все истории)

- [X] T003 [P] Модели `CoverStyle` (data-model.md › CoverStyle.text_color, .size,
  .backdrop, .backdrop_color, .backdrop_opacity, .position, .uppercase, .duration_s,
  .cover_at) и `PublicationTemplate` (data-model.md › PublicationTemplate.name, .version,
  .is_default, .caption_formula, .hashtags, .hook_formula, .cover), `TemplateSnapshot`
  в `src/reelsclipper/models.py`
- [X] T004 Необязательный заголовок: тип `Hook` допускает пустую строку
  (data-model.md › Hook), `CaptionEntry` + `publish`, `cover_at_s`, `template_id`,
  `template_version` (data-model.md › CaptionEntry.publish, .cover_at_s), `PublishAsset`
  + `template_version` в `src/reelsclipper/models.py` (R10)
- [X] T005 [P] Unit-тесты рендера и проверок формул в `tests/unit/test_template_render.py`
  и `tests/unit/test_template_validate.py`: места подстановки, `{{ }}`, неизвестные
  места, пустой `{hook}`, схлопывание пустых строк, обрезка только `{text}` до 2200,
  лимит 30 хэштегов (темы отбрасываются первыми), предупреждения (R1, research «Обрезка»)
- [X] T006 `src/reelsclipper/core/template.py`: `render_caption`, `render_hook`,
  `validate_template` (ошибки и предупреждения с полем), `standard_template(hashtags)`
  (R8); `core/caption.compose_caption` становится обёрткой над `render_caption`
- [X] T007 [P] Unit-тесты ASS по стилю в `tests/unit/test_cover_style_ass.py`: стиль по
  умолчанию даёт строку `Hook` фичи 002 побайтно; позиции выше нижних 640 px и не
  пересекаются с субтитрами; подложки; прописные; длительность; пустой заголовок без
  события `Hook`; ужатие длинного заголовка до S и не больше 3 строк (R3)
- [X] T008 `build_ass(chunks, hook, font, style: CoverStyle = CoverStyle())` и
  `thumb_offset_ms(style)` в `src/reelsclipper/core/subtitles.py`
- [X] T009 [P] Тесты хранения в `tests/unit/test_store_templates.py`: миграция v2→v3
  (колонки задач, «Стандартный» с хэштегами из настроек), CRUD, ровно один основной,
  уникальность имени в аккаунте, нельзя удалить основной, повреждённый `body` → `broken`
- [X] T010 Схема v3 в `src/reelsclipper/store.py`: таблица `templates` и индекс
  (data-model.md › «Схема SQLite v3»), `jobs.account_key`, `jobs.template_id`, миграция,
  методы `list_templates`, `get_template`, `save_template`, `delete_template`,
  `set_default_template`, `current_account_key`
- [X] T011 Тест равенства со 002 в `tests/integration/test_prepare_templates.py::test_standard_equals_002`:
  на одних входах описание, ASS и отпечаток по «Стандартному» совпадают со старой
  реализацией (SC-005)

**Checkpoint**: ядро шаблона готово, поведение 002 не изменилось (весь pytest зелёный).

---

## Phase 3: US1 — шаблон аккаунта: описание и заголовок (P1)

**Goal**: создавать, править, копировать, удалять шаблоны и назначать основной из окна и CLI.

**Independent Test**: создать шаблон с призывом и хэштегами, перезапустить приложение,
шаблон на месте (spec US1).

- [X] T012 [P] [US1] Контрактные тесты CLI в `tests/contract/test_cli_templates.py` по
  [contracts/cli.md](contracts/cli.md): list/show/new/edit/copy/rename/delete/default,
  коды выхода, `--file`, ошибки с полем
- [X] T013 [P] [US1] Тесты API шаблонов в `tests/contract/test_gui_api.py` (раздел
  templates) по [contracts/gui-api.md](contracts/gui-api.md): CRUD, 422 с `field`, 409
  на удаление основного
- [X] T014 [US1] Сервис `src/reelsclipper/templates.py`: list/get/save/copy/rename/
  delete/set_default, `TemplateView` с `jobs` и `warnings`, `TemplateError`
- [X] T015 [US1] Группа `templates` в `src/reelsclipper/cli.py` (list/show/new/edit/copy/
  rename/delete/default) по contracts/cli.md
- [X] T016 [US1] Ручки `/api/templates*` (без preview) в `src/reelsclipper/gui/server.py`
- [X] T017 [US1] Раздел «Шаблоны» в `src/reelsclipper/gui/static/{index.html,app.js,app.css}`:
  пункт меню, список, редактор описания, хэштегов и заголовка, вставки мест подстановки,
  сохранить/основной/копировать/удалить с подтверждением, ошибки и предупреждения
  (contracts/screens.md); поле «Постоянные хэштеги» в Настройках заменить ссылкой на
  шаблон (R8)
- [X] T018 [US1] Демо-шаблоны в `src/reelsclipper/gui/demo.py`

---

## Phase 4: US2 — полный предпросмотр (P1)

**Goal**: обложка и описание как в ленте, обновление ≤ 2 с без перекодирования видео.

**Independent Test**: сменить цвет заголовка и строку формулы, увидеть обе правки (spec US2).

- [X] T019 [P] [US2] Тесты предпросмотра в `tests/unit/test_template_preview.py`:
  описание из `captions.json`, из первой фразы без подготовки, из образца; ключ кэша
  меняется при смене стиля, кадра, заголовка и не меняется от формулы описания;
  счётчики и `problems`
- [X] T020 [US2] `FFmpeg.render_cover(src, at_s, ass, out)` (один кадр с заголовком) в
  `src/reelsclipper/adapters/ffmpeg.py` + тест на реальном ffmpeg в
  `tests/integration/test_prepare_templates.py`
- [X] T021 [US2] `templates.preview(...)` и `samples()` в `src/reelsclipper/templates.py`:
  кэш `data_dir/preview/<sha256>.jpg`, подрезка кэша до 200 файлов (R5)
- [X] T022 [US2] Ручки `GET /api/templates/samples`, `POST /api/templates/preview`,
  `GET /preview/<hash>.jpg` в `src/reelsclipper/gui/server.py` + тесты в
  `tests/contract/test_gui_api.py`
- [X] T023 [US2] CLI `templates preview` в `src/reelsclipper/cli.py` + тест в
  `tests/contract/test_cli_templates.py`
- [X] T024 [US2] Панель предпросмотра в `src/reelsclipper/gui/static/`: выбор примера,
  рамка 9:16, описание как в ленте, счётчики, задержка 300 мс

---

## Phase 5: US3 — новые нарезки по шаблону (P1)

**Goal**: `prepare` собирает Reels по снимку шаблона задачи, правки владельца целы.

**Independent Test**: основной шаблон с призывом → новая нарезка → призыв во всех
описаниях (spec US3).

- [X] T025 [P] [US3] Интеграционные тесты в `tests/integration/test_prepare_templates.py`:
  снимок пишется при первом `prepare`; правка шаблона не меняет задачу; «применить»
  перекодирует только клипы со сменой стиля (SC-007); правленные тексты сохраняются
  (SC-004); выложенные и выкладываемые клипы не трогаются (FR-019); задача без снимка
  собирается как 002 (FR-021)
- [X] T026 [US3] `stages/prepare.py`: чтение `publish/template.json` (data-model.md ›
  TemplateSnapshot), хук и описание по формулам, стиль и `thumb_offset` из снимка,
  пропуск клипов с публикацией в INFLIGHT/PUBLISHED, событие `template.applied`
- [X] T027 [US3] Шаблон задачи: `store.create_job(..., account_key, template_id)`,
  `templates.snapshot_for_job`, `templates.apply_to_job` (итог: пересобрано, только
  текст, сохранено правок, не тронуто) в `src/reelsclipper/templates.py` и
  `src/reelsclipper/services.py`
- [X] T028 [US3] CLI: `run --template`, `templates apply` в `src/reelsclipper/cli.py` +
  тесты в `tests/contract/test_cli_run.py` и `tests/contract/test_cli_templates.py`
- [X] T029 [US3] API: `template_id` в `POST /api/jobs`, `POST /api/jobs/<id>/template`,
  `JobView.template` (outdated/deleted) в `src/reelsclipper/gui/server.py` + тесты
- [X] T030 [US3] Окно: выбор шаблона в форме задачи, «Шаблон: имя vN», «Сменить»,
  плашка «Шаблон обновлён» + «Применить» с итогом в `src/reelsclipper/gui/static/`

---

## Phase 6: US6 — выбор нарезок для очереди (P1)

**Goal**: в очередь уходят только отмеченные Reels.

**Independent Test**: 7 Reels, снять 3 отметки, «В очередь» → 4 публикации подряд (spec US6).

- [X] T031 [P] [US6] Тесты в `tests/integration/test_publish.py` и
  `tests/contract/test_cli_publish.py`: только отмеченные; `--clips` важнее отметок;
  слоты подряд; повторная постановка не дублирует; ноль отмеченных → ошибка (SC-008)
- [X] T032 [US6] `queue_job(..., clips=None)` по `CaptionEntry.publish`
  (data-model.md › CaptionEntry.publish) в `src/reelsclipper/publisher.py` /
  `src/reelsclipper/services.py`
- [X] T033 [US6] Отметка и пустой заголовок в правке клипа: `services.update_caption(...,
  publish=)`, `caption --publish/--no-publish`, `--hook ""` в `src/reelsclipper/cli.py`
  + тест в `tests/contract/test_cli_caption.py`
- [X] T034 [US6] API: `publish` в `PUT .../caption` (без пересборки), `clips` в
  `POST /api/jobs/<id>/queue` в `src/reelsclipper/gui/server.py` + тесты
- [X] T035 [US6] Окно: отметки у Reels, «Выбрать все»/«Снять все», «В очередь: N»
  (неактивна при 0), пустой заголовок «без заголовка» в `src/reelsclipper/gui/static/`

---

## Phase 7: US4 — стиль обложки (P2)

**Goal**: оформление заголовка и момент кадра из шаблона.

**Independent Test**: жёлтый текст на тёмной плашке внизу на обложке и в начале Reel (spec US4).

- [X] T036 [P] [US4] Тест в `tests/integration/test_prepare_templates.py`: смена стиля
  меняет отпечаток и `thumb_offset_ms`, кадр обложки берётся в момент из стиля
- [X] T037 [US4] Редактор стиля обложки в `src/reelsclipper/gui/static/` (цвет, размер,
  подложка с цветом и прозрачностью, положение, прописные, длительность, ползунок
  момента), предупреждение о контрасте
- [X] T038 [US4] Флаги стиля в `templates new/edit` (`--color`, `--size`, ...) в
  `src/reelsclipper/cli.py` + тест

---

## Phase 8: US7 — варианты обложки (P2)

**Goal**: до 4 вариантов на Reel, ручной момент, кадр не из первых секунд стоп-кадром.

**Independent Test**: выбрать третий вариант, после пересборки обложка этот кадр (spec US7).

- [X] T039 [P] [US7] Unit-тесты `tests/unit/test_covers.py`: оценка резкости и лица,
  разнос ≥ 15% длины клипа, непохожесть, меньше кадров → меньше вариантов (R11)
- [X] T040 [US7] `src/reelsclipper/core/covers.py`: кадры раз в 0,5 с в 270×480, оценка,
  выбор 3 лучших; детектор лиц из `core/reframe.py`
- [X] T041 [US7] `FFmpeg.prepend_still(src, at_s, ass, still_s=0.5, out)` (стоп-кадр с
  заголовком + клип, звук со сдвигом) в `src/reelsclipper/adapters/ffmpeg.py` + тест на
  реальном ffmpeg: длительность +0,5 с, звук синхронен, метаданные чистые
- [X] T042 [US7] `stages/prepare.py`: варианты в `publish/covers/` и `index.json`
  (data-model.md › CoverOption), `cover_at_s` (data-model.md › CaptionEntry.cover_at_s):
  вне отрезка заголовка стоп-кадр 0,5 с перед клипом в том же проходе кодека и
  `thumb_offset` 250 мс;
  внутри отрезка как в US4; стоп-кадр входит в отпечаток
- [X] T043 [US7] Интеграционный тест в `tests/integration/test_prepare_templates.py`:
  выбор варианта пересобирает только этот Reel; выбор переживает смену шаблона
- [X] T044 [US7] API `GET .../covers`, `POST .../cover`, `POST .../cover/preview` в
  `src/reelsclipper/gui/server.py`; CLI `caption --cover-at/--cover-option` + тесты
- [X] T045 [US7] Окно: миниатюра обложки у Reel, диалог «Обложка» с 4 вариантами и
  ползунком «Свой момент» в `src/reelsclipper/gui/static/`

---

## Phase 9: US8 — тип контента: фильм или другое (P2)

**Goal**: для фильма обложка из постера без надписей с названием, жанром и годом.

**Independent Test**: задача «Фильм», подтвердить фильм, выбрать постер, обложка и первые
0,5 с Reel с постером и текстом (spec US8).

- [X] T046 [P] [US8] Тесты адаптера `tests/unit/test_tmdb.py` на записанных ответах:
  поиск, данные на русском, отбор постеров `iso_639_1 = null`, v3 и v4 ключ, маскирование
  ключа в ошибках, сетевые ошибки одной фразой
- [X] T047 [US8] `src/reelsclipper/adapters/tmdb.py` (httpx) и ключ в
  `src/reelsclipper/secrets.py` (`tmdb`), `REELSCLIPPER_TMDB_TOKEN` в `config.py`,
  строка в `doctor`
- [X] T048 [P] [US8] Тесты `tests/unit/test_films.py`: запрос из названия ролика (чистка
  служебных слов, год), FilmInfo (data-model.md › FilmInfo), свой файл (формат, ≥ 600 px)
- [X] T049 [US8] `src/reelsclipper/films.py`: предложения, подтверждение, ручной ввод,
  загрузка постеров в `publish/posters/` (data-model.md › PosterOption), свой файл
- [X] T050 [US8] `jobs.content_type` (data-model.md › ContentType) в `store.py`, `run
  --content film|other`, CLI `film search|set|posters|poster-file` + тесты в
  `tests/contract/test_cli_films.py`
- [X] T051 [US8] `FFmpeg.render_poster_cover(poster, title, meta, out)` (кадрирование
  9:16, затемнение, ASS-текст) и стоп-кадр постера в `stages/prepare.py` + тест на
  реальном ffmpeg в `tests/integration/test_prepare_templates.py`
- [X] T052 [US8] API `/api/jobs/<id>/film*`, `/api/tmdb/key` (только запись и статус,
  ключ не возвращается) в `src/reelsclipper/gui/server.py` + тесты
- [X] T053 [US8] Окно: «Фильм / Другое» в форме задачи, подтверждение фильма, постеры в
  диалоге «Обложка», ключ TMDB в Настройках в `src/reelsclipper/gui/static/`

---

## Phase 10: US5 — основа под несколько аккаунтов (P3)

**Goal**: шаблоны и задачи по ключу аккаунта, перенос `default` → первый аккаунт.

**Independent Test**: два аккаунта в тестовых данных, у каждого свой основной (spec US5).

- [X] T054 [P] [US5] Тесты в `tests/unit/test_store_templates.py`: перенос
  `default` → `ig:<id>` при первом входе, повторный вход ничего не меняет, два аккаунта с
  раздельными основными, шаблон чужого аккаунта нельзя назначить задаче
- [X] T055 [US5] Перенос в `services.ig_login` и `store.move_account_templates` (R6)
- [X] T056 [US5] Группа «Другие аккаунты» (только просмотр) в `GET /api/templates` и в
  разделе окна

---

## Phase 11: Polish

- [X] T057 [P] Playwright smoke в `tests/gui/smoke.js`: раздел «Шаблоны», предпросмотр,
  отметки и «В очередь: N», диалог обложки; скриншоты светлой и тёмной темы
- [X] T058 [P] Документация: `README.md` (таблица фич, команды `templates`),
  `docs/architecture.md` (шаблоны, снимок, схема v3, предпросмотр, стоп-кадр, папки),
  CI/CD без изменений отметить
- [X] T059 ruff, mypy strict, покрытие ядра ≥ 80%, `graphify update .`
- [ ] T060 Приёмка на Mac владельца по [quickstart.md](quickstart.md) вместе с приёмкой
  003, итог в `specs/004-publication-templates/checklists/acceptance.md`

## Phase 12: Доработки после первой приёмки (2026-12-01)

Запросы владельца после приёмки на Mac. Минимум длины ролика остаётся 5 минут (решение
владельца), но отказ виден в окне.

- [X] T061 Упавший до создания задачи запуск (`run` без `job_id`) виден в списке «Задачи»
  с причиной, «Подробнее» (лог) и «Убрать» (`DELETE /api/workers/<id>`)
- [X] T062 Удаление задачи, в том числе идущей: `Store.delete_job`, `services.delete_job`
  (стоп воркеров, снятие с плана, папка), `DELETE /api/jobs/<id>`, CLI `delete`, кнопки в
  списке и карточке
- [X] T063 Шаблоны: удаление любого шаблона, кроме единственного (у основного основным
  становится самый старый), «×» в списке; пример обложки не шире 260 px
- [X] T064 Места подстановки фильма `{film}`, `{year}`, `{genre}`, `{plot}`: `FilmInfo.overview`
  из TMDB и ручного ввода, пустые скобки вокруг пустого места убираются, предупреждение
  в шаблоне, пересборка описаний после смены фильма
- [X] T065 Редактор Reel в карточке задачи: крупная обложка и видео, «Публиковать»,
  заголовок, текст, хэштеги, итоговое описание (`POST .../caption/preview`), варианты
  обложки и свой момент, сохранение одной правкой
- [X] T066 «Метаданные» у клипа: было в ролике → стало в клипе, данные площадки
  (`metadata_view.py`, `GET .../metadata`, CLI `metadata`)
- [X] T067 Тесты (контракт окна и CLI, формулы, хранение, TMDB), документация, ruff,
  mypy, `graphify update .`
- [X] T068 Хэштеги Reel (решение владельца 2026-12-01: «Шаблон + теги фильма»): постоянные
  хэштеги шаблона + `film_tags` фильма + свои хэштеги Reel (`CaptionEntry.own_tags`), темы
  модели не используются (`templates.clip_tags`); в окне `final_hashtags` у Reel; шаблон
  предупреждает о повторённом и склеенном месте подстановки

---

## Dependencies & Execution Order

- Setup → Foundational → истории. Foundational (T003–T011) блокирует всё.
- US1 → US2 (предпросмотр редактирует шаблон из US1) → US3 → US6. US4 опирается на US1
  (редактор) и US3 (`prepare` по снимку). US7 опирается на US4. US8 опирается на US7 (стоп-кадр). US5 независима после
  Foundational, но делается последней (P3).
- Внутри истории: тесты → ядро → сервис → CLI/API → окно.

## Parallel Example: Foundational

```text
T003 модели  |  T005 тесты формул  |  T007 тесты ASS  |  T009 тесты хранения
```

## Implementation Strategy

MVP = Foundational + US1 + US2 + US3 (шаблоны, предпросмотр, автозаполнение). Дальше US6
(быстрая и нужная владельцу), US4, US7, US8, US5, Polish. Один PR на фазу (или на пару
маленьких фаз), каждый с issue, ревью-комментарием и обновлённой документацией.
