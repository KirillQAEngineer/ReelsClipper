# Quickstart: публикация Reels в Instagram

Как запустить и проверить фичу 002 на ПК владельца. Нужна установка фичи 001
([quickstart 001](../001-link-to-clips/quickstart.md)) и хотя бы одна готовая задача.

## 1. Подключение Instagram (один раз, ~15 минут)

1. Аккаунт Instagram должен быть профессиональным: Настройки → Тип аккаунта → Business
   или Creator.
2. На [developers.facebook.com](https://developers.facebook.com/apps) создай приложение
   типа Business, добавь продукт Instagram → API setup with Instagram login.
3. В разделе Roles → Instagram Testers добавь свой аккаунт и прими приглашение в
   Instagram (Настройки → Приложения и сайты → Приглашения тестировщика).
4. В API setup нажми Generate token у своего аккаунта и скопируй токен.
5. Подключи:

```bash
uv run reelsclipper ig login        # вставь токен, ввод скрыт
uv run reelsclipper ig status       # @name, Creator, доступ до …, можно публиковать
```

Токен лежит в Keychain, в git и логи не попадает. Приложение Meta остаётся в режиме
разработки: проверка Meta не нужна, публикуем только в свой аккаунт.

## 2. Фоновый планировщик (один раз)

```bash
uv run reelsclipper scheduler install   # запуск каждые 5 минут и при входе в систему
uv run reelsclipper scheduler status
```

Время публикаций в `.env`: `REELSCLIPPER_PUBLISH_TIMES=18:00` (до трёх через запятую),
постоянные хэштеги: `REELSCLIPPER_HASHTAGS=reels,подкаст`.

## 3. Проверка разработчиком (без сети и аккаунта)

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy src
uv run pytest -m "not models and not instagram" --cov=reelsclipper.core --cov-fail-under=80
```

## 4. Сценарии приёмки

### US1. Подготовка

```bash
uv run reelsclipper stage prepare last          # для задачи из фичи 001
open "$(uv run reelsclipper status last --json | jq -r .job_dir)/publish"
```

Ожидается: на каждый клип `reel_NN_*.mp4` с крупными субтитрами по 2–4 слова и хуком в
первые 2 с, `cover_NN.jpg` с хуком, описание в `captions.json`; в `report.md` у каждого
клипа хук, описание и источник (LLM или шаблон). Поправь описание одного клипа:

```bash
uv run reelsclipper caption last 2 --text "Своё описание"
```

Пересобирается только клип 2, видео не перекодируется (меняли только текст).

### US2. Публикация по расписанию

```bash
uv run reelsclipper queue add last              # план: по одному Reel в день в 18:00
uv run reelsclipper queue now 1                 # первый сразу, проверить в Instagram
uv run reelsclipper queue
```

Ожидается: Reel в аккаунте с субтитрами, обложкой-хуком и описанием, уведомление со
ссылкой; повтор `queue now 1` не публикует второй раз.

### US3. Догон

Выключи планировщик (`scheduler uninstall`), сдвинь два клипа на прошлое
(`queue move 2 "<10 минут назад>"`, `queue move 3 "<5 минут назад>"`), включи
(`scheduler install`). Ожидается: клип 2 выходит в течение 5 минут, клип 3 через 60 минут,
остальной план сдвинут, уведомление о догоне.

### Отказы

- `ig logout`, затем `queue now <N>`: код 5, `Instagram не подключён: reelsclipper ig login`.
- Остановить Ollama и `stage prepare last --force`: описания из шаблона, подготовка не
  падает.

## 5. Ручные критерии

- SC-005: посмотреть 10 Reels на телефоне без звука: субтитры читаются в 9 из 10,
  описание годно без правки в 7 из 10.
- SC-006: подготовка одного клипа ≤ 2 мин; `publish --due` без работы не виден в
  Мониторинге системы.
