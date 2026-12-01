# Quickstart: проверка фичи 005

Окно: `uv run reelsclipper gui --browser --demo --no-open --port 8765` (демо-данные с
двумя аккаунтами и готовой задачей). Автотесты: `uv run pytest` (Instagram подменён).
Команды ниже идут на демо-задаче `last` или на реальной задаче владельца.

## 1. Скачивание (US1)

```bash
uv run reelsclipper export last 2          # готовый Reel в ~/Downloads
uv run reelsclipper export last 2 --raw    # сырой клип
uv run reelsclipper export last 2          # второй раз: имя с « (2)»
uv run reelsclipper metadata last 2        # исходных полей нет
```

Ожидание: готовый файл совпадает с `publish/reel_02_*.mp4` по sha256, сырой без
надписей, буфер обмена не изменился.

## 2. Обрезка (US2)

```bash
uv run reelsclipper trim last 2 --shift-start +3 --shift-end +5
uv run reelsclipper trim last 2 --end 99999          # код 4: за пределами исходника
uv run reelsclipper trim last 2 --reset
```

Ожидание: длина изменилась на ~2 с, субтитры совпадают со звуком, остальные Reels не
перекодированы (время изменения файлов то же), описание и «Публиковать» сохранились.

## 3. Аккаунты и общий план (US3)

```bash
uv run reelsclipper ig accounts
uv run reelsclipper queue add last --clips 1 --account @second
uv run reelsclipper queue list               # колонка аккаунта
uv run reelsclipper ig logout @second        # код 4: есть Reels в плане
uv run reelsclipper ig logout @second --move-to @first
```

На Mac владельца: «Instagram» → «Добавить аккаунт», вход вторым аккаунтом (токен вводит
сам), публикация одного Reel во второй аккаунт.

## 4. Расписание (US4)

```bash
uv run reelsclipper schedule set "пн,ср 18:00" "1,15 12:00"
uv run reelsclipper schedule show --days 60
uv run reelsclipper queue at 7 "24.12.2026 20:00"
```

Ожидание: даты совпадают с календарём; Reel 7 стоит на 24.12 20:00 и не двигается при
`schedule set`. `TZ=Europe/Moscow` при запуске меняет показ, а точное время остаётся тем
же моментом.

## 5. Свой ролик (US5)

```bash
uv run reelsclipper upload ~/Movies/horizontal.mp4
uv run reelsclipper upload ~/Movies/vertical.mp4 --subtitles --at "02.12.2026 19:00"
```

Ожидание: задача «Свой ролик» с одним Reel 1080×1920, у второго субтитры, описания по
шаблону, метаданные исходного файла не перешли.

## 6. Баннеры (US6)

```bash
uv run reelsclipper banners add-image Промо ./promo.png
uv run reelsclipper banners add-text Скидка "−20% по коду KINO" --bg "#000000" --bg-opacity 60
uv run reelsclipper banner put last 2 Промо --x 0.8 --y 0.85 --width 0.3 --from 5 --to 10
uv run reelsclipper banner put last 3 Скидка
```

Ожидание: кадр Reel 2 на 3 с без баннера, на 7 с с баннером; Reel 3 с плашкой весь
ролик; удаление «Промо» из библиотеки не меняет Reel 2.
