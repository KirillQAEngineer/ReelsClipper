# Data Model: фича 005

Модели pydantic в `src/reelsclipper/models.py`, таблицы SQLite в `store.py`. Схема базы
версии 4 (`PRAGMA user_version`); миграция с версии 3 идёт сама при открытии базы.

## IgAccount (таблица `ig_accounts`, было `ig_account`)

| Поле | Тип | Правила |
|------|-----|---------|
| id | int | PK |
| ig_user_id | str | UNIQUE, из `/me` |
| username | str | |
| account_type | BUSINESS / MEDIA_CREATOR | |
| token_issued_at, token_expires_at | UTC | expires > issued |
| status | active / expired / revoked | |
| is_default | bool | ровно один основной, если аккаунты есть |
| last_warned_at | UTC? | |

Хост API (Instagram Login или Facebook Login) определяется по самому токену, как в 002,
и в базе не хранится. Токен: keyring `reelsclipper` / `instagram:<ig_user_id>`. В базе, логах, окне его нет.
`account_key` шаблонов и задач = `ig:<ig_user_id>` (как в 004); шаблоны под `default`
переходят к основному аккаунту, как при первом входе в 004.

Миграция 3 → 4: строка `ig_account` (id=1) копируется в `ig_accounts` с `is_default=1`;
токен из ключа `instagram` копируется в `instagram:<ig_user_id>`, старый ключ удаляется
после проверки чтения. Таблица `ig_account` удаляется.

Удаление: если есть строки плана в статусах до публикации, нужен параметр
`move_to=<id>` или `unqueue=true` (FR-024), иначе `AccountInUse`. Последний аккаунт
удалить можно: план встаёт на паузу.

## Publication (таблица `publications`)

Новые колонки:

| Поле | Тип | Правила |
|------|-----|---------|
| account_id | int? | FK `ig_accounts.id` ON DELETE SET NULL; NULL = основной на момент публикации |
| fixed | bool | точное время владельца: строка не двигается при перестройке плана |

Ограничение ёмкости: на один `slot_at` не больше одной строки на аккаунт (проверка в
`publisher`, не в схеме: у фиксированных строк время любое). Точное время в прошлом или
занятое строкой того же аккаунта даёт `QueueError`.

## ClipEdit (`<job>/publish/edits/clip_NN.json`)

| Поле | Тип | Правила |
|------|-----|---------|
| index | int | 1..10 |
| start_s, end_s | float | 0 ≤ start < end ≤ длина исходника; длина в 3 с – 15 мин |
| snap | bool | по умолчанию true; false только явным выбором владельца |
| banners | list[BannerPlacement] | ≤ 5 |
| updated_at | UTC | |

Нет файла = клип как выбрала система. Обрезка и баннеры опубликованного или
публикуемого Reel отклоняются (`EditLocked`).

## Banner (таблица `banners`)

| Поле | Тип | Правила |
|------|-----|---------|
| id | int | PK |
| name | str | 1–60 символов, UNIQUE |
| kind | image / text | |
| image | str? | `banners/<sha256>.png` в `data_dir`, только для image; PNG ≤ 5 МБ, сторона ≤ 4096 |
| text | str? | 1–80 символов, только для text |
| style | BannerStyle | цвет текста, цвет фона, прозрачность фона 0–100, размер шрифта |
| created_at | UTC | |

## BannerPlacement (внутри ClipEdit)

| Поле | Тип | Правила |
|------|-----|---------|
| banner_id | int? | откуда взят; NULL, если удалён из библиотеки |
| kind, image, text, style | копия из Banner | собранный Reel не зависит от библиотеки |
| x, y | float | центр, доли кадра 0–1 |
| width | float | доля ширины кадра 0.05–1 |
| start_s, end_s | float? | отрезок в Reel; пусто = весь Reel |

Проверки: отрезок внутри длины Reel; предупреждение, если прямоугольник баннера
пересекает зону заголовка или субтитров (`core/banners.py`).

## ScheduleSlot (`.env`: `REELSCLIPPER_SCHEDULE`, JSON)

| Поле | Тип | Правила |
|------|-----|---------|
| time | ЧЧ:ММ | |
| kind | daily / weekdays / monthdays | |
| days | list[int] | пусто для daily; 1–7 (пн=1) для weekdays; 1–31 для monthdays |

1–20 слотов. Совпадающие времена в один день считаются одним слотом. Предупреждение,
если в `days` есть 29–31. Без `SCHEDULE` слоты строятся из `REELSCLIPPER_PUBLISH_TIMES`
как `daily`.

## Job (таблица `jobs`)

Новая колонка `kind`: `link` (по умолчанию) или `upload`. Для `upload`: `url` =
`file://<имя файла>`, в задаче один Reel, лимиты числа и длины клипов фичи 001 не
применяются; опции загрузки в `<job>/source/upload.json`: `subtitles: bool`,
`hook: bool`, исходное имя файла.

## CaptionEntry (`publish/captions.json`)

Новое поле `account_id: int | None`: целевой аккаунт Reel до постановки в очередь
(None = основной). При постановке в очередь переходит в `Publication.account_id`.

## Clip / PublishAsset

`Clip.edited: bool` (длина проверяется по лимитам Reels, а не 30–60 с).
`PublishAsset.banners: int` (сколько баннеров прожжено) и отпечаток с учётом баннеров.

## Export (не хранится)

Ответ `services.export`: `path`, `variant` (`reel` | `raw`), `size_bytes`. Пишется событие
`export.done` в журнал задачи.
