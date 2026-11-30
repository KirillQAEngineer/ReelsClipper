# Quickstart: проверка фичи 004

## В облаке и в CI

```bash
uv sync
uv run pytest                    # шаблоны, миграция v3, prepare по снимку, очередь по отметкам,
                                 # варианты обложки, API и CLI
uv run reelsclipper gui --browser --demo --no-open --port 8765
uv run pytest -m gui             # smoke: раздел «Шаблоны», выбор Reels, диалог обложки
```

Ожидаемо: всё зелёное; тест равенства «Стандартного» со 002 проходит (SC-005).

## CLI на демо или своей задаче

```bash
uv run reelsclipper templates list
uv run reelsclipper templates new "Подкаст" --from Стандартный \
  --caption $'{text}\n\nПодпишись, чтобы не пропустить\n\n{hashtags}' --hashtags "#подкаст #бизнес" \
  --color '#FFE600' --position above_subs
uv run reelsclipper templates preview "Подкаст" --sample --out /tmp/cover.jpg
uv run reelsclipper templates default "Подкаст"
uv run reelsclipper templates apply <job_id>
uv run reelsclipper queue add <job_id> --clips 1,3
```

Ожидаемо: описание с призывом и хэштегами, обложка с жёлтым заголовком над
субтитрами; в очереди ровно клипы 1 и 3.

## На Mac владельца (вместе с приёмкой 003)

1. `git pull && uv sync`, открыть ReelsClipper.
2. «Шаблоны»: есть «Стандартный» (основной). Создать свой, поменять стиль, увидеть
   предпросмотр ≤ 2 с (SC-001, SC-002).
3. Сделать его основным, нарезать ролик: все Reels по шаблону (SC-003).
4. Поправить одно описание руками, сменить шаблон задачи → «Применить»: правка на
   месте (SC-004).
5. Стереть заголовок у одного Reel: сохраняется, Reel без текста.
6. Выбрать другую обложку у Reel, снять отметку с двух, «В очередь: N»: в плане только
   отмеченные (SC-008), после публикации обложка та, что выбрана (SC-009).
