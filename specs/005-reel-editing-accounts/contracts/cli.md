# Контракт: команды CLI фичи 005

Логика в `services.py` и новых модулях, CLI только печатает. Коды выхода как в 001–004:
0 успех, 2 неверные аргументы или проверка, 4 отказ по правилам (длина, лимит), 5 занято
(задача идёт или Reel публикуется), 1 прочее. Команды чтения принимают `--json`.
Токены CLI не печатает никогда.

## Скачивание (US1)

`reelsclipper export <JOB> <N> [--raw] [--to DIR]`

Копия готового Reel (или сырого клипа с `--raw`) в «Загрузки» (или `DIR`). Печатает
путь. Существующий файл не перезаписывается: имя получает « (2)».

## Обрезка (US2)

`reelsclipper trim <JOB> <N> [--start S] [--end S] [--shift-start ±S] [--shift-end ±S] [--exact] [--reset]`

Абсолютные границы в секундах исходника или сдвиги относительно текущих. `--exact`
отключает прилипание к фразе (FR-011). `--reset` возвращает отрезок, выбранный системой.
Печатает итоговые границы, длину и предупреждение, если длина вне 30–60 с. Пересобирает
один Reel (выводит прогресс этапов). Код 4: длина вне лимитов Reels или Reel
опубликован; код 5: Reel публикуется сейчас.

## Баннеры (US6)

- `reelsclipper banners list [--json]`
- `reelsclipper banners add-image <имя> <файл.png>`
- `reelsclipper banners add-text <имя> <текст> [--color #RRGGBB] [--bg #RRGGBB] [--bg-opacity 0-100] [--size S|M|L]`
- `reelsclipper banners delete <id|имя>`
- `reelsclipper banner put <JOB> <N> <id|имя> [--x 0-1] [--y 0-1] [--width 0.05-1] [--from S] [--to S]`
- `reelsclipper banner remove <JOB> <N> <номер на Reel>`
- `reelsclipper banner list <JOB> <N>`

`put` и `remove` пересобирают один Reel. Перекрытие заголовка или субтитров печатается
предупреждением. Скрытая `banner set <JOB> <N> --data '<JSON>'` заменяет весь список
(её вызывает воркер окна). Время `--from/--to` в секундах от начала клипа.

## Аккаунты (US3)

- `reelsclipper ig login [--token T] [--ig-user-id ID]`: добавляет аккаунт или обновляет
  вход существующего (как в 002; без флага токен спрашивается скрыто).
- `reelsclipper ig accounts [--json]`: список: №, @имя, статус, доступ до, основной.
- `reelsclipper ig default <@имя|id>`
- `reelsclipper ig logout <@имя|id> [--move-to <@имя|id> | --unqueue]`: без флага при Reels
  в плане код 4 с подсказкой.
- `reelsclipper ig status [<@имя|id>]`

## План (US3, US4)

- `reelsclipper queue add <JOB> [--clips 1,3] [--account <@имя|id>]`
- `reelsclipper queue account <pub_id> <@имя|id>`: сменить аккаунт строки до публикации.
- `reelsclipper queue at <pub_id> "<ДД.ММ.ГГГГ ЧЧ:ММ>"`: точное время (`fixed`).
- `reelsclipper queue at <pub_id> --slot`: вернуть строку в слоты.
- `reelsclipper queue list` показывает колонку аккаунта и пометку «точно».

## Расписание (US4)

- `reelsclipper schedule show [--days 14] [--json]`: слоты, часовой пояс ПК и ближайшие
  даты.
- `reelsclipper schedule set "пн,ср 18:00" "1,15 12:00" "каждый день 09:30"`: заменить все
  слоты. Формат слота: `<правило> ЧЧ:ММ`, правило это `каждый день`, дни недели
  (`пн,вт,ср,чт,пт,сб,вс`) или числа (`1,15,31`). Код 2 при ошибке разбора; предупреждение
  для 29–31.

## Свой ролик (US5)

`reelsclipper upload <файл> [--subtitles] [--hook] [--film] [--account <@имя|id>] [--publish-now | --at "<ДД.ММ.ГГГГ ЧЧ:ММ>" | --queue]`

Создаёт задачу с одним Reel и запускает обработку. Проверка файла до обработки: код 4 с
причиной (не видео, длина вне 3 с – 15 мин, файл не читается).
