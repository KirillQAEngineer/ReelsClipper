# Контракт: новые команды CLI

Остальные команды фич 001 и 002 не меняются по поведению и выводу; их логика переезжает в
`services.py`, контрактные тесты 001/002 остаются зелёными.

## `reelsclipper gui`

Открывает окно приложения.

| Опция | Смысл |
|---|---|
| `--browser` | вместо окна поднять сервер и открыть его в браузере (отладка, smoke-тесты) |
| `--demo` | демо-данные во временной папке вместо настоящих задач (только с `--browser`) |
| `--port N` | фиксированный порт (по умолчанию случайный) |

Если окно уже открыто, выводит его на передний план и выходит с кодом 0. Без pywebview
backend (Linux без GTK/Qt) пишет подсказку про `--browser` и выходит с кодом 2.

## `reelsclipper app install [--dest DIR]`

Создаёт `ReelsClipper.app` в `~/Applications` (или `DIR`, например `/Applications`).
Только macOS, на других ОС код 2 с фразой. Повторная установка перезаписывает бандл.
Печатает путь и подсказку «Открой из Spotlight: ReelsClipper».

## `reelsclipper app uninstall [--dest DIR]`

Удаляет бандл. Задачи, очередь, токен и настройки не трогает.

## `python -m reelsclipper.worker <op> --id <worker_id> [аргументы]`

Внутренний вход для окна, не для человека. Операции и аргументы:

| op | аргументы | что делает |
|---|---|---|
| `run` | `--url U [--pick] [--new]` | как `reelsclipper run` |
| `resume` | `--job J` | как `run` по задаче (с первого незавершённого этапа) |
| `stage` | `--job J --stage S [--force]` | как `reelsclipper stage` |
| `pick` | `--job J (--select 1,3,5 \| --default)` | как `reelsclipper pick` |
| `prepare` | `--job J` | как `reelsclipper stage prepare` |
| `caption` | `--job J --clip N` | пересборка одного клипа после правки текста |
| `publish_now` | `--pub P` | как `reelsclipper queue now` |

Код выхода как у соответствующей команды. Состояние в `data_dir/workers/<id>.json`.
