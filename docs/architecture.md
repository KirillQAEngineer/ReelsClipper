# Архитектура ReelsClipper

Статус: спроектирована, план и задачи фичи 001 приняты, кода пока нет. Подробности решений:
[`specs/001-link-to-clips/plan.md`](../specs/001-link-to-clips/plan.md) и
[`research.md`](../specs/001-link-to-clips/research.md). Порядок реализации (68 задач, MVP = US1):
[`tasks.md`](../specs/001-link-to-clips/tasks.md).

## Конвейер

Одна задача = одна ссылка. Приложение работает на ПК владельца, анализ только локально.
Этапы независимые, каждый читает вход и пишет результат в папку задачи, поэтому
перезапуск продолжает с первого незавершённого этапа.

```
ссылка
  -> download   yt-dlp: проверка (5 мин–3 ч, не плейлист, не эфир), загрузка ≥720p
  -> analyze    ffmpeg WAV + faster-whisper small (слова с таймкодами),
                громкость (numpy), смены сцен (ffmpeg scdet)
  -> select     окна 30–60 с по границам фраз, эвристика, оценка Qwen2.5 3B (Ollama),
                выбор без пересечений; авто или --pick владельцем
  -> render     рефрейм 9:16: лица YuNet (OpenCV), говорящий по активности рта,
                сглаженный кроп -> ffmpeg H.264/AAC 1080×1920
  -> metadata   перепаковка без исходных метаданных, новые creation_time и uid,
                автопроверка ffprobe + байты (+ exiftool); брак в work/rejected
  -> report     report.json + report.md, уведомление на ПК
  -> [будущая фича] публикация через Instagram Graph API
```

| Этап | Фича | Спецификация |
|---|---|---|
| Загрузка, анализ, выбор, нарезка, метаданные, отчёт | 001 | [`spec.md`](../specs/001-link-to-clips/spec.md), [`plan.md`](../specs/001-link-to-clips/plan.md) |
| Публикация, расписание, внешние уведомления | будущая | ещё нет |

Количество клипов: N = min(10, max(5, ⌈длина в минутах / 6⌉)).

## Код (план)

```
src/reelsclipper/
  cli.py          команды Typer: run, pick, status, jobs, stage, doctor
  config.py       настройки REELSCLIPPER_* и .env
  models.py       модели данных (data-model.md)
  store.py        SQLite: задачи и статусы этапов
  pipeline.py     порядок этапов, возобновление, уведомления
  core/           чистая логика без I/O (формула N, окна, оценка, выбор,
                  траектория кропа, сверка метаданных), покрытие ≥ 80%
  adapters/       yt-dlp, ffmpeg, faster-whisper, Ollama, YuNet, exiftool
  stages/         по модулю на этап: download, analyze, select, render,
                  metadata, report
tests/            unit, contract, integration (без сети, с фейками)
```

`core/` не знает о внешних инструментах, `adapters/` прячут их за узкими интерфейсами,
`stages/` склеивают одно с другим. Так ядро тестируется быстро, а в интеграционных
тестах адаптеры подменяются фейками.

## Хранение

- SQLite `<data_dir>/reelsclipper.db`: таблицы `jobs` и `stages`. Повторная ссылка
  находится по ключу `extractor:video_id`.
- Папка задачи `<jobs_dir>/<job_id>/`: полная раскладка в
  [`contracts/job-folder.md`](../specs/001-link-to-clips/contracts/job-folder.md).

```
<job_id>/
  job.log          JSON Lines
  source/          video.mp4, info.json, source.json
  analysis/        audio.wav, transcript.json, signals.json
  candidates.json  кандидаты с оценками и выбором
  work/            промежуточный рендер, брак
  clips/           итоговые клипы clip_NN_<8hex>.mp4
  report.json, report.md
```

## Способы взаимодействия

Только командная строка (полный контракт:
[`contracts/cli.md`](../specs/001-link-to-clips/contracts/cli.md)):

| Команда | Что делает |
|---|---|
| `reelsclipper run <ссылка> [--pick] [--new]` | вся задача одной командой, или продолжение прерванной |
| `reelsclipper pick <задача> [--select 1,3,5-8 \| --from-file \| --default]` | выбор 5–10 кандидатов |
| `reelsclipper status [задача] [--json]` | этап, статус, причина ошибки |
| `reelsclipper jobs` | список задач |
| `reelsclipper stage <этап> <задача> [--force]` | один этап отдельно |
| `reelsclipper doctor` | проверка ffmpeg, Ollama, моделей, места |

Настройки через переменные `REELSCLIPPER_*` или `.env` (папка задач, модели Whisper и
Ollama, уведомления). Ollama принимается только по локальному адресу.

Локальный веб-интерфейс и публикация в Instagram: будущие фичи.

## CI/CD

Пока не настроен, появится вместе с первым кодом (`/speckit-implement` фичи 001, задача T005):
GitHub Actions на ubuntu-latest, ffmpeg из apt, `uv sync`, затем `ruff check`,
`ruff format --check`, `mypy src`, `pytest --cov=reelsclipper.core --cov-fail-under=80`.
Тесты не ходят в сеть и не скачивают модели. Зелёный CI обязателен перед merge
(конституция, принцип VI). Релизов и деплоя нет: приложение ставится на ПК из git.
