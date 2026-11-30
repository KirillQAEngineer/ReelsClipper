# Implementation Plan: Минималистичное приложение ReelsClipper для ПК

**Branch**: `claude/project-thread-w52apy` | **Date**: 2026-11-30 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/003-desktop-gui/spec.md`

## Summary

Окно приложения поверх ядра фич 001 и 002. Технология выбрана владельцем 2026-11-30:
pywebview, нативное окно Cocoa с системным WKWebView (R1). Внутри минималистичный
интерфейс на HTML/CSS/JS без сборки, четыре раздела: Задачи, Публикации, Instagram,
Настройки. Интерфейс говорит с Python через маленький локальный HTTP-сервер (bottle) с
секретом сессии (R2). Вся тяжёлая работа идёт отдельными процессами-воркерами с
пониженным приоритетом и общим замком «одна тяжёлая задача за раз», поэтому окно
отзывчиво, а закрытие окна ничего не прерывает (R3). Логика команд CLI выносится в общий
сервисный слой, который вызывают и CLI, и окно (R6). Команда `reelsclipper app install`
кладёт `ReelsClipper.app` в «Программы»; он запускает текущий код проекта (R8). Через окно
проходит отложенная приёмка 002 и общая приёмка 001+002+003.

## Technical Context

**Language/Version**: Python 3.12+; интерфейс: HTML5, CSS, ES2020 без сборки и без npm

**Primary Dependencies**: всё из 001/002 плюс `pywebview>=6.2` (на macOS тянет
pyobjc-фреймворки Cocoa, WebKit, Quartz, Security, UniformTypeIdentifiers; `bottle`
приходит с ним). Других новых зависимостей нет.

**Storage**: SQLite фич 001/002 без новых таблиц; записи воркеров
`data_dir/workers/<id>.json` и их логи; настройки в `.env` проекта; токен по-прежнему в
Keychain

**Testing**: pytest: сервисный слой, HTTP API (вызов WSGI без окна), воркеры и замок,
запись `.env`, генерация `.app`, один экземпляр; Playwright smoke интерфейса на демо-данных
(маркер `gui`, вне CI); окно, Dock и `.app` при приёмке на Mac

**Target Platform**: macOS 12+ на Apple Silicon (MacBook владельца). Код окна
кроссплатформенный, но установка `.app` и проверка только macOS

**Project Type**: desktop-app поверх существующего CLI-пакета (один Python-пакет)

**Performance Goals**: окно готово ≤ 3 с (SC-002); отклик на действие ≤ 0,5 с во время
нарезки (SC-004); действие с очередью видно в плане ≤ 1 с (SC-005)

**Constraints**: простой ≤ 1% CPU и ≤ 200 МБ (SC-003); одна тяжёлая операция за раз,
`nice 10`; API доступно только с секретом сессии и только на 127.0.0.1; токен Instagram
не возвращается ни одной ручкой и не пишется в файлы; в сеть уходят только yt-dlp и
Instagram API

**Scale/Scope**: один пользователь; десятки задач; очередь до сотен публикаций;
4 раздела, ~10 экранов и диалогов

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Принцип | Как выполняется в плане | Статус |
|---|---|---|
| I. Сквозной конвейер | Окно не меняет этапы и не выполняет их само: каждая операция запускает то же ядро в воркере. Этапы остаются отдельными модулями с CLI, перезапуск продолжает с незавершённого этапа, однократность публикации держит `publish_lock` 002. | PASS |
| II. Локально и бесплатно | pywebview и WebKit бесплатны и open source / системные. Сервер слушает только 127.0.0.1. Ничего не уходит наружу, кроме загрузки ролика и Instagram API. Ограничение «ПК включён» прежнее. | PASS |
| III. Формат и качество | Не меняется: окно показывает те же клипы, оценки и причины выбора. | PASS |
| IV. Метаданные | Не меняется: окно не пишет видео, пересборка идёт через этап `prepare` с его проверкой. | PASS |
| V. Официальные API, секреты | Вход в Instagram через тот же сервис, что `ig login`; токен вводится скрыто, уходит только в keyring, ни одна ручка его не возвращает, логи воркеров маскируются (`secrets.mask`). Секрет сессии защищает локальное API от других программ и сайтов. | PASS |
| VI. Тесты | Вся Python-логика окна покрыта pytest в CI; рефакторинг CLI в сервисный слой страхуют существующие контрактные тесты; интерфейс проверяется smoke-тестом Playwright. ruff, mypy strict, покрытие ядра ≥ 80% сохраняются. | PASS |
| VII. Наблюдаемость и простота | Воркеры пишут свой лог и запись состояния; ошибки показываются одной фразой с переходом к логу. Новая зависимость одна (pywebview) и обоснована требованием продукта; без фронтенд-сборки, без демона. | PASS |
| Технологические ограничения | «Интерфейс: CLI обязателен» сохраняется. Пункт «локальный веб-интерфейс MAY появиться позже отдельной фичей» уточняется поправкой 1.1.0: графический интерфейс это нативное окно pywebview поверх того же ядра. | PASS (поправка в этом PR) |
| Процесс | Spec Kit, issue → ветка → PR → review → merge, документация в каждом PR. | PASS |

Повторная проверка после Phase 1: дизайн (data-model, контракты) нарушений не добавил.

## Project Structure

### Documentation (this feature)

```text
specs/003-desktop-gui/
├── plan.md              # этот файл
├── research.md          # R1–R10: окно, связь, воркеры, прогресс, ресурсы, .app
├── data-model.md        # WorkerRun, AppState, правки настроек, экраны
├── quickstart.md        # проверка фичи на Mac и в облаке
├── contracts/
│   ├── gui-api.md       # HTTP API окна (/api, /media)
│   ├── cli.md           # новые команды gui, app install/uninstall, worker
│   └── screens.md       # разделы и экраны интерфейса
├── checklists/
│   └── requirements.md
└── tasks.md             # /speckit-tasks
```

### Source Code (repository root)

```text
src/reelsclipper/
├── services.py          # НОВОЕ: логика команд для CLI и окна (ig, очередь, планировщик,
│                        #        doctor, caption, задачи, настройки), ServiceError
├── cli.py               # тоньше: печать результата services + новые команды gui, app
├── worker.py            # НОВОЕ: python -m reelsclipper.worker <op>; nice, heavy.lock,
│                        #        запись workers/<id>.json, маскирование лога
├── envfile.py           # НОВОЕ: чтение и запись REELSCLIPPER_* в .env с проверкой Settings
├── progress.py          # НОВОЕ: последний <stage>.progress из job.log.jsonl + оценка остатка
├── gui/
│   ├── __init__.py
│   ├── server.py        # bottle-приложение: /api/*, /media/*, статика, проверка токена
│   ├── app.py           # запуск pywebview, один экземпляр, имя и иконка в Dock
│   ├── single.py        # gui.lock + unix-сокет «show»
│   ├── bundle.py        # генерация ReelsClipper.app (Info.plist, скрипт, иконка)
│   ├── demo.py          # демо-данные для --demo (smoke-тесты интерфейса)
│   └── static/
│       ├── index.html
│       ├── app.css      # светлая и тёмная тема по системе
│       └── app.js       # роутинг разделов, опрос /api/state, действия
├── assets/
│   ├── icon.icns        # НОВОЕ: иконка приложения
│   └── icon.png
└── stages/              # + события <stage>.progress в download/analyze/render/prepare

tests/
├── unit/                # test_envfile, test_progress, test_worker_lock, test_bundle,
│                        # test_single_instance, test_services_*
├── contract/            # test_gui_api (WSGI без окна), test_cli_app; старые CLI-тесты
└── gui/                 # test_smoke.py: Playwright на --browser --demo (маркер gui)
```

**Structure Decision**: один пакет, как в 001/002. Окно это подпакет `gui/`, общий код
для CLI и окна в `services.py`, тяжёлые операции в `worker.py`. Интерфейс лежит в
пакете как статика, поэтому ставится вместе с ним и не требует сборки.

## Фазы реализации (для /speckit-tasks)

1. Setup + Foundational: зависимость pywebview, поправка конституции, `services.py` с
   переносом логики из CLI (CLI-тесты зелёные), `envfile.py`, `worker.py` с замком,
   `progress.py`, каркас `gui/server.py` с токеном и `/api/state`, статика-каркас.
2. US1 (P1, MVP): Задачи: новая задача по ссылке, список, этапы с прогрессом, клипы с
   видео, продолжить, перезапуск этапа, открыть папку.
3. US2 (P1): Instagram и Публикации: вход/выход, подготовка, правка хука и описания,
   очередь, перенос, снять, вернуть, повтор, опубликовать сейчас, переключатель
   планировщика.
4. US3 (P2): ручной выбор моментов.
5. US4 (P2): Настройки и проверка окружения.
6. US5 (P2): `app install`, один экземпляр, имя и иконка в Dock.
7. Polish: Playwright smoke, документация, замер ресурсов, совместная приёмка
   001+002+003 на Mac владельца.

## Complexity Tracking

Нарушений конституции нет. Новая зависимость pywebview обоснована требованием продукта о
нативном приложении и выбором владельца; альтернативы в research R1.
