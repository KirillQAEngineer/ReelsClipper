# Контракт: HTTP API окна, фича 005

Защита, формат ошибок и коды как в [контракте 003](../../003-desktop-gui/contracts/gui-api.md):
`400` неверное тело, `404` нет объекта, `409` занято (задача идёт, Reel публикуется,
аккаунт в плане), `422` проверка с `field`. Долгие действия (пересборка, загрузка)
отвечают `202 {"worker": WorkerView}` и идут в воркере. Токены в ответах не бывают.

## Скачивание (US1)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `POST /api/jobs/<id>/clips/<n>/export` | `{"variant": "reel" \| "raw"}` | `{"path", "name", "size_bytes"}`; `409`, если файла Reel ещё нет |
| `POST /api/reveal` | `{"path"}` | `204`; путь только внутри «Загрузок» или папки задач |

## Обрезка и баннеры (US2, US6)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/jobs/<id>/clips/<n>/edit` | | `{"start_s", "end_s", "auto": {"start_s", "end_s"}, "source_s", "snap", "words": [{"s","e"}], "banners": [Placement], "banner_warnings": [..], "locked": bool, "warnings": [..]}` |
| `POST /api/jobs/<id>/clips/<n>/trim/preview` | `{"start_s", "end_s", "snap"}` | `{"start_s", "end_s", "duration_s", "warnings", "frames": {"start": url, "end": url}}`: границы после прилипания, без сохранения |
| `PUT /api/jobs/<id>/clips/<n>/edit` | `{"start_s"?, "end_s"?, "snap"?, "banners"?: [Placement]}` | `202 {"worker", "warnings"}`; длина и баннеры сохраняются по отдельности (вместе `422`); `422` (длина, отрезок баннера, больше 5); `409` (опубликован, публикуется, задача идёт) |
| `DELETE /api/jobs/<id>/clips/<n>/edit` | | `202 {"worker"}`: вернуть отрезок системы; баннеры остаются (убираются через `PUT` с `"banners": []`) |
| `POST /api/jobs/<id>/clips/<n>/banners/preview` | `{"at_s", "banners": [Placement]}` | `{"frame": url, "warnings"}`: кадр клипа в момент `at_s` с баннерами, субтитрами и заголовком (время баннера от начала клипа) |

`Placement`: `{"banner_id"?, "kind", "image"?, "text"?, "style", "x", "y", "width", "start_s"?, "end_s"?}`.

## Библиотека баннеров (US6)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/banners` | | `[BannerView]` (`id, name, kind, text, style, image_url`) |
| `POST /api/banners` | `{"name", "kind": "text", "text", "style"}` или `{"name", "kind": "image", "file": {"name", "data": base64}}` | `201 BannerView`; `422` (не PNG, > 5 МБ, имя занято) |
| `DELETE /api/banners/<id>` | | `204`; собранные Reels не меняются |
| `GET /banner-image/<id>?t=` | | PNG из библиотеки (токен сессии в запросе) |
| `GET /banner-placed/<job>/<n>/<k>?t=` | | PNG баннера `k`, уже стоящего на Reel (даже удалённого из библиотеки) |

## Аккаунты (US3)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `GET /api/ig` | | `{"accounts": [AccountView], "default_id"}`; `AccountView` = `id, username, type, status, access_until, is_default, queued` |
| `POST /api/ig/login` | `{"token", "ig_user_id"?}` | `AccountView` (новый или обновлённый вход) |
| `POST /api/ig/<aid>/default` | | `AccountView` |
| `DELETE /api/ig/<aid>` | `{"move_to"?: aid, "unqueue"?: bool}` | `204`; `409 {"queued": N}` без решения |
| `PUT /api/jobs/<id>/clips/<n>/account` | `{"account_id"}` | `{"account_id", "template_hint"?}`: подсказка, если шаблон задачи от другого аккаунта |

`POST /api/ig/logout` фичи 002 остаётся и выходит из основного аккаунта.

## План и расписание (US3, US4)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `POST /api/jobs/<id>/queue` | `{"clips"?, "account_id"?}` | как в 004, строки с `account` |
| `GET /api/queue` | | строки плана + `account: {"id","username"}`, `fixed: bool`; пояс ПК `tz: {"name", "offset"}` отдаёт `GET /api/state` (список плана остаётся списком) |
| `POST /api/queue/<pub>/account` | `{"account_id"}` | строка; `409` после начала публикации |
| `POST /api/queue/<pub>/at` | `{"at": "ГГГГ-ММ-ДДTЧЧ:ММ"}` (местное время ПК) или `{"slot": true}` | строка; `422` (прошлое, занято тем же аккаунтом) |
| `GET /api/schedule` | | `{"slots": [ScheduleSlot], "tz": {"name", "offset"}, "upcoming": ["ДД.ММ ЧЧ:ММ", …14], "warnings"}` |
| `PUT /api/schedule` | `{"slots": [ScheduleSlot]}` | как `GET`; `422` с номером слота |

`GET /api/settings` и `PUT /api/settings` больше не отдают и не принимают `timezone` и
`publish_times`: их заменяет `/api/schedule`; `tz` только для показа.

## Свой ролик (US5)

| Метод и путь | Тело | Ответ |
|---|---|---|
| `POST /api/uploads` | сырое тело файла (`application/octet-stream`), заголовок `X-Filename` (имя файла через `encodeURIComponent`) | `201 {"upload_id", "name", "duration_s", "width", "height", "has_audio", "reframe", "warnings"}`; `422` (не видео, длина вне 3 с – 15 мин, > 4 ГБ). Тело читается потоком в `data_dir/uploads/` |
| `POST /api/jobs/upload` | `{"upload_id", "subtitles", "hook", "content_type", "account_id"?, "template_id"?, "publish": "none" \| "now" \| "queue" \| {"at"}}` | `202 {"job_id", "worker"}`; `404` загрузка не найдена или уже использована, `422` с `field: "at"` время не разобрано или в прошлом. Воркер `upload --job <id>` обрабатывает и публикует по выбору |
| `DELETE /api/uploads/<upload_id>` | | `204` |

Загрузки старше суток без задачи удаляются при старте окна.
