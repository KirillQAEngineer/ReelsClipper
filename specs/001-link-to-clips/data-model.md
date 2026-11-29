# Data Model: От ссылки до готовых клипов

Phase 1 для [plan.md](plan.md). Сущности из раздела Key Entities спеки. В коде это
pydantic-модели (`src/reelsclipper/models.py`); `Job` и `StageRun` хранятся в SQLite,
остальное в JSON-файлах папки задачи ([contracts/job-folder.md](contracts/job-folder.md)).
Время везде UTC ISO 8601, длительности и таймкоды в секундах (float, 3 знака).

## Job (задача)

| Поле | Тип | Правила |
|---|---|---|
| `id` | str | `YYYYMMDD-HHMMSS-<6 hex>`, не содержит название или ID ролика (FR-018) |
| `url` | str | ссылка как ввёл владелец |
| `source_key` | str | `extractor:video_id` из yt-dlp, индекс для поиска повторной ссылки |
| `job_dir` | path | папка задачи (FR-004) |
| `mode` | enum | `auto` \| `pick` (FR-012) |
| `status` | enum | см. переходы ниже |
| `current_stage` | Stage \| null | этап, который выполняется или упал |
| `error` | str \| null | одна понятная фраза (SC-007), детали в `job.log` |
| `created_at`, `started_at`, `finished_at` | datetime | |

`Stage` = `download` → `analyze` → `select` → `render` → `metadata` → `report` (FR-021).

### Переходы статуса

```
created ──run──▶ running ──(все этапы done)──▶ done
                   │  ▲
                   │  └──pick (выбор принят)──┐
                   ├──(select в режиме pick)──▶ waiting_selection
                   └──(исключение этапа)──▶ failed ──run (перезапуск)──▶ running
```

- `done` + повторный `run` той же ссылки: ничего не делается, печатается путь (US3-2).
- `failed` + `run`: продолжение с `current_stage` (FR-022).
- `waiting_selection` + `run`: снова показывает кандидатов и ждёт выбора.
- Ctrl+C или падение процесса: этап остаётся не `done`, задача `failed` с причиной
  «Прервано» (если процесс убит без обработчика, `running` без живого процесса при
  следующем `run` считается `failed`).

## StageRun (статус этапа)

| Поле | Тип | Правила |
|---|---|---|
| `job_id` | str | FK → Job |
| `stage` | Stage | PK вместе с `job_id` |
| `status` | enum | `pending` \| `running` \| `done` \| `failed` |
| `started_at`, `finished_at` | datetime \| null | |
| `outputs` | list[path] | файлы этапа относительно `job_dir`; `done` засчитывается, только если все существуют |
| `error` | str \| null | |

## SourceVideo (исходник) — `source/source.json`

| Поле | Тип | Правила |
|---|---|---|
| `url`, `source_key` | str | |
| `path` | path | `source/video.mp4` |
| `duration_s` | float | 300 ≤ x ≤ 10 800 (FR-003), иначе задача отклоняется до загрузки |
| `width`, `height`, `fps` | int, int, float | высота ≥ 720, если такой формат есть (FR-002) |
| `orientation` | enum | `landscape` \| `square` \| `portrait` |
| `language` | enum \| null | `ru` \| `en`, заполняет `analyze` |
| `original_metadata` | object | теги ffprobe + поля yt-dlp (`title`, `id`, `uploader`, `channel`, `webpage_url`); только для проверки FR-019, в клипы и отчёт не идёт |

## Transcript — `analysis/transcript.json`

`language`, `segments[]`: `{start, end, text, words[]: {start, end, word, prob}}`.

## Signals — `analysis/signals.json`

`loudness[]` (z-оценка RMS на окно 0,5 с), `scene_cuts[]` (таймкоды), `motion[]` (на окно
0,5 с), `speech_ratio` (доля времени с речью во всём ролике).

## MomentCandidate (кандидат) — `candidates.json`

| Поле | Тип | Правила |
|---|---|---|
| `rank` | int | 1..K по убыванию `score` |
| `id` | str | `c<rank>` стабильный в рамках задачи |
| `start_s`, `end_s` | float | `30 ≤ end-start ≤ 60` (FR-008), на границах слов/пауз (FR-010) |
| `score` | int | 0–100 (FR-007) |
| `heuristic_score`, `llm_score` | int, int \| null | `llm_score = null`, если LLM недоступна |
| `reason` | str | простая русская фраза (FR-007) |
| `text` | str | текст фрагмента, пустой при отсутствии речи |
| `confidence` | enum | `high` \| `medium` \| `low` (мало речи, нет LLM, score < 40) |
| `selected` | bool | отмечен для нарезки (авто: лучшие N; pick: выбор владельца) |

Инварианты списка: кандидаты попарно не пересекаются (FR-009); в обоих режимах
K = ⌈1,5·N⌉ (FR-012), так что список одинаковый и в `auto` виден для проверки выбора;
в `auto` `selected` = лучшие N (FR-006), в `pick` 5 ≤ `count(selected)` ≤ 10. Правило N: `N = min(10, max(5, ceil(duration_s / 360)))`.

## Clip (клип) — элемент `report.json.clips[]`

| Поле | Тип | Правила |
|---|---|---|
| `index` | int | 1..N в порядке времени в исходнике |
| `candidate_id` | str | FK → MomentCandidate |
| `file` | path | `clips/clip_<NN>_<8 hex>.mp4` (FR-018) |
| `start_s`, `end_s`, `duration_s` | float | из кандидата; `duration_s` фактическая по ffprobe |
| `width`, `height` | int | 1080, 1920 (FR-013) |
| `reframe` | enum | `speaker` \| `motion` \| `center` \| `letterbox` (портретный исходник) |
| `new_metadata` | object | `creation_time`, `uid` (uuid4), уникальны среди клипов (FR-017) |
| `metadata_check` | MetadataCheck | |

### MetadataCheck

| Поле | Тип | Правила |
|---|---|---|
| `passed` | bool | `false` ⇒ клип в `work/rejected/`, задача `failed` (FR-019) |
| `leaked_fields` | list[str] | исходные поля, найденные в клипе (имя тега или «байты: title») |
| `tools` | list[str] | `ffprobe`, `bytes`, при наличии `exiftool` |

## JobReport (отчёт) — `report.json` + `report.md`

`source` (url, duration_s, language), `n_clips`, `mode`, `llm` (модель или `null` +
предупреждение), `clips[]` (Clip + `score`, `reason`, `text`, `confidence`),
`warnings[]`, `started_at`, `finished_at`, `elapsed_s`. Схема:
[contracts/report.schema.json](contracts/report.schema.json).

## Связи

```
Job 1 ─── 6 StageRun
Job 1 ─── 1 SourceVideo ─── 1 Transcript, 1 Signals
Job 1 ─── K MomentCandidate ─── 0..1 Clip
Job 1 ─── 1 JobReport (агрегирует SourceVideo, Clip[], MomentCandidate[])
```
