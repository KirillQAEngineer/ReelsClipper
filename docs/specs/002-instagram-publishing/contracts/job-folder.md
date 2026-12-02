# Contract: папка задачи, дополнения фичи 002

Дополняет [job-folder.md фичи 001](../../001-link-to-clips/contracts/job-folder.md).
Запись атомарная (`*.tmp` → rename), как в фиче 001.

```
<job_id>/
  ...                    всё из фичи 001 без изменений
  publish/               выход этапа prepare
    captions.json        хуки, описания, хэштеги; редактирует владелец
    clip_NN.json         PublishAsset (data-model.md)
    clip_NN.ass          субтитры + хук, из которых собран Reel
    reel_NN_<8hex>.mp4   Reel для публикации (вшитые субтитры и хук, новые метаданные)
    cover_NN.jpg         превью обложки (кадр thumb_offset_ms)
  report.json, report.md дополняются хуком, описанием и статусом публикации
```

Вне папки задачи:

```
<data_dir>/
  reelsclipper.db        + таблицы ig_account, publications
  publish.lock           блокировка прохода publish --due
  publish.log            JSON Lines: проходы планировщика, вызовы API без токена
```

Выходы этапа `prepare` для проверки готовности: `publish/captions.json` и папка
`publish/` с `clip_NN.json` на каждый клип из `clips/`.
