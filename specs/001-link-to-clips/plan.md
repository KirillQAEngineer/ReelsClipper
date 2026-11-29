# Implementation Plan: От ссылки до готовых клипов

**Branch**: `claude/project-thread-jmz6n5` | **Date**: 2026-11-29 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/001-link-to-clips/spec.md`

## Summary

Владелец запускает `reelsclipper run <ссылка>`, и локальный конвейер из шести этапов
(загрузка → анализ → выбор моментов → нарезка → замена метаданных → отчёт) превращает
длинный ролик в N = clamp(⌈D/6⌉, 5, 10) вертикальных клипов 1080×1920 длиной 30–60 с.

Технический подход:

- Загрузка через yt-dlp (Python API) с проверкой длины, плейлиста и прямого эфира до
  скачивания.
- Анализ полностью на ПК: транскрипт с таймкодами слов (faster-whisper `small`, int8 на
  CPU), громкость по окнам (numpy по 16 кГц WAV), смены сцен (ffmpeg `scdet`).
- Окна-кандидаты 30–60 с строятся только по границам фраз из транскрипта (или по паузам
  и сменам сцен, если речи нет). Эвристика ранжирует все окна, лучшие получают смысловую
  оценку локальной LLM через Ollama (Qwen2.5 3B, выбор владельца 2026-11-29) со строгим JSON-ответом.
  Без Ollama конвейер не падает: оценка только эвристикой, уверенность понижается.
- Выбор без пересечений жадно по оценке; режим `--pick` показывает ⌈1,5·N⌉ кандидатов и
  ждёт выбора 5–10 в терминале или в редактируемом `candidates.json`.
- Рефрейм в 9:16: лица находит OpenCV YuNet, говорящий определяется по активности рта,
  без лиц кадр следует за движением, иначе центр. Траектория сглаживается, кадры режутся
  в OpenCV и кодируются ffmpeg (H.264 + AAC, MP4, `+faststart`). Вертикальный или
  квадратный исходник вписывается с размытым фоном, без растягивания.
- Метаданные: перепаковка без перекодирования с `-map_metadata -1 -map_chapters -1`,
  bitexact-флагами и новыми `creation_time` и UUID; затем автоматическая сверка ffprobe
  (и exiftool, если установлен) с исходником плюс поиск строк исходника (название, ID,
  автор) в байтах файла. Брак остаётся в `work/rejected/`, задача падает.
- Состояние задач и этапов в SQLite, результаты этапов файлами в папке задачи с атомарной
  записью. Отчёт `report.json` + `report.md`, лог `job.log` (JSON Lines), уведомление на
  ПК через desktop-notifier.

## Technical Context

**Language/Version**: Python 3.12+ (конституция), зависимости через `uv` и `pyproject.toml`

**Primary Dependencies**: yt-dlp, faster-whisper, ollama (Python-клиент к локальному
Ollama), opencv-python-headless (YuNet), numpy, typer + rich (CLI), pydantic +
pydantic-settings (модели и конфиг), platformdirs, desktop-notifier. Внешние бинарники:
ffmpeg/ffprobe (обязательно), Ollama (желательно), exiftool (опционально).

**Storage**: SQLite (`<data_dir>/reelsclipper.db`) для задач и статусов этапов; файлы
этапов в папке задачи (см. [contracts/job-folder.md](contracts/job-folder.md))

**Testing**: pytest, pytest-cov; синтетические ролики генерирует ffmpeg в фикстурах;
загрузчик, Whisper и Ollama подменяются фейками; ruff, mypy в CI

**Target Platform**: ПК владельца: Windows 10+, macOS 13+, Linux x86_64/arm64; от 8 ГБ ОЗУ,
GPU не обязателен (CUDA ускоряет Whisper, если есть)

**Project Type**: CLI-приложение (один Python-пакет)

**Performance Goals**: SC-001: ролик 60 мин обрабатывается ≤ 60 мин после загрузки на CPU
без GPU. Бюджет (4 ядра): транскрипция ~10 мин, громкость и сцены ~5 мин, оценка LLM
до 30 окон ~8 мин, рефрейм и кодирование 10 клипов ~15 мин, метаданные и отчёт < 1 мин.
Итого ~40 мин, запас ~20 мин.

**Constraints**: всё офлайн после загрузки ролика и моделей; видео, звук и текст не
покидают ПК (FR-005); пик памяти ≤ 6 ГБ при 8 ГБ ОЗУ; место на диске ≈ 3× исходника;
клипы 30–60 с, 1080×1920, H.264 High + AAC 48 кГц, 30 fps (или исходные 24–60 fps)

**Scale/Scope**: один пользователь, одна задача за раз, исходник 5 мин – 3 ч, до 10 клипов

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Принцип | Как выполняется в плане | Статус |
|---|---|---|
| I. Сквозной конвейер | 6 независимых этапов, каждый модуль `reelsclipper.stages.*` с CLI-входом `reelsclipper stage <имя> <задача>`; перезапуск с первого незавершённого этапа; ручной выбор только опция `--pick`. Публикация и расписание вне фичи 001 (спека), этап появится в следующей фиче. | PASS |
| II. Локально и бесплатно | Все зависимости бесплатные и open source; Whisper, YuNet и Qwen2.5 работают на ПК; сеть только для загрузки ролика и моделей; облачных LLM нет. | PASS |
| III. Формат и качество | 1080×1920 H.264+AAC MP4; N по формуле спеки; резка по границам фраз из таймкодов слов; рефрейм по говорящему; оценка и причина у каждого кандидата в `candidates.json` и отчёте. | PASS |
| IV. Метаданные (NON-NEGOTIABLE) | Полный сброс при перепаковке, новые `creation_time` и UUID на клип, автопроверка ffprobe/exiftool + поиск строк в байтах, брак не попадает в `clips/`, отдельный тест на это. | PASS |
| V. Официальные API, права, секреты | Instagram в фиче нет. Секретов в фиче нет, `.env.example` только с путями и именами моделей. README предупреждает о правах на ролики. Обход DRM и входа в аккаунт не делается. | PASS |
| VI. Тестирование | pytest до или вместе с кодом для ядра (`core/`: формула N, окна, выбор, рефрейм-траектория, метаданные); интеграционный тест полного конвейера на синтетическом ролике без сети; CI: ruff, mypy, pytest, покрытие `core/` ≥ 80%. | PASS |
| VII. Наблюдаемость и простота | `job.log` JSONL, `report.json`/`report.md`, `reelsclipper status`, уведомление на ПК при успехе и ошибке. Без веб-сервера, очередей и ORM: SQLite через stdlib `sqlite3`. | PASS |
| Технологические ограничения | Python 3.12, uv, ffmpeg, yt-dlp, faster-whisper, Ollama, SQLite, CLI, конфиг через `.env`/переменные `REELSCLIPPER_*`, без захардкоженных путей. | PASS |

Повторная проверка после Phase 1 (data-model, contracts, quickstart): нарушений нет, раздел
Complexity Tracking содержит только обоснование трёх неочевидных зависимостей.

## Project Structure

### Documentation (this feature)

```text
specs/001-link-to-clips/
├── plan.md              # этот файл
├── research.md          # Phase 0: выбор библиотек, моделей и алгоритмов
├── data-model.md        # Phase 1: сущности, поля, переходы состояний
├── quickstart.md        # Phase 1: как запустить и проверить фичу
├── contracts/
│   ├── cli.md                    # команды, флаги, коды выхода, вывод
│   ├── job-folder.md             # раскладка папки задачи
│   ├── candidates.schema.json    # кандидаты (режим выбора)
│   └── report.schema.json        # итоговый отчёт
├── checklists/requirements.md
└── tasks.md             # Phase 2: /speckit-tasks (не создаётся этим шагом)
```

### Source Code (repository root)

```text
pyproject.toml            # пакет reelsclipper, entry point `reelsclipper`, ruff/mypy/pytest
uv.lock
.env.example              # REELSCLIPPER_* настройки (пути, модели), без секретов
src/reelsclipper/
├── __init__.py
├── __main__.py           # python -m reelsclipper
├── cli.py                # Typer: run, pick, status, jobs, stage, doctor
├── config.py             # pydantic-settings, platformdirs
├── models.py             # pydantic-модели из data-model.md
├── store.py              # SQLite: задачи и статусы этапов
├── pipeline.py           # оркестратор: порядок этапов, возобновление, уведомления
├── joblog.py             # JSONL-лог задачи
├── notify.py             # уведомления на ПК (desktop-notifier, фолбэк в лог)
├── core/                 # чистая логика без I/O, покрытие ≥ 80%
│   ├── count.py          # N = clamp(ceil(D/6), 5, 10)
│   ├── windows.py        # окна 30–60 с по границам фраз/пауз
│   ├── scoring.py        # эвристическая оценка, смешивание с LLM, причины
│   ├── selection.py      # выбор без пересечений, валидация выбора владельца
│   ├── reframe.py        # выбор говорящего, сглаживание траектории кропа
│   └── metadata_check.py # сравнение тегов исходника и клипа
├── adapters/             # обёртки внешних инструментов, подменяются фейками в тестах
│   ├── downloader.py     # yt-dlp: probe + download
│   ├── ffmpeg.py         # ffprobe, извлечение WAV, scdet, кодирование, перепаковка
│   ├── transcriber.py    # faster-whisper
│   ├── llm.py            # Ollama, JSON-схема ответа
│   ├── faces.py          # OpenCV YuNet (модель скачивается в кэш при первом запуске)
│   └── exiftool.py       # опциональная проверка
└── stages/               # каждый этап: run(job) -> пишет файлы, идемпотентен
    ├── download.py
    ├── analyze.py
    ├── select.py
    ├── render.py
    ├── metadata.py
    └── report.py

tests/
├── conftest.py           # синтетические ролики через ffmpeg (testsrc + sine + теги)
├── fakes.py              # FakeDownloader, FakeTranscriber, FakeLLM
├── unit/                 # core/*, store, config
├── contract/             # CLI (коды выхода, вывод), схемы report/candidates
└── integration/          # полный конвейер без сети, возобновление, брак метаданных

.github/workflows/ci.yml  # ruff, mypy, pytest + coverage gate на core/
docs/architecture.md      # обновляется в каждом PR
```

**Structure Decision**: один пакет `src/reelsclipper` с разделением на `core/` (чистая
логика, тестируется без ffmpeg и моделей), `adapters/` (внешние инструменты за узкими
интерфейсами, которые подменяются фейками) и `stages/` (по одному модулю на этап
конституции, каждый запускается отдельно). Веб-части и нескольких пакетов нет.

## Complexity Tracking

Нарушений конституции нет. Обоснование неочевидных решений (принцип VII, YAGNI):

| Решение | Зачем нужно | Почему проще не подходит |
|---|---|---|
| OpenCV + YuNet для лиц | FR-014: говорящий в кадре, SC-004 ≥ 90% | Центр-кроп нарушает FR-014; MediaPipe тяжелее и хуже ставится на Windows/arm64; YuNet это 230 КБ ONNX внутри уже нужного OpenCV |
| Рендер кадров через OpenCV → pipe в ffmpeg | Плавный динамический кроп по траектории | Фильтр `crop` с выражениями ffmpeg не умеет произвольную траекторию без сотен `sendcmd`; разрезание на статичные куски даёт рывки |
| desktop-notifier | FR-024: уведомление на Windows, macOS и Linux одним API | `notify-send`/`osascript`/PowerShell по отдельности это три ветки кода и три набора багов |
