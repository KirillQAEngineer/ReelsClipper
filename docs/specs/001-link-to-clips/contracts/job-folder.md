# Contract: папка задачи

Одна задача = одна папка `<REELSCLIPPER_JOBS_DIR>/<job_id>/` (FR-004). Имена файлов не
содержат название или ID ролика (FR-018). Все файлы пишутся во временное имя
`*.tmp` и атомарно переименовываются, поэтому наличие файла = файл записан полностью.

```
<job_id>/
├── job.log                    # JSON Lines, все этапы (FR-023)
├── source/
│   ├── video.mp4              # download: исходник
│   ├── info.json              # download: ответ yt-dlp, только для проверки FR-019
│   └── source.json            # download: SourceVideo (data-model.md)
├── analysis/
│   ├── audio.wav              # analyze: 16 кГц моно
│   ├── transcript.json        # analyze: Transcript
│   └── signals.json           # analyze: Signals
├── candidates.json            # select: MomentCandidate[] (schema: candidates.schema.json)
├── work/
│   ├── render/clip_NN.mp4     # render: клипы 9:16 до замены метаданных
│   ├── render/clip_NN.json    # render: траектория кропа и тип рефрейма
│   └── rejected/              # metadata: брак с утечкой метаданных (FR-019)
├── clips/
│   └── clip_NN_<8hex>.mp4     # metadata: итоговые клипы, только прошедшие проверку
├── report.json                # report: JobReport (schema: report.schema.json)
└── report.md                  # report: то же для человека
```

## Выходы этапов (по ним проверяется `done`)

| Этап | Обязательные выходы |
|---|---|
| `download` | `source/video.mp4`, `source/info.json`, `source/source.json` |
| `analyze` | `analysis/transcript.json`, `analysis/signals.json` |
| `select` | `candidates.json` с выбором 5–10 (в `pick` после подтверждения) |
| `render` | `work/render/clip_NN.mp4` для каждого `selected` |
| `metadata` | `clips/clip_NN_*.mp4` для каждого `selected`, все `metadata_check.passed` |
| `report` | `report.json`, `report.md` |

`analysis/audio.wav` и `work/render/` можно удалить после `done` задачи; повторный
`run` их не требует.

## Пример `report.md`

```markdown
# Отчёт ReelsClipper

Исходник: https://youtu.be/... · 40:12 · язык ru · клипов 7 · LLM qwen2.5:3b

| № | Файл | В исходнике | Длина | Оценка | Уверенность | Причина |
|---|---|---|---|---|---|---|
| 1 | clips/clip_01_3f9a1c2e.mp4 | 02:14–02:58 | 44 с | 87 | high | Законченная история с неожиданной концовкой |

### Клип 1
> Текст фрагмента ...
```
