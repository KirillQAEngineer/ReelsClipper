---

description: "Задачи реализации фичи 002 «Публикация Reels в Instagram по расписанию»"
---

# Tasks: Публикация Reels в Instagram по расписанию

**Input**: Design documents from `specs/002-instagram-publishing/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: обязательны (конституция, принцип VI). В каждой истории тесты идут первыми и
должны падать до реализации. Сеть и настоящий Instagram в CI не используются: адаптеры
подменяются фейками, боевая проверка только с маркером `instagram` на ПК владельца.

**Organization**: задачи сгруппированы по историям spec.md: US1 (P1, подготовка), US2 (P1,
публикация по расписанию), US3 (P2, догон). US2 зависит от результата US1 (готовые Reels).

## Format: `[ID] [P?] [Story] Description`

- **[P]**: можно делать параллельно (другой файл, нет зависимости от незавершённых задач)
- **[Story]**: история из spec.md (US1, US2, US3)
- В каждой задаче точный путь к файлу

## Path Conventions

Пакет `src/reelsclipper/`, тесты в `tests/` (plan.md, Project Structure). Ссылки вида
`data-model.md › Publication.status` указывают на каноническое правило поля.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: зависимости, шрифт, настройки, CI

- [x] T001 Добавить в `pyproject.toml` зависимости `httpx` и `keyring`, маркер pytest `instagram` (боевая публикация), включить `src/reelsclipper/assets/**` в пакет; `uv lock` → `uv.lock`
- [x] T002 [P] Положить шрифт `src/reelsclipper/assets/fonts/Montserrat-ExtraBold.ttf` и лицензию `OFL.txt` (research.md R4), записать SHA-256 шрифта в `src/reelsclipper/assets/__init__.py` для проверки в `doctor`
- [x] T003 [P] Дополнить `.env.example` переменными из contracts/cli.md (раздел «Конфигурация (дополнение)»), `REELSCLIPPER_IG_ACCESS_TOKEN` без значения и с комментарием, что токен лучше хранить через `ig login`
- [x] T004 [P] Обновить `.github/workflows/ci.yml`: pytest с `-m "not models and not instagram"`; проверка, что ffmpeg в CI имеет фильтр `ass` (`ffmpeg -filters | grep -w ass`)

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: настройки, модели, таблицы, этап `prepare` в порядке этапов, фейки

**⚠️ CRITICAL**: ни одна история не начинается до завершения этой фазы

- [x] T005 [P] Тесты настроек в `tests/unit/test_config.py`: значения по умолчанию из data-model.md › Schedule; `REELSCLIPPER_PUBLISH_TIMES` 1–3 разных `ЧЧ:ММ`, отказ на 4 значения, дубли и неверный формат; `REELSCLIPPER_CATCHUP_GAP_MIN` ≥ 15; нормализация `REELSCLIPPER_HASHTAGS`; неизвестный `REELSCLIPPER_TIMEZONE` отклоняется
- [x] T006 Расширить `src/reelsclipper/config.py` полями `publish_times`, `timezone`, `catchup_gap_min`, `auto_queue`, `hashtags`, `ig_api_version`, `ig_access_token` (SecretStr) с валидаторами (data-model.md › Schedule)
- [x] T007 [P] Тесты моделей в `tests/unit/test_models.py`: `Stage.PREPARE` между `METADATA` и `REPORT`; `PublishAsset` с ограничениями data-model.md › PublishAsset.hook, PublishAsset.caption, PublishAsset.hashtags, PublishAsset.text_source, PublishAsset.thumb_offset_ms, PublishAsset.duration_s, PublishAsset.size_bytes; `Captions`; `IgAccount` (data-model.md › IgAccount.account_type, IgAccount.status); `Publication` (data-model.md › Publication.status, Publication.attempts); новые необязательные поля `Clip` в отчёте
- [x] T008 Реализовать модели в `src/reelsclipper/models.py`: `Stage.PREPARE`, `PublishAsset`, `Captions`, `CaptionEntry`, `IgAccount`, `PublicationStatus` (queued, uploading, processing, publishing, published, failed, paused, removed), `Publication`, поля публикации у `Clip` (data-model.md › Clip в отчёте); `STAGES` с новым порядком
- [x] T009 [P] Тесты хранилища в `tests/unit/test_store.py`: миграция базы фичи 001 (существующие `done` задачи получают `prepare = pending`), таблица `ig_account` с одной строкой, `publications` с уникальной парой `(job_id, clip_index)`, выборки «пора публиковать», «незавершённые», «просроченные», обновление статуса с `updated_at`
- [x] T010 Реализовать в `src/reelsclipper/store.py` версию схемы и миграцию, таблицы `ig_account` и `publications` (data-model.md › Publication), функции `upsert_account`, `get_account`, `add_publications`, `get_publication`, `list_publications`, `due_publications`, `inflight_publications`, `update_publication`
- [x] T011 [P] Добавить `prepare` в `src/reelsclipper/stages/__init__.py` (`STAGE_OUTPUTS`: `publish/captions.json`, `publish`) и в `src/reelsclipper/pipeline.py` (порядок, подпись «Подготовка», прогресс `[k/7]`); заглушка `src/reelsclipper/stages/prepare.py`; обновить ожидания `[k/6]` в существующих тестах
- [x] T012 [P] Добавить в `tests/fakes.py` `FakeLLM.caption()` (настраиваемый ответ, пустой ответ, мусор, недоступность) и `FakeInstagram` с журналом вызовов и внедрением сбоя в каждой точке (после создания контейнера, после загрузки, при статусе, после `media_publish` до ответа), кодами ошибок 190, 4, 5xx и квотой

**Checkpoint**: старые тесты 001 зелёные с новым этапом, модели и таблицы готовы

---

## Phase 3: User Story 1 — Клипы готовятся к публикации (Priority: P1) 🎯 MVP

**Goal**: из каждого клипа готовой задачи получается Reel с субтитрами, хуком-обложкой и описанием

**Independent Test**: `stage prepare` на задаче из фикстур даёт `publish/reel_NN_*.mp4`, `cover_NN.jpg`, `captions.json`, `clip_NN.json` с пройденной проверкой метаданных, без аккаунта Instagram

### Tests for User Story 1

- [x] T013 [P] [US1] Тесты `tests/unit/test_subtitles.py`: слова транскрипта сдвигаются на начало клипа и обрезаются его границами; фрагменты 2–4 слова, разрыв на паузе > 0,35 с и на конце предложения; держание до следующего фрагмента, но ≤ 1,5 с после последнего слова; перенос по ширине ≤ 2 строки; кириллица и латиница; пустой транскрипт → нет событий; ASS-файл содержит стили `Sub` и `Hook` с параметрами research.md R4 и событие хука 0:00–0:02 с затуханием; экранирование `{`, `}`, `\`
- [x] T014 [P] [US1] Тесты `tests/unit/test_caption.py`: валидный ответ LLM проходит; отказ на URL, `@`, пустой текст, хук > 6 слов, слишком длинное описание, текст не на языке клипа, повтор входа целиком; нормализация и дедупликация хэштегов, объединение с постоянными, лимит 30 и 2200 символов (обрезка по слову); шаблон из первой фразы (≤ 6 слов хук, ≤ 220 символов описание)
- [x] T015 [P] [US1] Тест адаптера `tests/unit/test_llm.py`: `OllamaLLM.caption()` передаёт JSON-схему research.md R5 и язык, один повтор при невалидном JSON, `None` при недоступности
- [x] T016 [P] [US1] Интеграционный тест `tests/integration/test_prepare.py` на синтетическом ролике с речью из фикстур: на каждый клип Reel 1080×1920 той же длины, `cover_NN.jpg`, `clip_NN.json` с `metadata_check.passed`, ни одно поле исходника в Reel (FR-009); клип без слов → `has_subtitles=false` и шаблон; LLM недоступна → шаблон, этап не падает; повторный `prepare` ничего не пересобирает; правка только текста → видео не перекодируется; правка хука → перекодируется только этот клип; `edited: true` не перезаписывается
- [x] T017 [P] [US1] Контрактный тест `tests/contract/test_cli_caption.py`: `caption <JOB> <N>` печатает значения; `--text/--hook/--tags` меняют `captions.json` и ставят `edited`; опубликованный клип → код 2 (contracts/cli.md)

### Implementation for User Story 1

- [x] T018 [P] [US1] Реализовать `src/reelsclipper/core/subtitles.py`: `chunk_words`, `wrap_lines`, `build_ass(chunks, hook, style)` по research.md R4
- [x] T019 [P] [US1] Реализовать `src/reelsclipper/core/caption.py`: `validate_llm_caption`, `template_caption`, `normalize_hashtags`, `compose_caption` с лимитами Instagram (research.md R5, R10)
- [x] T020 [P] [US1] Добавить в `src/reelsclipper/adapters/llm.py` метод `caption(text, language)` со схемой `hook`, `caption`, `hashtags` и промптом для Reels (research.md R5)
- [x] T021 [US1] Добавить в `src/reelsclipper/adapters/ffmpeg.py` `burn_ass(src, ass, fontsdir, dest)` (H.264 High CRF 20, AAC copy, closed GOP, `+faststart`, `-threads` половина ядер, пониженный приоритет процесса) и `extract_frame(src, ms, dest)`; проверку фильтра `ass` для `doctor`
- [x] T022 [US1] Реализовать `src/reelsclipper/stages/prepare.py`: чтение клипов из отчёта и транскрипта, `captions.json` (LLM → валидация → шаблон, `edited` не трогается), отпечаток research.md R6, ASS, `burn_ass`, `remux_clean` + `core.metadata_check`, `cover_NN.jpg`, `clip_NN.json`; брак не попадает в `publish/` и роняет этап одной фразой
- [x] T023 [US1] Дополнить `src/reelsclipper/stages/report.py` хуком, описанием, источником текста, путём Reel и превью обложки; расширить `specs/001-link-to-clips/contracts/report.schema.json` необязательными полями и проверить старые отчёты
- [x] T024 [US1] Добавить в `src/reelsclipper/cli.py` команду `caption` и `prepare` в `stage`; строку прогресса этапа с числом описаний LLM и шаблонных; `doctor` проверяет фильтр `ass` и шрифт

**Checkpoint**: Reels готовы на диске, их уже можно выкладывать руками (MVP)

---

## Phase 4: User Story 2 — Публикация по расписанию (Priority: P1)

**Goal**: аккаунт подключается один раз, задача встаёт в очередь, Reels выходят по слотам без дублей

**Independent Test**: с `FakeInstagram` очередь из 3 клипов публикуется по слотам, сбой в любой точке не даёт дубля, истёкший токен ставит очередь на паузу

### Tests for User Story 2

- [x] T025 [P] [US2] Тесты `tests/unit/test_schedule.py`: слоты по `publish_times` в часовом поясе (включая переход на летнее время), постановка задачи по убыванию оценки после последнего занятого слота, общая очередь двух задач без удвоения слотов, `move` в прошлое отклоняется, `remove` / `restore` (в конец), `now`
- [x] T026 [P] [US2] Тесты `tests/unit/test_publish_state.py`: допустимые и запрещённые переходы data-model.md › Publication (Переходы статуса); решение восстановления по `status_code` контейнера (`PUBLISHED` → найти медиа, `FINISHED` → только publish, `EXPIRED`/`ERROR` → новый контейнер, `IN_PROGRESS` → ждать); классификация ошибок Graph API (временная, доступ, квота, прочая 4xx); расписание повторов 1/5/15 мин
- [x] T027 [P] [US2] Тесты `tests/unit/test_reels_limits.py`: длина 3 с–15 мин, ≤ 300 МБ, ширина ≤ 1920, 23–60 fps, H.264/HEVC + AAC, описание ≤ 2200, ≤ 30 хэштегов, ≤ 20 упоминаний; понятная фраза на каждое нарушение
- [x] T028 [P] [US2] Тесты `tests/unit/test_instagram.py` на `httpx.MockTransport`: `me`, `create_reel_container` (`upload_type=resumable`, `thumb_offset`, `share_to_feed`), загрузка на `rupload.facebook.com` с заголовками `Authorization: OAuth`, `offset`, `file_size`, `container_status`, `publish`, `permalink`, `recent_media`, `publishing_limit`, `refresh_token`; разбор ошибок Graph API в исключения
- [x] T029 [P] [US2] Тесты `tests/unit/test_secrets.py`: сохранение и чтение токена через keyring (подменённый backend), фолбэк на `REELSCLIPPER_IG_ACCESS_TOKEN`, маскирование `access_token=` и `Authorization: OAuth` в логах; токен не попадает в `job.log`, `publish.log`, отчёт и текст уведомления (FR-012, FR-028)
- [x] T030 [P] [US2] Интеграционный тест `tests/integration/test_publish.py` с `FakeInstagram` и фиктивными часами: `queue add` → план; `publish --due` до слота ничего не делает; в слот клип выходит с описанием и `thumb_offset`, отчёт и уведомление со ссылкой; сбой в каждой точке + следующий проход → `media_publish` ровно один раз на клип (SC-003); временная ошибка → 3 повтора → `failed` и уведомление; код 190 → все `paused`, уведомление, после `ig login` снова `queued`; квота исчерпана → перенос на следующий слот; удалённый файл Reel → `failed`, остальные идут; повторный `queue add` не добавляет клипы
- [x] T031 [P] [US2] Контрактные тесты `tests/contract/test_cli_publish.py`: `ig login/status/logout` (код 5 без аккаунта, отказ личному аккаунту), `queue add/list/move/remove/restore/retry/now` (форматы времени, коды 0/2), `publish --due` при занятой блокировке выходит 0 без действий; тексты уведомлений из contracts/cli.md

### Implementation for User Story 2

- [x] T032 [P] [US2] Реализовать `src/reelsclipper/core/schedule.py`: `next_slots`, `assign_slots`, `move`, `restore_slot` (research.md R7)
- [x] T033 [P] [US2] Реализовать `src/reelsclipper/core/publish_state.py`: таблица переходов, `recovery_action`, `classify_error`, `next_retry_at` (research.md R9, R10)
- [x] T034 [P] [US2] Реализовать `src/reelsclipper/core/reels_limits.py`: `check_reel(asset, probe)` и `check_caption(text)` (research.md R10)
- [x] T035 [P] [US2] Реализовать `src/reelsclipper/adapters/instagram.py` на `httpx` (research.md R1, R2, R12): таймауты 30 с / 10 мин на загрузку, исключения `IgTransientError`, `IgAuthError`, `IgQuotaError`, `IgError`
- [x] T036 [P] [US2] Реализовать `src/reelsclipper/secrets.py`: `get_token`, `set_token`, `delete_token` через keyring с фолбэком, фильтр маскирования для `logging` (research.md R11)
- [x] T037 [US2] Реализовать `src/reelsclipper/publisher.py`: `publish_due(now)` с файловой блокировкой `<data_dir>/publish.lock`, восстановление незавершённых, проверки лимитов, шаги R2 с записью статуса до каждого вызова API, повторы через `next_attempt_at`, пауза при ошибке доступа, перенос при квоте, обновление отчёта задачи, уведомления contracts/cli.md, лог `<data_dir>/publish.log`
- [x] T038 [US2] Продление токена в `src/reelsclipper/publisher.py`: токену > 24 ч и до истечения < 30 дней → `refresh_token`, новый срок в `ig_account`; < 7 дней и продлить нельзя → уведомление раз в сутки (FR-013)
- [x] T039 [US2] Добавить в `src/reelsclipper/cli.py` группы `ig` (login со скрытым вводом, status, logout), `queue` (add, list, move, remove, restore, retry, now) и команду `publish --due`; код выхода 5; `REELSCLIPPER_AUTO_QUEUE` в `pipeline.py` ставит задачу в очередь после отчёта
- [x] T040 [US2] Отчёт: статус публикации, время и ссылка у каждого клипа в `src/reelsclipper/stages/report.py` (FR-026), пересборка отчёта после каждой публикации

**Checkpoint**: Reels публикуются по расписанию командой `publish --due`, вызванной вручную или по крону

---

## Phase 5: User Story 3 — Догон пропущенного после выключения ПК (Priority: P2)

**Goal**: пропущенные слоты публикуются после включения ПК по одному с паузой, планировщик ОС работает сам

**Independent Test**: с фиктивными часами пропущены 2 слота → первый выходит сразу, второй через 60 мин, будущие слоты сдвинуты; `scheduler install --dry-run` даёт корректный plist / unit / команду schtasks

### Tests for User Story 3

- [x] T041 [P] [US3] Тесты `plan_catch_up` в `tests/unit/test_schedule.py`: один пропуск → сейчас; три пропуска → сейчас, +60, +120 мин; сдвиг будущих слотов так, чтобы в сутки не больше `per_day`; `caught_up = true`; пропуск при приостановленной очереди не догоняется до `ig login`
- [x] T042 [P] [US3] Интеграционный тест догона в `tests/integration/test_publish.py`: проход после «выключения» на 2 слота, уведомление о догоне с числом оставшихся, отсутствие публикаций чаще `catchup_gap_min`
- [x] T043 [P] [US3] Тесты `tests/unit/test_osscheduler.py`: plist с `StartInterval=300`, `RunAtLoad`, абсолютным путём к `reelsclipper` и логами в `data_dir`; systemd service + timer с `OnUnitActiveSec=5min`, `Persistent=true`; команда `schtasks /Create /SC MINUTE /MO 5`; `status` читает время последнего прохода из `publish.log`; файлы пишутся во временный HOME, система не трогается

### Implementation for User Story 3

- [x] T044 [US3] Реализовать `plan_catch_up` в `src/reelsclipper/core/schedule.py` и вызвать его в начале `publish_due` в `src/reelsclipper/publisher.py` (FR-023)
- [x] T045 [US3] Реализовать `src/reelsclipper/osscheduler.py`: `install`, `uninstall`, `status`, `render_config` для macOS (`launchctl bootstrap gui/<uid>`), Linux (`systemctl --user enable --now`), Windows (`schtasks`) (research.md R8)
- [x] T046 [US3] Добавить в `src/reelsclipper/cli.py` группу `scheduler` (install `--dry-run`, uninstall, status) и подсказку в `ig login` и `queue add`, если планировщик не установлен

**Checkpoint**: все три истории работают независимо

---

## Phase 6: Polish & Cross-Cutting Concerns

- [x] T047 [P] Обновить `docs/architecture.md`: этап `prepare`, папка `publish/`, публикация и её конечный автомат, планировщик ОС, хранение токена, новые команды, CI
- [x] T048 [P] Обновить `README.md`: статус фичи 002, подключение Instagram (кратко, со ссылкой на quickstart), команды очереди, предупреждение о правах на ролики
- [x] T049 [P] Боевой тест `tests/integration/test_real_instagram.py` (маркер `instagram`): `ig status`, публикация одного Reel в аккаунт владельца, проверка permalink; запускается только вручную на ПК владельца
- [x] T050 Покрытие `core/` ≥ 80%, ruff, mypy, полный прогон `pytest -m "not models and not instagram"`; `graphify update .`
- [ ] T051 (отложено до GUI, решение владельца 30.11.2026, см. [checklists/acceptance.md](checklists/acceptance.md)) Приёмка на ПК владельца по [quickstart.md](quickstart.md) через Remote Control: подключение аккаунта, `stage prepare` на задаче 001, публикация одного Reel, установка планировщика; итоги в `specs/002-instagram-publishing/checklists/acceptance.md`

---

## Dependencies & Execution Order

- Phase 1 → Phase 2 → US1 → US2 → US3 → Polish.
- US2 использует Reels из US1 (`publish/clip_NN.json`), поэтому идёт после неё. US3
  дополняет `core/schedule.py` и `publisher.py` из US2.
- Внутри истории: тесты → `core/` → адаптеры → этап / publisher → CLI → отчёт.

### Parallel Opportunities

- Phase 1: T002, T003, T004.
- Phase 2: тесты T005, T007, T009 и T011, T012 параллельно.
- US1: все тесты T013–T017; затем T018, T019, T020 параллельно, T021 → T022 → T023, T024.
- US2: тесты T025–T031; затем T032–T036 параллельно, T037 → T038 → T039 → T040.
- US3: T041–T043 параллельно; T044, T045 параллельно; T046 последним.

### Parallel Example: User Story 2

```text
Task: "Тесты core/schedule.py в tests/unit/test_schedule.py"
Task: "Тесты core/publish_state.py в tests/unit/test_publish_state.py"
Task: "Тесты адаптера Instagram в tests/unit/test_instagram.py"
Task: "Тесты секретов в tests/unit/test_secrets.py"
```

## Implementation Strategy

- **MVP**: Phase 1 + 2 + US1. Владелец получает готовые Reels с субтитрами, обложкой и
  описанием и может выложить их руками.
- **Инкремент 2**: US2, публикация по расписанию вызовом `publish --due`.
- **Инкремент 3**: US3, догон и установка в планировщик ОС, полная автоматизация.
- Поставка как в 001: одна PR на фазу (Setup + Foundational, US1, US2, US3, Polish), каждая
  через issue → PR → review → merge с зелёным CI. Приёмка T051 на ПК владельца.
