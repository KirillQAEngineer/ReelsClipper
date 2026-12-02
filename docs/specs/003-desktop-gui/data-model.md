# Data Model: фича 003

Окно не вводит новых таблиц. Задачи, этапы, публикации и аккаунт берутся из SQLite фич
001 и 002 ([001 data-model](../001-link-to-clips/data-model.md),
[002 data-model](../002-instagram-publishing/data-model.md)). Новое: записи воркеров,
сводка состояния для окна и правка настроек.

## WorkerRun (`data_dir/workers/<id>.json`)

Одна тяжёлая или быстрая операция, запущенная из окна.

| Поле | Тип | Правила |
|---|---|---|
| `id` | str | `YYYYMMDD-HHMMSS-<6 hex>` |
| `op` | enum | `run`, `resume`, `stage`, `pick`, `prepare`, `caption`, `publish_now` |
| `job_id` | str \| null | null только у `run` до создания задачи; воркер дописывает id |
| `args` | dict | параметры операции без секретов (ссылка, этап, номера, номер публикации) |
| `heavy` | bool | `publish_now` false, остальные true |
| `status` | enum | `waiting` → `running` → `done` \| `failed`; `interrupted` выставляет окно |
| `pid` | int | процесс воркера |
| `created_at`, `started_at`, `finished_at` | ISO 8601 UTC | |
| `message` | str \| null | итог одной фразой (ошибка ядра, `PipelineError`, `ServiceError`) |
| `log` | str | путь к `workers/<id>.log` (вывод маскируется `secrets.mask`) |

Переходы:
- `waiting`: воркер стартовал и ждёт `heavy.lock`;
- `running`: замок взят (у `heavy=false` сразу);
- `done` / `failed`: воркер сам пишет при выходе (в `finally`);
- `interrupted`: окно видит `running`/`waiting` с мёртвым `pid`; задача тогда помечается
  прерванной через `Store.fail_stale_running`.

Запись пишется атомарно (временный файл + `os.replace`). Записи старше 7 дней со статусом
`done` удаляются при старте окна.

## AppState (ответ `/api/state`)

Компактная сводка, которую окно опрашивает (R5).

| Поле | Содержимое |
|---|---|
| `busy` | есть ли `waiting`/`running` воркеры или задачи в статусе `running` |
| `workers` | активные и последние 10 завершённых WorkerRun (без `args.url`-логов) |
| `jobs` | последние 50 задач: id, название, дата, статус, текущий этап, клипов, опубликовано, ошибка |
| `running` | для каждой идущей задачи: этап, `done/total` этапа, `eta_s` (может быть null) |
| `account` | `username`, тип, статус, срок доступа, или null; токен никогда |
| `scheduler` | установлен ли, время последнего прохода, следующая публикация |
| `warnings` | короткие плашки: LLM недоступна, аккаунт истёк, очередь на паузе |

## JobView (ответ `/api/jobs/<id>`)

Задача 001 плюс: этапы (статус, время, ошибка), клипы (номер, файл, длительность,
оценка, причина, превью), для подготовленных Reel-версии (файл, обложка, хук, описание,
хэштеги, источник текста), публикации задачи, кандидаты (если ждёт выбора). Пути
отдаются как ссылки `/media/<job_id>/<relpath>`, а не абсолютные пути.

## SettingsPatch (тело `PUT /api/settings`)

Только поля, которые окно может менять:

| Поле | env-переменная | Проверка |
|---|---|---|
| `publish_times` | `REELSCLIPPER_PUBLISH_TIMES` | 1–3 времени `ЧЧ:ММ` (модель `Settings`) |
| `timezone` | `REELSCLIPPER_TIMEZONE` | IANA-зона |
| `hashtags` | `REELSCLIPPER_HASHTAGS` | нормализация как в 002 |
| `auto_queue` | `REELSCLIPPER_AUTO_QUEUE` | bool |
| `jobs_dir` | `REELSCLIPPER_JOBS_DIR` | существующая или создаваемая папка |
| `whisper_model` | `REELSCLIPPER_WHISPER_MODEL` | `tiny`, `base`, `small`, `medium` |
| `notify` | `REELSCLIPPER_NOTIFY` | bool |

Запись: сначала `Settings(**текущие, **patch)`; при ошибке 422 с полем и фразой, файл не
трогается. Иначе строки обновляются на месте или добавляются в конец `.env`, остальные
строки и комментарии сохраняются. `REELSCLIPPER_IG_ACCESS_TOKEN` этим путём не пишется и
не читается.

## Правка текста Reel (тело `PUT /api/jobs/<id>/clips/<n>/caption`)

`hook` (≤ 6 слов), `text`, `tags` (список). Проверки те же, что у команды `caption`
фичи 002; при ошибке 422 с фразой. Сохранение пишет текст и запускает воркер `caption`,
который пересобирает только этот клип (этап `prepare` сам решает, нужно ли перекодировать).
