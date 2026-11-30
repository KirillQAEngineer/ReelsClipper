# Контракт: команды CLI фичи 004

Логика в `templates.py`, CLI только печатает результат. Коды выхода как в 001–003:
0 успех, 2 неверные аргументы или проверка шаблона, 1 прочие ошибки. `--json` у
команд чтения печатает JSON вместо таблицы.

## `reelsclipper templates list [--account KEY] [--json]`

Шаблоны текущего аккаунта (или `KEY`: `default`, `ig:<id>`): id, имя, версия, основной,
задач по шаблону. Без шаблонов у текущего аккаунта создаёт «Стандартный».

## `reelsclipper templates show <id|имя> [--json]`

Полное тело шаблона и предупреждения.

## `reelsclipper templates new <имя> [--from <id|имя>] [--file T.json] [поля]`
## `reelsclipper templates edit <id|имя> [--file T.json] [поля]`

Поля: `--caption "<формула>"`, `--hashtags "#a #b"`, `--hook "<формула>"` (пустая
строка = без заголовка), `--color #RRGGBB`, `--size S|M|L|XL`,
`--backdrop none|box|outline`, `--backdrop-color`, `--opacity 0-100`,
`--position top|center|above_subs`, `--uppercase/--no-uppercase`, `--duration 1-5`,
`--cover-at 0.1-0.9`. `--file` принимает тело как в `show --json`; флаги поверх него.
Ошибка проверки: код 2 и фраза с полем. Предупреждения печатаются, но не мешают.

## `reelsclipper templates copy <id|имя> <новое имя>`
## `reelsclipper templates rename <id|имя> <новое имя>`
## `reelsclipper templates delete <id|имя>`

Основной удалить нельзя (код 2: «Сначала сделай основным другой шаблон»).

## `reelsclipper templates default <id|имя>`

## `reelsclipper templates apply <job_id> [--template <id|имя>]`

Новый снимок шаблона в задачу (по умолчанию её шаблон или основной) и `prepare`.
Печатает, сколько клипов пересобрано, сколько только с новым описанием, сколько
пропущено как правленные руками (их тексты остаются, формулы применяются поверх) и
сколько не тронуто как выложенные.

## `reelsclipper templates preview <id|имя> [--job ID --clip N | --sample] [--out cover.jpg]`

Печатает собранное описание и счётчики, кадр обложки пишет в `--out`
(по умолчанию `./preview_cover.jpg`).

## Изменения существующих команд

- `reelsclipper run <url> [--template <id|имя>]`: шаблон задачи.
- `reelsclipper queue add <job_id> [--clips 1,3,5]`: только эти клипы; без `--clips`
  только отмеченные «Публиковать».
- `reelsclipper caption <job_id> <n> [--hook ""] [--publish/--no-publish]
  [--cover-at SEC | --cover-option K]`: пустой заголовок допустим; отметка и обложка.
- `reelsclipper stage prepare` строит варианты обложки (`publish/covers/`).

## Фильмы (US8)

- `reelsclipper run <url> --content film|other` (по умолчанию `other`).
- `reelsclipper film search <job_id> [--query "<название>"]`: совпадения TMDB (id,
  название, год); без `--query` запрос из названия исходного ролика.
- `reelsclipper film set <job_id> --tmdb <id>` или `--title "<название>" [--year Г]
  [--genres "драма,триллер"]`: подтвердить фильм (FilmInfo).
- `reelsclipper film posters <job_id>`: скачать до 6 постеров без надписей, список.
- `reelsclipper film poster <job_id> (--option K | --file poster.jpg) [--clip N]`.
- `reelsclipper film key`: ввести ключ TMDB скрытым вводом (в keyring), `--remove`.
