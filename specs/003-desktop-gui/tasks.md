---

description: "Задачи реализации фичи 003 «Минималистичное приложение ReelsClipper для ПК»"
---

# Tasks: Минималистичное приложение ReelsClipper для ПК

**Input**: Design documents from `specs/003-desktop-gui/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: обязательны (конституция, принцип VI). Python-часть окна (сервисы, HTTP API,
воркеры, `.env`, бандл, один экземпляр) тестируется pytest без окна, в CI. Интерфейс
проверяется Playwright smoke-тестом на демо-данных (маркер `gui`, вне CI). Окно, Dock и
`.app` проверяются при приёмке на Mac.

**Organization**: задачи сгруппированы по историям spec.md: US1 (P1, задачи и клипы),
US2 (P1, Instagram и публикации), US3 (P2, ручной выбор), US4 (P2, настройки), US5 (P2,
установка). Все истории опираются на Foundational; между собой независимы, кроме того, что
US2 открывает Reel-блок на экране задачи из US1.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: можно делать параллельно (другой файл, нет зависимости от незавершённых задач)
- **[Story]**: история из spec.md (US1–US5)

## Path Conventions

Пакет `src/reelsclipper/`, окно в `src/reelsclipper/gui/`, тесты в `tests/`. Ссылки вида
`data-model.md › WorkerRun.status` указывают на каноническое правило поля.

---

## Phase 1: Setup

- [X] T001 Добавить `pywebview>=6.2` в `pyproject.toml`, `uv lock`; mypy-overrides `webview.*`, `bottle.*`, `objc.*`, `AppKit.*`, `Foundation.*` с `ignore_missing_imports`; маркер pytest `gui` (Playwright, вне CI) в `pyproject.toml`, CI запускает `-m "not models and not instagram and not gui"` в `.github/workflows/ci.yml`
- [X] T002 [P] Каркас пакета `src/reelsclipper/gui/__init__.py` и `src/reelsclipper/gui/static/` (пустые `index.html`, `app.css`, `app.js`), включить статику в wheel (`[tool.hatch.build]` проверить, что не-py файлы попадают)
- [X] T003 [P] Иконка приложения: `src/reelsclipper/assets/icon.png` (1024×1024, простая: вертикальный кадр 9:16 с «ножницами»-срезом, акцентный цвет) и `src/reelsclipper/assets/icon.icns`, скрипт генерации `scripts/make_icon.py` (Pillow во временном окружении, не зависимость проекта)

---

## Phase 2: Foundational (блокирует все истории)

**Тесты сначала**

- [X] T004 [P] Тесты записи `.env` в `tests/unit/test_envfile.py`: обновление существующей строки, добавление новой, сохранение комментариев и чужих строк, отказ при невалидном значении без изменения файла, запрет записи `REELSCLIPPER_IG_ACCESS_TOKEN` (data-model.md › SettingsPatch)
- [X] T005 [P] Тесты воркеров в `tests/unit/test_worker.py`: запись WorkerRun атомарна, переходы `waiting → running → done|failed` (data-model.md › WorkerRun.status), второй тяжёлый воркер ждёт `heavy.lock`, `publish_now` замок не берёт (data-model.md › WorkerRun.heavy), мёртвый pid даёт `interrupted`, лог маскирует токен, очистка `done` старше 7 дней
- [X] T006 [P] Тесты прогресса в `tests/unit/test_progress.py`: последнее `<stage>.progress` из `job.log.jsonl` (чтение с конца, битые строки пропускаются), доля этапа, `eta_s` по длине исходника и истории, `null` без данных
- [X] T007 [P] Тесты каркаса сервера в `tests/contract/test_gui_api.py`: `/api/state` без токена 403, с токеном 200 и форма AppState (data-model.md › AppState), `/media` вне папки задачи 404, Range-запрос 206, POST без `application/json` 400; вызов WSGI-приложения без окна (`tests/gui_client.py`)

**Реализация**

- [X] T008 Сервисный слой `src/reelsclipper/services.py`: `ServiceError(message, code, field)`; перенести из `cli.py` логику `resolve_job`/задач, `ig_login`, `ig_status`, `ig_logout`, план очереди (`plan_rows`), `queue_add/move/remove/restore/retry`, `caption_update`, `scheduler_status/install/uninstall`, `doctor_checks` (список пунктов с подсказками) так, чтобы функции возвращали данные, а не печатали
- [X] T009 Перевести команды `src/reelsclipper/cli.py` на `services.py` без изменения вывода и кодов выхода; все существующие тесты `tests/contract/test_cli_*.py` и `tests/integration/*` зелёные
- [X] T010 [P] `src/reelsclipper/envfile.py`: путь к `.env` (папка запуска), `read_patchable(settings)`, `write_patch(path, patch)` с проверкой через `Settings` (data-model.md › SettingsPatch)
- [X] T011 [P] `src/reelsclipper/worker.py`: `python -m reelsclipper.worker <op> --id ...` (contracts/cli.md), `os.nice(10)`, `heavy.lock` через `fcntl.flock` (Windows `msvcrt.locking`), запись `data_dir/workers/<id>.json` (data-model.md › WorkerRun), вывод в `<id>.log` через `secrets.mask`; воркер выполняет ту же команду CLI в своём процессе (`invoke_cli`, click `standalone_mode=False`), поэтому результат совпадает с терминалом; `spawn(op, args) -> WorkerRun` с `start_new_session=True`; `list_runs()`, `reap()` для мёртвых pid; новая команда `reelsclipper resume [JOB]` (продолжить с первого незавершённого этапа без вопросов)
- [X] T012 [P] `src/reelsclipper/progress.py`: `stage_progress(job)`, `eta_seconds(job, history)`; события `<stage>.progress` (`done`, `total`) в `stages/download.py` (hook yt-dlp), `adapters/transcriber.py` (секунды сегментов), `stages/render.py` и `stages/prepare.py` (клип k из N), не чаще раза в 2 с
- [X] T013 `src/reelsclipper/gui/server.py`: bottle-приложение `make_app(settings, token, store_factory)`, проверка `X-RC-Token`/`?t=`, JSON-ошибки по contracts/gui-api.md, `/api/state` (AppState), `/media/<job_id>/<path>` через `static_file` с Range и защитой пути, отдача `index.html` с подставленным токеном
- [X] T014 `src/reelsclipper/gui/app.py` и команда `reelsclipper gui` в `cli.py`: окно pywebview 1100×720 (min 860×560, фон по теме), `--browser`, `--port`; `--demo` использует `src/reelsclipper/gui/demo.py` (временная папка с задачами, клипами-заглушками, очередью; без сети и моделей)
- [X] T015 [P] Каркас интерфейса `src/reelsclipper/gui/static/index.html`, `app.css`, `app.js`: левая колонка из 4 разделов, роутинг по хешу, `api()` с токеном, опрос `/api/state` по R5 (1 с при работе, 15 с без, пауза при `visibilitychange`), тосты ошибок, светлая/тёмная тема, все тексты на русском

**Checkpoint**: `reelsclipper gui --browser --demo` открывает пустые разделы, CLI работает как раньше.

---

## Phase 3: User Story 1 - От ссылки до клипов в окне (P1) 🎯 MVP

**Goal**: ссылка → задача → прогресс → клипы в окне, продолжение после сбоя.

**Independent Test**: в окне вставить ссылку на тестовый ролик, дождаться клипов без терминала; клипы те же, что у `reelsclipper run`.

- [X] T016 [P] [US1] Контрактные тесты задач в `tests/contract/test_gui_jobs.py`: `POST /api/jobs` (неверный URL 400, успех 202 с WorkerRun), `GET /api/jobs`, `GET /api/jobs/<id>` (форма JobView, ссылки `/media`), `resume` 409 для идущей, `stages/<s>`, `reveal`, `workers/<id>/log` (воркеры подменены фейковым `spawn`)
- [X] T017 [P] [US1] Интеграционный тест `tests/integration/test_gui_worker_run.py`: воркер `run` на синтетическом ролике с фейковыми адаптерами (как `tests/harness.py`) даёт те же клипы, что CLI; закрытие «окна» (остановка сервера) не прерывает воркер
- [X] T018 [US1] Ручки задач в `src/reelsclipper/gui/server.py` (contracts/gui-api.md › Задачи): список, создание через `spawn_worker('run')`, JobView (этапы, клипы с оценкой и причиной из отчёта, превью), resume, stage, reveal (`open`/`xdg-open`/`explorer`), лог воркера; превью клипа `work/thumbs/clip_NN.jpg` ffmpeg-ом по требованию
- [X] T019 [US1] Экран «Задачи» в `static/app.js`/`app.css` (contracts/screens.md › 1): поле ссылки с проверкой, переключатель ручного выбора, кнопка «Нарезать», список с бейджами статусов, карточка задачи с этапами, прогрессом и «≈ N мин», ошибка одной фразой + «Продолжить» + «Подробнее», сетка клипов 9:16 с плеером, «Открыть папку»
- [X] T020 [US1] Задачи из терминала и прерванные: замок задачи `work/.running.lock` на время `Pipeline.run` (`src/reelsclipper/locks.py`), `Store.fail_stale_running` не трогает задачи с удержанным замком; `/api/state` показывает задачи, запущенные CLI, как идущие; задача в `running` без замка и мёртвые воркеры → «прервана» с «Продолжить» (`worker.reap`) в `src/reelsclipper/gui/server.py`

**Checkpoint**: MVP: нарезка полностью из окна.

---

## Phase 4: User Story 2 - Instagram: вход, подготовка и очередь (P1)

**Goal**: вход в Instagram, подготовка, правка текста, очередь, публикация сейчас, планировщик, всё из окна.

**Independent Test**: подключить аккаунт, подготовить задачу, поставить в очередь, «Опубликовать сейчас», включить планировщик; план в окне совпадает с `reelsclipper queue list`.

- [X] T021 [P] [US2] Контрактные тесты Instagram в `tests/contract/test_gui_ig.py`: login (пустой 422, личный аккаунт 422, неверный 401, успех 200 и токен в фейковом keyring, нет токена ни в одном ответе и логе), logout (пауза), `GET /api/ig` с квотой; `FakeInstagram` из тестов 002
- [X] T022 [P] [US2] Контрактные тесты публикаций в `tests/contract/test_gui_queue.py`: prepare 202, caption (хук > 6 слов 422 с полем, опубликованный клип 409, успех 202), queue 200/409, `GET /api/queue`, move/remove/restore/retry, `now` дважды подряд даёт тот же воркер, scheduler GET/POST с фейковым runner
- [X] T023 [P] [US2] Интеграционный тест `tests/integration/test_gui_publish_once.py`: «Опубликовать сейчас» из окна одновременно с проходом `publish --due` даёт ровно одну публикацию (SC-006), фейковый Instagram
- [X] T024 [US2] Ручки Instagram и планировщика в `src/reelsclipper/gui/server.py` через `services.py` (contracts/gui-api.md › Instagram): токен только в памяти запроса → `secrets.set_token`, ответы без токена
- [X] T025 [US2] Ручки подготовки и очереди в `src/reelsclipper/gui/server.py` (contracts/gui-api.md › Публикации): prepare и caption через воркеры, план очереди с `slot_local`, `status_label`, `caption_start`; `now` через `spawn_worker('publish_now')` с дедупликацией по живому воркеру той же публикации
- [X] T026 [US2] Экран «Instagram» в `static/app.js` (contracts/screens.md › 3): 4 шага инструкции, скрытое поле ключа, «Подключить», карточка аккаунта с квотой, «Отключить» с подтверждением
- [X] T027 [US2] Блок «Публикация» на карточке задачи и экран «Публикации» в `static/app.js` (contracts/screens.md › 1, 2): «Подготовить к публикации», Reel-версии с хуком, описанием, хэштегами и источником текста, редактор с проверкой лимитов до отправки, «В очередь»; план с действиями в строке, фильтр, переключатель «Публиковать автоматически», следующая публикация, плашки паузы и истёкшего доступа

---

## Phase 5: User Story 3 - Ручной выбор моментов (P2)

**Goal**: выбор кандидатов в окне.

**Independent Test**: задача с ручным выбором, отметить 5 кандидатов, нарезаны ровно они.

- [X] T028 [P] [US3] Контрактные тесты в `tests/contract/test_gui_pick.py`: `GET candidates` (порядок по оценке, поля), `POST pick` с 4 и 11 номерами 422, с 5 номерами 202, `default` 202
- [X] T029 [US3] Ручки кандидатов и выбора в `src/reelsclipper/gui/server.py` через `pipeline.accept_selection`/воркер `pick`; кадр кандидата по требованию в `work/thumbs/cand_NN.jpg`
- [X] T030 [US3] Экран кандидатов в `static/app.js` (contracts/screens.md › 1): список с отметками, время, оценка, причина, текст, предпросмотр фрагмента из исходника (`#t=start,end`), счётчик «выбрано N из 5–10», «Нарезать выбранные», «Лучшие автоматически»

---

## Phase 6: User Story 4 - Настройки и проверка окружения (P2)

**Goal**: настройки и doctor в окне.

**Independent Test**: сменить время публикации в окне, поставить задачу в очередь, слоты по новому времени; выключенная Ollama видна в проверке с подсказкой.

- [X] T031 [P] [US4] Контрактные тесты в `tests/contract/test_gui_settings.py`: `GET/PUT /api/settings` (неверное время 422 с полем, 4 времени 422, успех меняет `.env` во временной папке), `GET /api/doctor` (форма пунктов, подсказки при фейковой недоступной Ollama), уже запланированные слоты не сдвигаются
- [X] T032 [US4] Ручки настроек и doctor в `src/reelsclipper/gui/server.py` через `envfile.py` и `services.doctor_checks`; после сохранения сервер перечитывает `Settings`
- [X] T033 [US4] Экран «Настройки» в `static/app.js` (contracts/screens.md › 4): поля публикации и нарезки, ошибки у полей, «Сохранить», блок «Проверка окружения»

---

## Phase 7: User Story 5 - Установка как обычное приложение (P2)

**Goal**: `ReelsClipper.app` в «Программах», один экземпляр, имя и иконка в Dock.

**Independent Test**: `reelsclipper app install`, открыть из Spotlight, повторный запуск выводит то же окно, окно ≤ 3 с.

- [X] T034 [P] [US5] Тесты бандла в `tests/unit/test_bundle.py`: структура `.app` во временной папке, `Info.plist` (plistlib: имя, идентификатор, иконка, минимальная версия), исполняемый скрипт с PATH Homebrew, `cd` в проект и `exec .venv/bin/python -m reelsclipper gui`, права 0755; `uninstall` удаляет только бандл; не-macOS код 2 (`tests/contract/test_cli_app.py`)
- [X] T035 [P] [US5] Тесты одного экземпляра в `tests/unit/test_single_instance.py`: второй захват `gui.lock` не удаётся, сообщение `show` доходит до колбэка первого, устаревший сокет удаляется
- [X] T036 [US5] `src/reelsclipper/gui/bundle.py` и команды `reelsclipper app install/uninstall` в `cli.py` (contracts/cli.md)
- [X] T037 [US5] `src/reelsclipper/gui/single.py` и подключение в `gui/app.py`: замок, сокет, `window.restore()`/`show()`; на macOS имя «ReelsClipper» и иконка в Dock через pyobjc (`NSBundle.mainBundle().infoDictionary()`, `NSApplication.setApplicationIconImage_`), без падения, если pyobjc нет

---

## Phase 8: Polish & Cross-Cutting

- [X] T038 [P] Playwright smoke `tests/gui/test_smoke.py` (маркер `gui`): поднять `gui --browser --demo`, пройти 4 раздела, карточку задачи, кандидатов, план, Instagram, Настройки; без ошибок в консоли; скриншоты в `tests/gui/out/` (в `.gitignore`)
- [X] T039 [P] Замер ресурсов: скрипт `scripts/measure_idle.py` (psutil во временном окружении) печатает CPU и RSS процесса окна за 60 с простоя; цифры при приёмке в `checklists/acceptance.md`
- [X] T040 [P] Обновить `docs/architecture.md`: окно, сервер, воркеры, сервисный слой, иерархия `gui/`, CI (маркер `gui`); `README.md`: установка приложения, разделы окна, статус 003
- [X] T041 Покрытие `core/` ≥ 80%, ruff, ruff format, mypy strict, `pytest -m "not models and not instagram and not gui"` и `pytest -m gui` в облаке; `graphify update .`
- [ ] T042 Совместная приёмка 001+002+003 на Mac владельца по [quickstart.md](quickstart.md) через Remote Control: установка `.app`, нарезка из окна, вход в Instagram (ключ вводит владелец), подготовка, «Опубликовать сейчас», планировщик, настройки, замер простоя; итоги в `specs/003-desktop-gui/checklists/acceptance.md`, закрыть T051 в `specs/002-instagram-publishing/tasks.md` и `checklists/acceptance.md`

> Отклонения при реализации: контрактные тесты задач, Instagram, очереди, выбора и настроек
> (T016, T021, T022, T028, T031) собраны в одном файле `tests/contract/test_gui_api.py`,
> интеграционные (T017, T023) в `tests/integration/test_gui_worker.py`. Smoke (T038) идёт
> скриптом Playwright на Node (`tests/gui/smoke.js`) из `tests/gui/test_smoke.py`.

---

## Dependencies & Execution Order

- Phase 1 → Phase 2 → US1 → US2 → US3, US4, US5 (любой порядок) → Polish.
- Внутри Phase 2: T008 → T009; T010, T011, T012 параллельно; T013 после T008, T010–T012;
  T014 после T013; T015 параллельно с T013.
- US2 использует карточку задачи из US1 (T019) для блока «Публикация».
- Внутри истории: тесты → ручки сервера → экран.

### Parallel Opportunities

- Phase 1: T002, T003.
- Phase 2: тесты T004–T007; затем T010, T011, T012, T015.
- US1: T016, T017; US2: T021, T022, T023; US3–US5 полностью независимы друг от друга.
- Polish: T038, T039, T040.

### Parallel Example: User Story 2

```text
Task: "Контрактные тесты Instagram в tests/contract/test_gui_ig.py"
Task: "Контрактные тесты публикаций в tests/contract/test_gui_queue.py"
Task: "Интеграционный тест однократной публикации в tests/integration/test_gui_publish_once.py"
```

## Implementation Strategy

- **MVP**: Phase 1 + 2 + US1: нарезка целиком из окна (`reelsclipper gui`).
- **Инкремент 2**: US2, вход в Instagram, подготовка, очередь и планировщик в окне, то есть
  всё, что нужно для отложенной приёмки 002.
- **Инкремент 3**: US3 + US4 + US5 (ручной выбор, настройки, `.app`) одной PR.
- Поставка: одна PR на инкремент (Setup + Foundational, US1, US2, US3–US5, Polish), каждая
  через issue → PR → review → merge с зелёным CI. Затем совместная приёмка T042 на Mac.
