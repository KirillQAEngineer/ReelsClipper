---

description: "Задачи реализации фичи 001 «От ссылки до готовых клипов»"
---

# Tasks: От ссылки до готовых клипов

**Input**: Design documents from `specs/001-link-to-clips/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: обязательны. Конституция, принцип VI: тесты pytest пишутся до или вместе с
кодом ядра (`core/`), интеграционный тест гоняет полный конвейер без сети, CI (ruff, mypy,
pytest, покрытие `core/` ≥ 80%) зелёный перед merge. Поэтому в каждой истории тесты идут
первыми и должны падать до реализации.

**Organization**: задачи сгруппированы по историям из spec.md (US1 P1, US2 P2, US3 P3),
каждая история проверяется отдельно.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: можно делать параллельно (другой файл, нет зависимости от незавершённых задач)
- **[Story]**: история из spec.md (US1, US2, US3)
- В каждой задаче точный путь к файлу

## Path Conventions

Один пакет: `src/reelsclipper/`, тесты в `tests/` в корне репозитория (plan.md, Project
Structure). Ссылки вида `data-model.md › Job.id` указывают на каноническое правило поля;
ограничения в задачах не дублируются, кроме явно отмеченных сужений.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: пакет, зависимости, линтеры, CI

- [ ] T001 Создать `pyproject.toml`: пакет `reelsclipper`, Python ≥ 3.12, зависимости из plan.md (yt-dlp, faster-whisper, ollama, opencv-python-headless, numpy, typer, rich, pydantic, pydantic-settings, platformdirs, desktop-notifier), dev-группа (pytest, pytest-cov, jsonschema, ruff, mypy), entry point `reelsclipper = "reelsclipper.cli:app"`, настройки ruff/mypy/pytest (маркер `models`), затем `uv lock` → `uv.lock`
- [ ] T002 Создать скелет пакета по plan.md: `src/reelsclipper/__init__.py` (версия), `src/reelsclipper/__main__.py` (вызов `cli.app`), пустые `src/reelsclipper/core/__init__.py`, `src/reelsclipper/adapters/__init__.py`, `src/reelsclipper/stages/__init__.py`, папки `tests/unit/`, `tests/contract/`, `tests/integration/`
- [ ] T003 [P] Создать `.env.example` со всеми переменными из contracts/cli.md (раздел «Конфигурация») и комментариями, без секретов
- [ ] T004 [P] Дополнить `.gitignore`: `.env`, `.venv/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `.coverage`, `htmlcov/`
- [ ] T005 [P] Создать `.github/workflows/ci.yml` по research.md R11: ubuntu-latest, `apt-get install ffmpeg`, `uv sync`, `ruff check`, `ruff format --check`, `mypy src`, `pytest -m "not models" --cov=reelsclipper.core --cov-fail-under=80`

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: конфиг, модели, хранилище задач, лог, уведомления, фикстуры и фейки, общие для всех историй

**⚠️ CRITICAL**: ни одна история не начинается до завершения этой фазы

- [ ] T006 [P] Тесты конфига в `tests/unit/test_config.py`: значения по умолчанию из contracts/cli.md, чтение `REELSCLIPPER_*` и `.env`, отказ при нелокальном `REELSCLIPPER_OLLAMA_HOST` (FR-005), пустая `REELSCLIPPER_LLM_MODEL` = без LLM, переопределяемые пороги `min_source_s`, `max_source_s`, `clip_min_s`, `clip_max_s` (research.md R11)
- [ ] T007 Реализовать `src/reelsclipper/config.py`: pydantic-settings, папки по умолчанию из platformdirs, валидатор локального адреса Ollama (только `127.0.0.1`, `localhost`, `::1`), пороги длительности с дефолтами 300 / 10 800 / 30 / 60 с
- [ ] T008 [P] Тесты моделей в `tests/unit/test_models.py`: валидация и отказ на нарушение каждого ограничения из data-model.md, сериализация в JSON с временем UTC ISO 8601 и таймкодами с 3 знаками
- [ ] T009 [P] Реализовать pydantic-модели в `src/reelsclipper/models.py`: перечисление `Stage` (порядок из data-model.md › Job, FR-021); `Job` с полями data-model.md › Job.id, Job.source_key, Job.mode, Job.status, Job.current_stage, Job.error; `StageRun` с data-model.md › StageRun.stage, StageRun.status, StageRun.outputs; `SourceVideo` с data-model.md › SourceVideo.duration_s, SourceVideo.width, SourceVideo.height, SourceVideo.orientation, SourceVideo.language, SourceVideo.original_metadata; `Transcript`, `Signals` (data-model.md › Transcript, Signals); `MomentCandidate` с data-model.md › MomentCandidate.rank, MomentCandidate.id, MomentCandidate.start_s, MomentCandidate.end_s, MomentCandidate.score, MomentCandidate.heuristic_score, MomentCandidate.llm_score, MomentCandidate.reason, MomentCandidate.confidence, MomentCandidate.selected; `Clip` с data-model.md › Clip.index, Clip.file, Clip.duration_s, Clip.width, Clip.height, Clip.reframe, Clip.new_metadata; `MetadataCheck` с data-model.md › MetadataCheck.passed, MetadataCheck.leaked_fields, MetadataCheck.tools; `JobReport` (data-model.md › JobReport). Сужение: пороги длительности `SourceVideo.duration_s` и клипа берутся из `config.py`, а не константами, чтобы тесты ставили маленькие значения
- [ ] T010 [P] Тесты хранилища в `tests/unit/test_store.py`: создание задачи с 6 записями `StageRun` в `pending`, поиск по `source_key`, смена статусов по переходам из data-model.md › Job (Переходы статуса), `done` этапа засчитывается только при существовании всех `outputs`, список задач с лимитом
- [ ] T011 Реализовать `src/reelsclipper/store.py`: stdlib `sqlite3` в режиме WAL, таблицы `jobs` и `stages`, генерация data-model.md › Job.id (`YYYYMMDD-HHMMSS-<6 hex>`, без названия и ID ролика), индекс по data-model.md › Job.source_key, хранение data-model.md › StageRun.outputs относительно `job_dir`, функции `create_job`, `get_job`, `find_by_source_key`, `list_jobs`, `set_stage`, `stage_is_done` (зависит от T009)
- [ ] T012 [P] Реализовать JSONL-лог в `src/reelsclipper/joblog.py`: stdlib `logging` с JSON-форматтером (`ts`, `level`, `stage`, `event`, поля) в `<job_dir>/job.log` и короткие строки rich в терминал (FR-023, research.md R10); тест в `tests/unit/test_joblog.py`
- [ ] T013 [P] Реализовать уведомления в `src/reelsclipper/notify.py`: desktop-notifier с заголовком «ReelsClipper», отключение через `REELSCLIPPER_NOTIFY`, фолбэк в лог и звуковой сигнал терминала, если система уведомлений недоступна (FR-024); тест фолбэка в `tests/unit/test_notify.py`
- [ ] T014 Реализовать общие помощники этапов в `src/reelsclipper/stages/__init__.py`: протокол этапа `run(job, ctx) -> list[Path]`, контекст с конфигом, адаптерами и логом, атомарная запись `*.tmp` → rename для JSON/текста/файлов, таблица обязательных выходов из contracts/job-folder.md (раздел «Выходы этапов»)
- [ ] T015 [P] Фикстуры синтетических роликов в `tests/conftest.py` по research.md R11: ffmpeg `testsrc2`/`color` + `sine`, 320×240, 12 fps, с тегами title/comment/creation_time/location, главами и обложкой; варианты горизонтальный, вертикальный, без речи; временные `jobs_dir` и `data_dir`, маленькие пороги длительности
- [ ] T016 [P] Фейки в `tests/fakes.py`: `FakeDownloader` (копирует локальный файл, отдаёт `info.json` с title/id/uploader/webpage_url, умеет имитировать отказы из contracts/cli.md «Тексты отказа»), `FakeTranscriber` (заданные фразы со словами и таймкодами), `FakeLLM` (детерминированный JSON по схеме research.md R5, режим «недоступна»)

**Checkpoint**: фундамент готов, истории можно начинать

---

## Phase 3: User Story 1 - Ссылка на ролик превращается в готовые клипы (Priority: P1) 🎯 MVP

**Goal**: `reelsclipper run <ссылка>` без вопросов проходит все 6 этапов и кладёт N клипов
9:16 с новыми метаданными, `report.json` и `report.md` в папку задачи (FR-001…FR-020,
FR-023, FR-024).

**Independent Test**: интеграционный тест на синтетическом ролике с фейками даёт ровно N
клипов 1080×1920 нужной длины, `metadata_check.passed = true` у каждого, валидный по схеме
отчёт; вручную по quickstart.md «US1» на реальном ролике 40 мин получается 7 клипов.

### Tests for User Story 1 ⚠️

> Пишутся первыми и должны падать до реализации

- [ ] T017 [P] [US1] Тесты формулы N в `tests/unit/test_count.py`: 300 с → 5, 20 мин → 5, 40 мин → 7, 60 мин → 10, 2 ч → 10, 10 800 с → 10, граница 36 мин → 6 и 36 мин + 1 с → 7 (FR-006)
- [ ] T018 [P] [US1] Тесты окон в `tests/unit/test_windows.py`: окна 30–60 с только по границам слов с отступами −0,15 / +0,25 с без захода в соседнее слово, перебор всех стартовых фраз, окна без речи по паузам и сменам сцен с низкой уверенностью (FR-008, FR-010, research.md R4)
- [ ] T019 [P] [US1] Тесты оценки в `tests/unit/test_scoring.py`: признаки эвристики (громкость, плотность речи, вопросы и восклицания, смех, «крючок» в первых 3 с, смены сцен, законченность) дают оценку 0–100 и русские фразы причины; смешивание `0.6·llm + 0.4·heuristic`; без LLM оценка = эвристика и уверенность на уровень ниже; score < 40 → `low` (FR-007)
- [ ] T020 [P] [US1] Тесты автоматического выбора в `tests/unit/test_selection.py`: жадно по оценке, зазор ≥ 1 с, при равенстве раньше в ролике, K = ⌈1,5·N⌉ непересекающихся кандидатов, `selected` = лучшие N, укорачивание окон к 30 с при нехватке, пометка слабых (FR-006, FR-009, research.md R6)
- [ ] T021 [P] [US1] Тесты траектории кропа в `tests/unit/test_reframe.py`: выбор говорящего по активности рта и совпадению с речью, крупнейшее лицо при равенстве, удержание 1,5 с при смене говорящего, мёртвая зона 8%, ограничение скорости, фолбэк движение → центр, вертикальный и квадратный исходник → `letterbox` без растягивания (FR-014, research.md R7)
- [ ] T022 [P] [US1] Тесты сверки метаданных в `tests/unit/test_metadata_check.py`: находит утечку любого тега исходника длиной ≥ 3 кроме нейтральных, главы, обложку, ключи GPS/устройства, совпадение `creation_time` с исходником, повтор uid между клипами, строки из `info.json` в байтах файла в UTF-8 и UTF-16 (FR-016, FR-017, FR-019, research.md R8)
- [ ] T023 [P] [US1] Контрактный тест отчёта в `tests/contract/test_report_schema.py`: `report.json` из конвейера валиден по `specs/001-link-to-clips/contracts/report.schema.json`, `candidates.json` валиден по `contracts/candidates.schema.json`
- [ ] T024 [P] [US1] Контрактный тест команды `run` в `tests/contract/test_cli_run.py`: код 0 и последняя строка stdout это путь к `clips/`, строки прогресса `[k/6]`, код 4 и точный текст для каждого отказа из contracts/cli.md «Тексты отказа», код 1 при ошибке этапа, ошибка одной фразой в stderr (FR-003, SC-007)
- [ ] T025 [P] [US1] Интеграционный тест полного конвейера в `tests/integration/test_pipeline_auto.py`: синтетический горизонтальный ролик + фейки, проверка числа клипов, 1080×1920, длины, синхронности потоков, имён `clip_NN_<8hex>.mp4`, раскладки папки по contracts/job-folder.md, отсутствия исходных метаданных, уведомления об успехе (SC-002, SC-003)
- [ ] T026 [P] [US1] Интеграционный тест брака метаданных в `tests/integration/test_metadata_leak.py`: подменённая перепаковка оставляет тег исходника → клип в `work/rejected/`, не в `clips/`, задача `failed`, уведомление об ошибке (FR-019, конституция IV)
- [ ] T027 [P] [US1] Интеграционный тест вертикального ролика и ролика без речи в `tests/integration/test_pipeline_edge.py`: вертикальный → `reframe = letterbox` без растягивания, без речи → клипы создаются с `confidence = low` (Edge Cases spec.md)

### Implementation for User Story 1

**Ядро (`core/`, без I/O)**

- [ ] T028 [P] [US1] Реализовать `src/reelsclipper/core/count.py`: `clip_count(duration_s)` по правилу из data-model.md › MomentCandidate (Инварианты, правило N)
- [ ] T029 [P] [US1] Реализовать `src/reelsclipper/core/windows.py`: построение окон по фразам и словам Transcript и по паузам/сменам сцен Signals, границы по data-model.md › MomentCandidate.start_s и MomentCandidate.end_s
- [ ] T030 [P] [US1] Реализовать `src/reelsclipper/core/scoring.py`: эвристика с причинами, отбор до `min(3·N, 30)` окон без сильного пересечения для LLM, смешивание оценок, заполнение data-model.md › MomentCandidate.score, MomentCandidate.heuristic_score, MomentCandidate.llm_score, MomentCandidate.reason, MomentCandidate.confidence
- [ ] T031 [P] [US1] Реализовать `src/reelsclipper/core/selection.py` (автоматический режим): K непересекающихся кандидатов, нумерация data-model.md › MomentCandidate.rank и MomentCandidate.id, отметка data-model.md › MomentCandidate.selected для лучших N
- [ ] T032 [P] [US1] Реализовать `src/reelsclipper/core/reframe.py`: треки лиц по IoU, выбор говорящего, сглаженная траектория x(t) окна 9:16, выбор режима data-model.md › Clip.reframe
- [ ] T033 [P] [US1] Реализовать `src/reelsclipper/core/metadata_check.py`: сравнение тегов исходника и клипа, байтовый поиск строк, результат data-model.md › MetadataCheck.passed, MetadataCheck.leaked_fields, MetadataCheck.tools

**Адаптеры (`adapters/`)**

- [ ] T034 [P] [US1] Реализовать `src/reelsclipper/adapters/downloader.py` по research.md R1: `probe(url)` через `extract_info(download=False)` с отказами (плейлист, `is_live`, `is_upcoming`, длительность вне data-model.md › SourceVideo.duration_s), `download(url, dest)` с форматом `bv*[height>=720]+ba/bv*+ba/b`, `merge_output_format=mp4`, `continuedl`; перевод `DownloadError` в русские фразы из contracts/cli.md; исключение `SourceRejected` с текстом для кода 4
- [ ] T035 [P] [US1] Реализовать `src/reelsclipper/adapters/ffmpeg.py`: проверка наличия ffmpeg/ffprobe, `probe` (format, streams, chapters в JSON), извлечение 16 кГц моно WAV, проход `scdet` и разницы кадров на 320 px (research.md R3), кодировщик кадров из stdin с параметрами research.md R7, перепаковка без перекодирования с флагами research.md R8
- [ ] T036 [P] [US1] Реализовать `src/reelsclipper/adapters/transcriber.py`: faster-whisper с моделью и устройством из конфига, `int8` на CPU и `float16` на CUDA, `word_timestamps=True`, `vad_filter=True`, язык ограничен data-model.md › SourceVideo.language (FR-011)
- [ ] T037 [P] [US1] Реализовать `src/reelsclipper/adapters/llm.py`: клиент Ollama к локальному адресу из конфига, `format=<JSON Schema>` из research.md R5, `temperature=0`, контекст 4096, один повтор при невалидном ответе, `available()` для деградации без LLM
- [ ] T038 [P] [US1] Реализовать `src/reelsclipper/adapters/faces.py`: OpenCV `FaceDetectorYN`, загрузка YuNet ONNX в кэш моделей `data_dir` с проверкой SHA-256 при первом запуске, детекция на кадрах 640 px
- [ ] T039 [P] [US1] Реализовать `src/reelsclipper/adapters/exiftool.py`: опциональный вызов `exiftool -j -G`, `None`, если не установлен

**Этапы (`stages/`)**

- [ ] T040 [US1] Реализовать `src/reelsclipper/stages/download.py`: probe → отказ до загрузки, загрузка в `source/video.mp4`, сохранение `source/info.json` и `source/source.json` (data-model.md › SourceVideo.orientation, SourceVideo.original_metadata), заполнение data-model.md › Job.source_key (зависит от T034, T035)
- [ ] T041 [US1] Реализовать `src/reelsclipper/stages/analyze.py`: WAV, транскрипт, громкость numpy (RMS 0,5 с, z-оценки), смены сцен, движение, `speech_ratio`, запись `analysis/transcript.json` и `analysis/signals.json`, язык в `source.json` (зависит от T035, T036)
- [ ] T042 [US1] Реализовать `src/reelsclipper/stages/select.py` (автоматический режим): окна → эвристика → LLM для короткого списка → выбор → `candidates.json`; предупреждение «LLM недоступна, оценка только по эвристике» в лог и данные отчёта (зависит от T029–T031, T037)
- [ ] T043 [US1] Реализовать `src/reelsclipper/stages/render.py`: для каждого `selected` анализ кадров 5 fps, траектория, кроп OpenCV → pipe в ffmpeg, звук по тем же `-ss`/`-t`, `work/render/clip_NN.mp4` и `clip_NN.json`; сверка длительностей потоков ffprobe, расхождение > 1 кадра = ошибка этапа (FR-013, FR-015, research.md R7) (зависит от T032, T035, T038)
- [ ] T044 [US1] Реализовать `src/reelsclipper/stages/metadata.py`: перепаковка с новыми data-model.md › Clip.new_metadata (`creation_time`, uid uuid4), имя по data-model.md › Clip.file, проверка `core/metadata_check` + exiftool, брак в `work/rejected/` и ошибка этапа, прошедшие в `clips/` (FR-016…FR-019) (зависит от T033, T035, T039)
- [ ] T045 [US1] Реализовать `src/reelsclipper/stages/report.py`: сборка `JobReport` (data-model.md › JobReport, data-model.md › Clip.index, Clip.duration_s фактическая по ffprobe, Clip.width, Clip.height), запись `report.json` и `report.md` по примеру contracts/job-folder.md (FR-020)

**Оркестрация и CLI**

- [ ] T046 [US1] Реализовать `src/reelsclipper/pipeline.py`: последовательный прогон этапов с записью `StageRun` (data-model.md › StageRun.status, StageRun.outputs), обновление data-model.md › Job.status, Job.current_stage, Job.error одной фразой, лог старта и конца этапа, уведомление при успехе и ошибке (FR-021, FR-023, FR-024) (зависит от T040–T045)
- [ ] T047 [US1] Реализовать `src/reelsclipper/cli.py`: Typer-приложение, команда `run <URL> [--new] [--jobs-dir]` с прогрессом `[k/6]` и выводом по contracts/cli.md, коды выхода 0/1/4, ошибки одной фразой в stderr (FR-001, SC-007) (зависит от T046)
- [ ] T048 [US1] Добавить в `src/reelsclipper/cli.py` команду `doctor`: ffmpeg/ffprobe и версия, Ollama и наличие модели с подсказкой `ollama pull qwen2.5:3b`, кэш Whisper и YuNet, exiftool, свободное место в `jobs_dir`; код 0, если обязательное на месте

**Checkpoint**: US1 работает и проверяется отдельно, это MVP

---

## Phase 4: User Story 2 - Выбор моментов из кандидатов (Priority: P2)

**Goal**: режим `--pick` и команда `pick`: владелец видит ⌈1,5·N⌉ кандидатов, отмечает 5–10,
клипы режутся только из отмеченных (FR-012).

**Independent Test**: `run --pick` на синтетическом ролике в неинтерактивном режиме даёт код
3 и `waiting_selection`; `pick --select` с 6 номерами даёт ровно 6 клипов с этими
`candidate_id`; выбор 3 номеров даёт код 2 и не запускает нарезку.

### Tests for User Story 2 ⚠️

- [ ] T049 [P] [US2] Тесты разбора и проверки выбора в `tests/unit/test_selection_pick.py`: `"1,3,5-8"` → номера, неверный синтаксис и номера вне списка → ошибка, меньше 5 или больше 10 → ошибка с текстом из contracts/cli.md, пустой выбор → лучшие N (US2-3, US2-4)
- [ ] T050 [P] [US2] Контрактный тест команды `pick` в `tests/contract/test_cli_pick.py`: `--select`, `--from-file`, `--default`, ввод номеров в терминале, код 2 и текст «Нужно выбрать от 5 до 10 клипов, выбрано: N», код 3 для `run --pick` без интерактивного терминала, таблица кандидатов отсортирована по оценке
- [ ] T051 [P] [US2] Интеграционный тест режима выбора в `tests/integration/test_pipeline_pick.py`: `run --pick` → `waiting_selection`, `pick --select` 6 номеров → 6 клипов, совпадающих с отмеченными; перевыбор после готовой задачи сбрасывает `render`, `metadata`, `report` в `pending` и пересобирает клипы (US2-1, US2-2)

### Implementation for User Story 2

- [ ] T052 [P] [US2] Добавить в `src/reelsclipper/core/selection.py` разбор строки выбора и проверку диапазона 5–10, применение выбора к data-model.md › MomentCandidate.selected; сужение для `pick`: 5 ≤ `count(selected)` ≤ 10 вместо ровно N (data-model.md › MomentCandidate, Инварианты)
- [ ] T053 [US2] Доработать `src/reelsclipper/stages/select.py`: в режиме data-model.md › Job.mode = `pick` после записи `candidates.json` этап не завершается, задача переходит в `waiting_selection` (data-model.md › Job.status); выход этапа `done` только после подтверждённого выбора
- [ ] T054 [US2] Добавить в `src/reelsclipper/pipeline.py` приём выбора: запись выбора в `candidates.json` атомарно, сброс последующих этапов в `pending` при перевыборе, продолжение с `render`
- [ ] T055 [US2] Добавить в `src/reelsclipper/cli.py` флаг `run --pick` (код 3 в неинтерактивном терминале) и команду `pick <JOB> [--select | --from-file | --default]` с таблицей rich (№, время, длина, оценка, уверенность, причина, начало текста), разрешение `JOB` как id, путь или `last`

**Checkpoint**: US1 и US2 работают независимо

---

## Phase 5: User Story 3 - Продолжение после сбоя (Priority: P3)

**Goal**: перезапуск задачи продолжает с первого незавершённого этапа, готовая задача не
пересоздаётся, состояние и причина ошибки видны в `status` (FR-021…FR-023).

**Independent Test**: задача прерывается во время `render`, повторный `run` той же ссылки не
пишет в `job.log` событие `download.start`, итоговый список `candidate_id` совпадает с
непрерванным запуском; третий `run` печатает «Задача уже готова: <путь>» с кодом 0.

### Tests for User Story 3 ⚠️

- [ ] T056 [P] [US3] Интеграционный тест возобновления в `tests/integration/test_resume.py`: прерывание после `download` и во время `render` (исключение из фейка), повторный `run` без повторной загрузки и без пересоздания готовых клипов, итог совпадает с непрерванным запуском, повторный `run` готовой задачи без дубликатов, `--new` создаёт вторую задачу (US3-1, US3-2, SC-006, Edge Cases «одна и та же ссылка»)
- [ ] T057 [P] [US3] Тесты состояния в `tests/unit/test_resume_state.py`: первый не `done` этап, этап `done` без файлов выходов считается незавершённым, задача в `running` без живого процесса при новом `run` считается `failed` с причиной «Прервано» (data-model.md › Job, Переходы статуса)
- [ ] T058 [P] [US3] Контрактный тест команд `status`, `jobs`, `stage` в `tests/contract/test_cli_status.py`: `status` показывает статус, этапы с временем, текущий этап и причину ошибки, `--json` по модели `Job` + `stages[]`; `jobs --limit`; `stage` с неготовым предыдущим этапом → код 2, `--force` сбрасывает последующие этапы (US3-3, FR-021)

### Implementation for User Story 3

- [ ] T059 [US3] Доработать `src/reelsclipper/pipeline.py`: старт с первого этапа, у которого нет `done` или не хватает файлов из data-model.md › StageRun.outputs; `done`-задача ничего не делает; задачи в `running` при старте помечаются `failed` «Прервано»; обработчик Ctrl+C оставляет этап незавершённым, задача `failed` «Прервано», код 130
- [ ] T060 [US3] Доработать `src/reelsclipper/cli.py` команду `run`: поиск существующей задачи по data-model.md › Job.source_key (после `probe`), продолжение или «Задача уже готова: <путь>», флаг `--new`
- [ ] T061 [P] [US3] Обработать нехватку места и обрыв загрузки в `src/reelsclipper/stages/download.py` и `src/reelsclipper/pipeline.py`: `OSError` ENOSPC → текст «Закончилось место на диске в <папка>...» из contracts/cli.md, докачка через `continuedl` при перезапуске
- [ ] T062 [US3] Добавить в `src/reelsclipper/cli.py` команды `status [JOB] [--json]`, `jobs [--limit]`, `stage <STAGE> <JOB> [--force]` по contracts/cli.md (FR-021, FR-023)

**Checkpoint**: все три истории работают независимо

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: документация, реальные модели, приёмка по quickstart

- [ ] T063 [P] Тест с реальными моделями в `tests/integration/test_real_models.py` с маркером `@pytest.mark.models`: короткий ролик через настоящие faster-whisper, Ollama и YuNet, без сети кроме локального Ollama; в CI не запускается
- [ ] T064 [P] Тест локальности в `tests/unit/test_privacy.py`: адаптеры `transcriber`, `llm`, `faces` не открывают сетевых соединений, кроме локального Ollama и разовой загрузки моделей в кэш (FR-005, конституция II)
- [ ] T065 [P] Обновить `docs/architecture.md`: статус «реализовано», фактическая структура `src/` и `tests/`, CI/CD из `.github/workflows/ci.yml`
- [ ] T066 [P] Обновить `README.md`: установка и запуск по quickstart.md, статус фичи 001, структура папок с `src/` и `tests/`, предупреждение о правах на ролики
- [ ] T067 Проверить покрытие `core/` ≥ 80% и зелёный CI (`ruff check`, `ruff format --check`, `mypy src`, `pytest`), дописать недостающие тесты в `tests/unit/`
- [ ] T068 Пройти сценарии `specs/001-link-to-clips/quickstart.md` разделы 1–3 на ПК владельца и записать результаты SC-001, SC-004, SC-005 в `specs/001-link-to-clips/checklists/acceptance.md`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: без зависимостей
- **Foundational (Phase 2)**: после Setup, блокирует все истории
- **US1 (Phase 3)**: после Foundational
- **US2 (Phase 4)**: после Foundational и этапов US1 (`select`, `render`, `metadata`, `report`, `pipeline`, `cli run`), потому что выбор владельца продолжает тот же конвейер
- **US3 (Phase 5)**: после Foundational и US1 (`pipeline`, `cli run`); от US2 не зависит
- **Polish (Phase 6)**: после нужных историй

### User Story Dependencies

- **US1 (P1)**: только Foundational
- **US2 (P2)**: дорабатывает `stages/select.py`, `pipeline.py`, `cli.py` из US1; проверяется отдельно своим тестом
- **US3 (P3)**: дорабатывает `pipeline.py`, `cli.py`, `stages/download.py` из US1; US2 и US3 можно делать параллельно, кроме правок одних файлов (`pipeline.py`, `cli.py`), которые делаются по очереди

### Within Each User Story

- Тесты пишутся первыми и падают до реализации
- `core/` → `adapters/` → `stages/` → `pipeline.py` → `cli.py`
- Внутри US1: T028–T033 и T034–T039 параллельны между собой; T040–T045 после своих ядра и адаптеров; T046 после всех этапов; T047, T048 после T046

### Parallel Opportunities

- Setup: T003, T004, T005
- Foundational: T006, T008, T010, T012, T013, T015, T016 (T007, T009, T011, T014 по зависимостям)
- US1: все тесты T017–T027; все модули ядра T028–T033; все адаптеры T034–T039
- US2: тесты T049–T051, затем T052 параллельно с подготовкой T053
- US3: тесты T056–T058; T061 параллельно с T059
- Polish: T063–T066

---

## Parallel Example: User Story 1

```bash
# Тесты US1 одновременно:
Task: "Тесты формулы N в tests/unit/test_count.py"
Task: "Тесты окон в tests/unit/test_windows.py"
Task: "Тесты оценки в tests/unit/test_scoring.py"
Task: "Тесты автоматического выбора в tests/unit/test_selection.py"
Task: "Тесты траектории кропа в tests/unit/test_reframe.py"
Task: "Тесты сверки метаданных в tests/unit/test_metadata_check.py"

# Ядро US1 одновременно:
Task: "core/count.py", "core/windows.py", "core/scoring.py",
      "core/selection.py", "core/reframe.py", "core/metadata_check.py"

# Адаптеры US1 одновременно:
Task: "adapters/downloader.py", "adapters/ffmpeg.py", "adapters/transcriber.py",
      "adapters/llm.py", "adapters/faces.py", "adapters/exiftool.py"
```

---

## Implementation Strategy

### MVP First (только US1)

1. Phase 1 Setup
2. Phase 2 Foundational
3. Phase 3 US1
4. **Стоп и проверка**: CI зелёный, quickstart.md «US1» на реальном ролике
5. Merge в `main` через issue → PR → review → merge

### Incremental Delivery

1. Setup + Foundational → фундамент (отдельный PR)
2. US1 → проверка → PR (MVP: владелец уже может выкладывать клипы вручную)
3. US2 → проверка → PR
4. US3 → проверка → PR
5. Polish → PR с документацией и приёмкой

Каждый PR обновляет `README.md` и `docs/architecture.md` (CLAUDE.md).

---

## Notes

- [P] = другой файл и нет зависимостей от незавершённых задач
- Метка истории связывает задачу с US из spec.md
- Коммит после каждой задачи или логической группы
- На любом checkpoint можно остановиться и проверить историю отдельно
- Внешние инструменты в тестах только через фейки из `tests/fakes.py`, сеть в тестах не используется (кроме `-m models`)
