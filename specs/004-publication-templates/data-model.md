# Data Model: Шаблоны публикаций для аккаунтов

Новые сущности в `models.py`, хранение в `store.py` (схема v3) и в папке задачи.

## AccountKey

Строка, к которой привязаны шаблоны и задачи (research R2, R6).

| Значение | Когда |
|---|---|
| `default` | аккаунт Instagram не подключён |
| `ig:<ig_user_id>` | подключённый аккаунт (цифровой ID из `IgAccount.ig_user_id`) |

Текущий ключ: `ig:<id>` подключённого аккаунта, иначе `default`.

## CoverStyle

| Поле | Тип | По умолчанию (= фича 002) | Правила |
|---|---|---|---|
| `text_color` | `#RRGGBB` | `#FFFFFF` | |
| `size` | `S`/`M`/`L`/`XL` | `L` (96) | 72/84/96/112 px при 1080×1920 |
| `backdrop` | `none`/`box`/`outline` | `box` | |
| `backdrop_color` | `#RRGGBB` | `#000000` | |
| `backdrop_opacity` | 0–100 | 60 | для `box`; 60% = `&H66` в ASS |
| `position` | `top`/`center`/`above_subs` | `top` | MarginV 400 / центр / над субтитрами; всегда выше нижних 640 px |
| `uppercase` | bool | false | |
| `duration_s` | 1.0–5.0 | 2.0 | сколько держится заголовок |
| `cover_at` | 0.1–0.9 | 0.5 | момент кадра обложки в долях `duration_s` (0.5 × 2 с = 1000 мс как в 002) |

Производное: `thumb_offset_ms = round(duration_s * cover_at * 1000)`.
Предупреждение (не ошибка): контраст текста и подложки < 3:1.

## PublicationTemplate

| Поле | Тип | Правила |
|---|---|---|
| `id` | int | автоинкремент |
| `account_key` | AccountKey | |
| `name` | str 1–60 | уникально внутри `account_key` |
| `version` | int ≥ 1 | +1 при каждом сохранении тела |
| `is_default` | bool | ровно один `true` на `account_key` |
| `caption_formula` | str ≤ 2200 | только `{text}`, `{hook}`, `{hashtags}`, `{{`, `}}` |
| `hashtags` | list[str] ≤ 30 | нормализуются `normalize_hashtag` |
| `hook_formula` | str ≤ 40 | содержит `{hook}` ровно один раз или не содержит вовсе (постоянный заголовок) |
| `cover` | CoverStyle | |
| `created_at`, `updated_at` | UTC | |

Проверки при сохранении (FR-005): неизвестные места подстановки; пустое или
повторяющееся имя; постоянные части описания плюс постоянные хэштеги длиннее 2200
символов; больше 30 постоянных хэштегов; больше 20 упоминаний в постоянной части;
постоянная часть заголовка длиннее 40 символов или 6 слов.

Предупреждения (сохранить можно): нет `{text}`; есть хэштеги, но нет `{hashtags}`;
низкий контраст обложки.

Удаление: нельзя удалить основной. Удалённый шаблон пропадает из списка; задачи со
снимком собираются по снимку, при «применить» берут основной шаблон аккаунта.

## TemplateSnapshot (`<job>/publish/template.json`)

`{"template_id", "version", "account_key", "name", "caption_formula", "hashtags",
"hook_formula", "cover", "applied_at"}`. Пишется при первом `prepare` задачи и при
«применить». Нет файла: задача собирается по встроенному «Стандартному» с хэштегами из
настроек (FR-021).

## Изменения существующих сущностей

- **Job** (`jobs`): `account_key TEXT NOT NULL DEFAULT 'default'`, `template_id
  INTEGER NULL` (выбранный шаблон; `NULL` = основной аккаунта на момент подготовки).
- **CaptionEntry** (`captions.json`): `template_id: int | None`, `template_version:
  int | None` по какому снимку собрана запись. `hook`, `text`, `hashtags`, `edited`
  не меняются: `text` и `hook` это содержимое для `{text}` и `{hook}`, формулы
  применяются поверх (правки владельца сохраняются при любой смене шаблона, FR-017).
  Новые поля: `publish: bool = True` (отметка «Публиковать», FR-027) и `cover_at_s:
  float | None = None` (выбранный кадр обложки в секундах клипа, `None` = момент из
  шаблона, FR-031). `hook` может быть пустым (FR-004a).
- **PublishAsset** (`clip_NN.json`): `thumb_offset_ms` теперь из `CoverStyle`;
  добавляется `template_version`.
- **Hook** (тип): пустая строка допустима; лимиты 6 слов / 40 символов только для
  непустой.
- **CoverOption** (вычисляется, `publish/covers/index.json`): `{"clip": n, "options":
  [{"k", "at_s", "source": "template|auto|manual", "preview": "publish/covers/clip_NN_k.jpg",
  "score"}]}`; пересчитывается при пересборке клипа и смене стиля обложки.
- **ContentType** (задача): `other` (по умолчанию) или `film`; колонка
  `jobs.content_type TEXT NOT NULL DEFAULT 'other'`.
- **FilmInfo** (`<job>/publish/film.json`): `{"source": "tmdb|manual", "tmdb_id": int?,
  "title": str 1–120, "original_title": str?, "year": int 1888–2100?, "genres":
  list[str] ≤ 3}`. Нет файла у задачи `film`: фильм ещё не подтверждён, обложка как для
  `other`.
- **PosterOption** (`<job>/publish/posters/index.json`): `[{"k", "file", "source":
  "tmdb|own", "width", "height", "vote"}]`; выбор в `CaptionEntry.poster: int | None`
  (один постер на все клипы задачи по умолчанию, переопределяется у клипа). Для `film`
  с выбранным постером обложка = постер со стоп-кадром, `cover_at_s` игнорируется.
- **JobView** (окно): `content_type`, `film: FilmInfo | null`, `template: {"id", "name", "version", "current_version",
  "outdated": bool, "deleted": bool}`.

## Схема SQLite v3

```sql
CREATE TABLE IF NOT EXISTS templates (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_key     TEXT NOT NULL,
    name            TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    is_default      INTEGER NOT NULL DEFAULT 0,
    body            TEXT NOT NULL,          -- JSON: формулы, хэштеги, cover
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (account_key, name)
);
CREATE UNIQUE INDEX IF NOT EXISTS templates_one_default
    ON templates(account_key) WHERE is_default = 1;
```

Миграция v2 → v3 (одна транзакция): `ALTER TABLE jobs ADD COLUMN account_key ...`,
`ADD COLUMN template_id`; всем задачам `account_key` = текущий ключ; создать
«Стандартный» (основной) для текущего ключа с хэштегами из настроек. Повреждённый
JSON в `body` при чтении: шаблон помечается `broken`, в списке виден с ошибкой,
подготовка падает на него с понятной причиной; файл базы не перезаписывается.

## Переходы

```text
шаблон: создан → (сохранён: version+1)* → удалён
задача: template_id=NULL|id → prepare: снимок v → [шаблон изменён: outdated] → применить: снимок v' → prepare
```

Публикации в статусах `uploading/processing/publishing/published` при `prepare`
не пересобираются (FR-019).
