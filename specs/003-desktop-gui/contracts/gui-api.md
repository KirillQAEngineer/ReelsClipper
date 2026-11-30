# Контракт: HTTP API окна

Сервер: bottle внутри процесса окна, `127.0.0.1:<случайный порт>`, только пока окно
запущено. Формат JSON, UTF-8. Источник логики: `services.py` (одинаково с CLI).

## Защита

- Секрет сессии генерируется при старте (`secrets.token_urlsafe(32)`) и вставляется в
  `index.html` при отдаче.
- `/api/*`: заголовок `X-RC-Token: <секрет>`, иначе `403`. Методы, меняющие состояние,
  дополнительно требуют `Content-Type: application/json` (простая защита от CSRF-форм).
- `/media/*`: параметр `?t=<секрет>`, иначе `403`. Отдаются только файлы внутри папки
  задачи (`job_dir`), путь нормализуется, выход за папку (`..`, симлинки) даёт `404`.
  Поддерживается `Range` (перемотка видео).
- Сервер слушает только `127.0.0.1`. Токен Instagram не возвращается ни одной ручкой.

## Ошибки

`{"error": "<фраза для человека>", "field": "<поле или null>", "code": <код выхода CLI>}`
со статусом 400 (неверный ввод), 404 (нет задачи/клипа/публикации), 409 (конфликт:
задача уже идёт, клип уже опубликован), 422 (не прошла проверка), 502 (Instagram или
сеть не ответили).

## Состояние

| Метод и путь | Ответ |
|---|---|
| `GET /api/state` | `AppState` ([data-model](../data-model.md)) |
| `GET /api/doctor` | `[{"name", "ok": bool, "text", "hint"}]`: ffmpeg/libass, Ollama и модель, кэш моделей, exiftool, место на диске, Instagram, планировщик |

## Задачи (US1, US3)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/jobs` | | список задач (как в `AppState.jobs`, до 200) |
| `POST /api/jobs` | `{"url", "pick": bool, "new": bool}` | `202 {"worker": WorkerRun}`; ссылка проверяется на вид URL сразу, остальное (длина, доступность) воркером |
| `GET /api/jobs/<id>` | | `JobView` |
| `POST /api/jobs/<id>/resume` | | `202 {"worker"}`; `409`, если задача идёт |
| `POST /api/jobs/<id>/stages/<stage>` | `{"force": bool}` | `202 {"worker"}` |
| `GET /api/jobs/<id>/candidates` | | кандидаты: номер, начало, конец, оценка, причина, текст |
| `POST /api/jobs/<id>/pick` | `{"select": [int]}` или `{"default": true}` | `202 {"worker"}`; `422`, если выбрано не 5–10 |
| `POST /api/jobs/<id>/reveal` | | открывает папку задачи в Finder (`open`), `204` |
| `GET /api/workers/<id>/log` | | последние 200 строк лога воркера (маскированные) |

## Публикации (US2)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `POST /api/jobs/<id>/prepare` | | `202 {"worker"}` |
| `PUT /api/jobs/<id>/clips/<n>/caption` | `{"hook", "text", "tags": [str]}` | `202 {"worker"}`; `422` с полем; `409`, если клип опубликован |
| `POST /api/jobs/<id>/queue` | | `200 {"added": [Publication]}`; `409`, если уже в очереди или не подготовлена |
| `GET /api/queue?all=0` | | план: `[{"id", "job_id", "clip", "slot_at", "slot_local", "status", "status_label", "hook", "caption_start", "permalink", "error", "attempts"}]` |
| `POST /api/queue/<pub>/move` | `{"when": "01.12 18:00"}` | обновлённая публикация; `422` при неверной дате |
| `POST /api/queue/<pub>/remove` | | обновлённая публикация |
| `POST /api/queue/<pub>/restore` | | обновлённая публикация (новый свободный слот) |
| `POST /api/queue/<pub>/retry` | | обновлённая публикация |
| `POST /api/queue/<pub>/now` | | `202 {"worker"}` (воркер `publish_now`, `publish_lock` 002); повторное нажатие, пока воркер жив, даёт тот же воркер |

## Instagram (US2)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/ig` | | `{"account": {...} \| null, "can_store_secret": bool, "quota": {"used", "total"} \| null}`; квота запрашивается только этой ручкой, не `state` |
| `POST /api/ig/login` | `{"token"}` | `200 {"account", "resumed": int}`; `422` личный аккаунт/пустой токен; `401` токен не подошёл; `502` Instagram не ответил. Токен не логируется |
| `POST /api/ig/logout` | | `200 {"paused": int}` |
| `GET /api/scheduler` | | `{"installed": bool, "last_pass": str \| null, "next_publication": str \| null, "kind": "launchd"\|"systemd"\|"schtasks"}` |
| `POST /api/scheduler` | `{"enabled": bool}` | то же, что `GET` после установки или удаления |

## Настройки (US4)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/settings` | | текущие значения полей `SettingsPatch` + путь к `.env` |
| `PUT /api/settings` | `SettingsPatch` (частично) | новые значения; `422 {"field", "error"}` |

## Медиа

`GET /media/<job_id>/<relpath>?t=<секрет>`: клипы, Reel-версии, превью обложек, кадры
кандидатов. Превью клипа фичи 001: если файла нет, сервер один раз делает кадр
ffmpeg-ом в `work/thumbs/clip_NN.jpg` (низкий приоритет) и отдаёт его.
