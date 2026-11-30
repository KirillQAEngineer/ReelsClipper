# Data Model: Публикация Reels в Instagram

Дополняет [data-model фичи 001](../001-link-to-clips/data-model.md). Модели pydantic в
`src/reelsclipper/models.py`, время в UTC (`UtcDatetime`), в выводе владельцу местное.

## Stage (изменение)

Новый этап `prepare` между `metadata` и `report`:

```
download → analyze → select → render → metadata → prepare → report
```

Задачи фичи 001 со статусом `done` получают `prepare = pending`; `reelsclipper run` или
`stage prepare` догоняет его, а `report` пересобирается. Прогресс печатается как `[k/7]`.

## PublishAsset (версия для публикации) — `publish/clip_NN.json`

| Поле | Тип | Правила |
|---|---|---|
| `clip_index` | int ≥ 1 | номер клипа задачи (как `clips[].index` в отчёте) |
| `clip_file` | str | исходный клип `clips/clip_NN_<hex>.mp4` |
| `file` | str | `publish/reel_NN_<hex>.mp4`, имя без данных исходника |
| `hook` | str | 1–6 слов, ≤ 40 символов |
| `caption` | str | итоговое описание с хэштегами, ≤ 2200 символов |
| `hashtags` | list[str] | без `#`, нижний регистр, ≤ 30 вместе с постоянными |
| `text_source` | `llm` \| `template` \| `owner` | откуда текст (FR-007, FR-026) |
| `has_subtitles` | bool | false, если в клипе нет слов |
| `thumb_offset_ms` | int | 1000 (кадр с хуком), 0 ≤ x < длина клипа |
| `cover_preview` | str | `publish/cover_NN.jpg` |
| `fingerprint` | str | sha256 входов видео (R6) |
| `duration_s` | float | 3–900 |
| `size_bytes` | int | ≤ 300 МБ |
| `metadata_check` | MetadataCheck | как в фиче 001, `passed` обязателен |

## Captions — `publish/captions.json` (редактируется владельцем)

```json
{"clips": [{"index": 1, "hook": "…", "text": "…", "hashtags": ["…"], "edited": false}]}
```

`edited: true` выставляет `reelsclipper caption` или владелец руками; такие записи
`prepare` не перезаписывает текстом LLM.

## IgAccount — таблица `ig_account` (одна строка)

| Поле | Тип | Правила |
|---|---|---|
| `ig_user_id` | str | из `GET /me` |
| `username` | str | |
| `account_type` | `BUSINESS` \| `MEDIA_CREATOR` | иначе подключение отклоняется |
| `token_issued_at` | datetime | время получения или продления |
| `token_expires_at` | datetime | `issued + expires_in` |
| `status` | `active` \| `expired` \| `revoked` | |
| `last_warned_at` | datetime? | предупреждение о сроке не чаще раза в сутки |

Сам токен не в базе: keyring `reelsclipper` / `instagram` (R11).

## Schedule — настройки

| Настройка | По умолчанию | Правила |
|---|---|---|
| `REELSCLIPPER_PUBLISH_TIMES` | `18:00` | 1–3 значения `ЧЧ:ММ` через запятую, разные |
| `REELSCLIPPER_TIMEZONE` | системный | имя IANA |
| `REELSCLIPPER_CATCHUP_GAP_MIN` | `60` | ≥ 15 |
| `REELSCLIPPER_AUTO_QUEUE` | `false` | ставить задачу в очередь сразу после `prepare` |
| `REELSCLIPPER_HASHTAGS` | пусто | постоянные хэштеги через запятую |
| `REELSCLIPPER_IG_API_VERSION` | `v23.0` | |

## Publication — таблица `publications`

| Поле | Тип | Правила |
|---|---|---|
| `id` | int | короткий номер для CLI |
| `job_id`, `clip_index` | str, int | уникальная пара (без дублей в очереди) |
| `slot_at` | datetime | назначенное время |
| `status` | см. ниже | |
| `attempts` | int | 0–3 |
| `next_attempt_at` | datetime? | для повторов |
| `container_id` | str? | пишется сразу после создания контейнера |
| `media_id`, `permalink` | str? | после публикации |
| `published_at` | datetime? | |
| `caught_up` | bool | опубликован догоном |
| `error` | str? | одна фраза |
| `queued_at`, `updated_at` | datetime | |

### Переходы статуса

```
queued ──(время пришло)──▶ uploading ──▶ processing ──▶ publishing ──▶ published
  ▲  │                        │              │              │
  │  └─(remove)─▶ removed     └──────────────┴──────┬───────┘
  │                 │                               ▼
  └──(restore)──────┘            временная ошибка: queued + next_attempt_at (≤ 3 раз)
                                 исчерпаны попытки / 4xx: failed
                                 токен недействителен: paused (все queued тоже)
failed ──(retry)──▶ queued        paused ──(ig login)──▶ queued
```

- `published` конечный, обратно не переходит (FR-019).
- `move` меняет `slot_at` только у `queued` и `paused`.
- `now` ставит `slot_at = now` и сразу запускает публикацию этого клипа.

## Clip в отчёте (дополнение `report.json.clips[]`)

Новые необязательные поля: `hook`, `caption`, `text_source`, `has_subtitles`,
`reel_file`, `cover_preview`, `publication: {status, slot_at, published_at, permalink,
error}`. Схема `report.schema.json` расширяется без поломки старых отчётов.

## Связи

```
Job 1 ─── N Clip 1 ─── 1 PublishAsset 1 ─── 0..1 Publication N ─── 1 IgAccount
```
