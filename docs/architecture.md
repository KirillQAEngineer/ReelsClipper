# Архитектура ReelsClipper

Статус: фичи 001–003 приняты, 004 и 005 реализованы и ждут приёмки (issues #106, #107). Фича 001 (T001–T068): `reelsclipper run <ссылка>` проходит все шесть
этапов и кладёт клипы 9:16 с новыми метаданными и отчётом, с ручным выбором моментов и
продолжением после сбоя. Приёмка на ПК владельца:
[`checklists/acceptance.md`](specs/001-link-to-clips/checklists/acceptance.md). Подробности решений:
[`specs/001-link-to-clips/plan.md`](specs/001-link-to-clips/plan.md) и
[`research.md`](specs/001-link-to-clips/research.md). Порядок реализации (68 задач, MVP = US1):
[`tasks.md`](specs/001-link-to-clips/tasks.md).

## Конвейер

Одна задача = одна ссылка. Приложение работает на ПК владельца, анализ только локально.
Этапы независимые, каждый читает вход и пишет результат в папку задачи, поэтому
перезапуск продолжает с первого незавершённого этапа.

```
ссылка
  -> download   yt-dlp: проверка (5 мин–3 ч, не плейлист, не эфир), загрузка ≥720p
  -> analyze    ffmpeg WAV + faster-whisper small (слова с таймкодами),
                громкость (numpy), смены сцен (ffmpeg scdet)
  -> select     окна 30–60 с по границам фраз (окна по сетке только на участках без речи),
                эвристика, оценка Qwen2.5 3B (Ollama), выбор без пересечений с приоритетом
                окон, оценённых LLM; авто или --pick владельцем
  -> render     рефрейм 9:16: лица YuNet (OpenCV), говорящий по активности рта,
                сглаженный кроп -> ffmpeg H.264/AAC 1080×1920
  -> metadata   перепаковка без исходных метаданных, новые creation_time и uid,
                автопроверка ffprobe + байты (+ exiftool); брак в work/rejected
  -> prepare    [фича 002] субтитры + хук (ASS) -> вшивание -> чистые метаданные,
                описание Qwen 3B или шаблон, обложка -> publish/
  -> report     report.json + report.md, уведомление на ПК
  -> [фича 002, в работе] очередь и публикация по расписанию через Instagram Graph API
```

| Этап | Фича | Спецификация |
|---|---|---|
| Загрузка, анализ, выбор, нарезка, метаданные, отчёт | 001 | [`spec.md`](specs/001-link-to-clips/spec.md), [`plan.md`](specs/001-link-to-clips/plan.md) |
| Подготовка к публикации, очередь, публикация, догон | 002 (задачи) | [`spec.md`](specs/002-instagram-publishing/spec.md), [`plan.md`](specs/002-instagram-publishing/plan.md), [`tasks.md`](specs/002-instagram-publishing/tasks.md) |
| Обрезка и баннеры Reel, скачивание, свой ролик, несколько аккаунтов, слоты расписания | 005 (задачи) | [`spec.md`](specs/005-reel-editing-accounts/spec.md), [`plan.md`](specs/005-reel-editing-accounts/plan.md), [`tasks.md`](specs/005-reel-editing-accounts/tasks.md) |

Количество клипов: N = min(10, max(5, ⌈длина в минутах / 6⌉)).

## Публикация (фича 002, готова в коде, приёмка отложена до GUI)

Готово: Setup + Foundational (T001–T012) и US1 подготовка Reels (T013–T024). Этап
`prepare` делает из каждого клипа Reel: субтитры по 2–4 слова и хук на 0–2 с в одном ASS,
вшивание ffmpeg (libass, шрифт из пакета, половина ядер, пониженный приоритет), та же
перепаковка и проверка метаданных, что у клипов, превью обложки (кадр 1 с). Описание пишет
Qwen 3B, мусор отбрасывается, тогда шаблон из первой фразы. Повторный `prepare` перекодирует
только клипы с изменённым хуком или субтитрами; правка текста видео не трогает. Задачи
фичи 001 после обновления получают этап `prepare` (миграция `PRAGMA user_version`), `run`
догоняет его.

US2 публикация по расписанию (T025–T040) готова: `ig login` проверяет токен через
`GET /me` и кладёт его в системное хранилище секретов (keyring), `queue add` ставит Reels
задачи по убыванию оценки в свободные слоты общей очереди, `publish --due` публикует то,
чему пора. Ошибки Graph API разведены: временные повторяются через 1 и 5 мин (3 попытки),
код 190 ставит очередь на паузу до `ig login`, суточный лимит переносит Reel на следующий
слот, остальное помечается ошибкой одной фразой. Токен вырезается из логов, отчётов,
уведомлений и текстов ошибок.

US3 догон и автозапуск (T041–T046) готовы: `scheduler install` регистрирует
`publish --due` каждые 5 минут в планировщике ОС (macOS LaunchAgent с `StartInterval=300`
и `RunAtLoad`, Linux systemd user timer с `Persistent=true`, Windows `schtasks /SC MINUTE
/MO 5`) с абсолютным путём к `reelsclipper` и запуском из папки с `.env`. Если ПК был
выключен и слоты пропущены (слот старше 15 минут), первый пропущенный Reel выходит сразу,
следующие через `REELSCLIPPER_CATCHUP_GAP_MIN` (60 мин), будущий план сдвигается так,
чтобы в сутки было не больше публикаций, чем времён в `REELSCLIPPER_PUBLISH_TIMES`.
Приостановленная очередь не догоняется до `ig login`. Дальше: Polish и приёмка на ПК.

Решения: [`research.md`](specs/002-instagram-publishing/research.md). Порядок реализации (51 задача, MVP = US1 подготовка Reels): [`tasks.md`](specs/002-instagram-publishing/tasks.md).

```
metadata -> prepare   субтитры 2–4 слова (ASS, libass) + хук на 0–2 с, описание Qwen 3B
                      или шаблон, перепаковка и проверка метаданных -> publish/reel_NN_*.mp4
очередь (SQLite publications): слоты REELSCLIPPER_PUBLISH_TIMES, по умолчанию 18:00
планировщик ОС каждые 5 мин -> reelsclipper publish --due:
  токен (keyring, продление) -> восстановление незавершённых -> догон -> публикация:
  контейнер REELS (resumable, thumb_offset) -> загрузка файла с ПК -> статус -> media_publish
  -> permalink -> отчёт и уведомление
```

Против дублей: каждый шаг публикации фиксируется в базе до следующего вызова API, после
сбоя статус контейнера проверяется в Instagram. Между публикациями ничего не висит в памяти.

## Код

Готово отмечено `[+]`.

```
src/reelsclipper/
  __main__.py     [+] python -m reelsclipper
  cli.py          [+] Typer: run [--pick] [--new], resume, pick, status [--json], jobs,
                      stage [--force], doctor, caption, ig login/status/logout, tg login/status/channels/link/unlink/test/send [006], hashtags top/search [#171], dm status/add/remove/on/off/disclosure/check [#173], chat ask/history/clear [#174], queue add/also [#144]/list/
                      move/remove/restore/retry/now, publish --due, gui, app install/uninstall;
                      коды 0/1/2/3/4/5/130
  services.py     [003] общая логика CLI и окна: задачи, Instagram, очередь, описания,
                      планировщик, doctor; возвращает данные, ServiceError(message, code, field)
  exports.py      [005] скачивание готового Reel и сырого клипа в «Загрузки» без перезаписи
  edits.py        [005] обрезка одного Reel: правка publish/edits/clip_NN.json, границы с
                      прилипанием только у сдвинутых краёв, замок опубликованных (EditLocked,
                      коды 4/5), пересборка одного номера (render_one -> metadata_one ->
                      prepare only={N} -> отчёт), откат правки, если клип не заменился;
                      [US6] баннеры Reel (set_banners: только prepare этого номера,
                      check_banners, banner_warnings, banner_frame для предпросмотра);
                      [#108] preview_window: окно 9:16 для плеера во вкладке «Длина»
  uploads.py      [005] свой ролик (US5): приём файла потоком в data_dir/uploads/<id>.video,
                      проверка ffprobe до обработки (видео, 3 с – 15 мин, ≤ 4 ГБ), задача
                      kind=upload (файл -> source/upload.video, галочки и способ публикации в
                      source/upload.json), очистка загрузок старше суток;
                      [#135] add_folder: пакет из папки, по задаче на видеофайл, пропуск с причиной
                      (CLI `queue add-folder`; в окне то же делает JS по одному файлу через
                      POST /api/uploads и POST /api/jobs/upload)
  banners.py      [005] библиотека баннеров: PNG в data_dir/banners/<sha256>.png, текстовые
                      плашки, удаление файла только без ссылок из библиотеки и правок задач
  films.py        [004] фильм задачи: запрос из названия ролика, поиск и подтверждение в TMDB
                      или вручную, постеры без надписей и свой файл (publish/posters/), выбор
  templates.py    [004] шаблоны публикаций для CLI и окна: список по аккаунтам, сохранить,
                      копия, удалить, основной; снимок шаблона задачи publish/template.json,
                      «применить новую версию» (выложенные клипы не трогаются), предпросмотр
                      описания и обложки одним кадром ffmpeg с кэшем в data_dir/preview/
  locks.py        [003] файловые замки (fcntl/msvcrt): heavy.lock воркеров, publish.lock,
                      замок задачи work/.running.lock на время Pipeline.run
  worker.py       [003] фоновые операции окна: python -m reelsclipper.worker <id>, nice 10,
                      очередь тяжёлых через heavy.lock, запись workers/<id>.json и лог с маской
                      токена; внутри та же команда CLI, поэтому результат как в терминале
  progress.py     [003] прогресс этапа и «≈ N мин» по событиям <stage>.progress в job.log
  envfile.py      [003] правка .env из окна: только разрешённые поля, проверка через Settings,
                      атомарная запись с сохранением остальных строк
  gui/            [003] окно:
    server.py         bottle-приложение на 127.0.0.1: /api/* (токен сессии), /media, /thumb
    app.py            окно pywebview (Cocoa + WKWebView) или --browser; имя и иконка в Dock
    single.py         один экземпляр: gui.lock + сокет gui.sock, второй запуск показывает окно
    bundle.py         ReelsClipper.app в ~/Applications (Info.plist, скрипт запуска .venv)
    demo.py           демо-задачи для --demo (настоящий конвейер на фейках, без сети);
                      [005] второй аккаунт, слоты, библиотека баннеров, Reel с баннерами
                      во втором аккаунте, обрезанный Reel, задача «Свой ролик»
    static/           index.html, app.css, app.js: 5 разделов (с 004 «Шаблоны»), светлая
                      и тёмная тема; [A8] i18n.js + i18n_en.js: язык окна RU/EN (перевод
                      готовых узлов по словарю, MutationObserver, выбор в localStorage)
                      [#189] раздел «Концепт»: статичные макеты в app.js (viewConcept), без API
                      [#193] описание раздела и строка под каждой вкладкой (CONCEPT_TAB_NOTES)
  publisher.py    [002] очередь (queue_job, пауза), проход publish --due: блокировка
                      publish.lock, продление токена, восстановление, шаги R2, повторы;
                      [005] переход в UPLOADING под замком задачи work/.running.lock:
                      пока Reel обрезается, получает баннеры или пересобирается, строка
                      остаётся в очереди до следующего прохода (`queue now` код 5)
  secrets.py      [002] токен в keyring с фолбэком на .env, маскирование в логах;
                  [005] свой ключ у каждого аккаунта, перенос общего ключа;
                  [006] токен бота Telegram (ключ `telegram`, фолбэк REELSCLIPPER_TG_BOT_TOKEN);
                  [006] в publisher.py: _plan_telegram (строка tg_posts после публикации),
                      run_telegram (после прохода по всем аккаунтам; sending не повторяется);
                  [#143] _plan_youtube (строка yt_posts после публикации), run_youtube (после
                      Telegram; sending не повторяется; skipped >180 с; лимит 100 в сутки до загрузки;
                      auth-сбой ставит yt_problem), _yt_failed (уведомление, событие token/publish_failed)
                  [#164] _plan_tiktok (строка tt_posts после публикации), run_tiktok (после
                      YouTube; режимы draft/direct; лимиты 5/15 в сутки на аккаунт и creator_info до
                      загрузки; в draft подпись уходит владельцу событием published; auth-сбой ставит
                      tt_problem), _tt_failed (уведомление, события token/publish_failed)
                  [006] _tg_video (#123): Reel больше 50 МБ -> кеш publish/tg_*.mp4 через
                      FFmpeg.compress_to_size, иначе обложка или текст
  telegram.py     [006] привязка канала Telegram к аккаунту: make_client (токен из keyring),
                      link (проверка прав бота), unlink, send_test, prepare_send (очередь отправки для `tg send`)
  (TemplateBody [#145]: + subs: SubStyle, banners; в prepare стиль идёт в ASS и отпечаток)
  variants.py     [#144] copy_for_account: копия готовой задачи под другой аккаунт (жёсткие
                      ссылки на source/analysis/clips/work, свой снимок шаблона и prepare);
                      схема БД не менялась; GUI `POST /api/queue/<id>/also`, воркер-операция `also`
  youtube.py      [#142, #143] make_client(settings, account) (ключи приложения `youtube` + токен
                      канала `youtube:<ig_user_id>` из keyring или .env), unlink, set_privacy,
                      prepare_send (очередь отправки для `yt send` и окна)
  tiktok.py       [#164] make_client(settings, account) (ключи приложения `tiktok` + токен аккаунта
                      `tiktok:<ig_user_id>`; новый токен обновления сразу в keyring), unlink,
                      set_mode (draft/direct, приватность), prepare_send (очередь для `tt send`)
                  cli.py [#165]: группа `tt` (login/status/test/mode/privacy/unlink/send); login: ключи
                      приложения скрытым вводом, браузер, профиль, запись в Связку ключей; send идёт
                      под замком публикации, как `yt send`
  health.py       [#134] здоровье аккаунта из базы: токен (ok/warn/bad), публикации за 24 ч из 50,
                      последняя ошибка и успех, очередь; due_for_check: раз в сутки публикатор
                      проверяет токен (Publisher._probe_token); поле health в accounts.view;
                      [#142] строка youtube: канал, проблема входа, загрузки за сутки из 100;
                      [#164] строка tiktok: аккаунт, режим, проблема, отправлено за сутки из 5/15
  report_bundle.py [#156] отчёт для диагностики: build (zip: info, settings, accounts, queue, хвосты
                      логов), redact (токены, client_secret, chat id, домашняя папка, имя пользователя)
  updater.py      [#153] обновление из origin/main: check (git fetch, сравнение, кеш `update.json` в
                      папке данных, раз в сутки), apply (git pull --ff-only + uv sync; отказ при
                      правках, ветке не main, heavy.lock и publish.lock)
  posts.py        [#154] карусели и фото-сторис: add_post (проверки, спинтакс описания, слот),
                      prepare (FFmpeg.fit_media), retry/publish_now/remove; Publisher._posts выкладывает
  owner_notify.py [#133] уведомления владельцу в личный чат Telegram: state/bind/unbind/set_event/
                      send_test/dispatch (5 событий, настройки в таблице owner_prefs, схема v10);
                      dispatch вызывают publisher (published, publish_failed, token, queue_empty)
                      и pipeline (job); не бросает исключений
  accounts.py     [005] несколько аккаунтов: добавить (вход 002), основной, удалить с
                      переводом или снятием Reels из плана (AccountInUse, код 4), вид без токена
  analytics.py    [#115] «Аналитика»: каналы аккаунта (@username вручную), ролики через Business
                      Discovery (только ключ EAA, только Business/Creator), отбор залетевших
                      (лайков >= 2 × медиана последних 25 видео канала), топ-10, кеш на сутки
  hashtags.py     [#171] «Хештеги»: рейтинг из подписей роликов каналов (залетевшие первыми),
                      поиск ig_hashtag_search (только EAA + Public Content Access), лимит 30
                      разных хештегов за 7 дней по журналу `hashtag_queries` (схема v15)
  dashboard.py    [#185] единый дашборд аккаунтов: `account_health` + лимит Meta (вышло за 24 ч
                      и в плане на 24 ч, предупреждение от 45, ошибка выше 50) + очередь +
                      статистика из `media_stats` + `warmup.status`; всё из базы, без API
  warmup.py       [#184] прогрев аккаунта через официальный API: план (старт, цель, дни) в
                      `owner_prefs` (`warmup:<id>`, схема не менялась), норма Reels в сутки растёт
                      линейно, потолок 25 (лимит Meta 50 за 24 ч); `Publisher._warmup_defer`
                      переносит Reel сверх нормы на ближайший день с местом
  dm.py           [#172, #173] автоответ в Директе: правила (`dm_rules`), журнал ответов
                      (`dm_replies`, один ответ на сообщение), опрос переписок вместо вебхука
                      (проход планировщика `Publisher._dm` + `check_now`), окно 24 часа, лимит
                      30 в час, путь к человеку (событие owner_notify `dm_human`), схема v16
  chat.py         [#174] чат-помощник: сводка состояния (health) + справка в системной
                      подсказке, локальная Ollama (`OllamaLLM.reply`), токены вырезаются
                      (`report_bundle.redact`), история `chat_messages` (200 последних, схема v17);
                      ответ делает воркер-операция `chat` (тяжёлая, под `heavy.lock`)
  account_detail.py [#114] окно аккаунта: вход, лимит, Reels приложения и их статистика
                      (лайки, комментарии, просмотры из insights), кеш `media_stats` на сутки
  osscheduler.py  [002] автозапуск publish --due: plist launchd, systemd timer, schtasks;
                      отметка последнего прохода publish.last
  config.py       [+] настройки REELSCLIPPER_* и .env, пороги длительности, только локальный Ollama
  models.py       [+] pydantic-модели data-model.md (Job, StageRun, SourceVideo, Transcript,
                      Signals, MomentCandidate, CandidateList, Clip, MetadataCheck, JobReport)
  errors.py       [+] тексты отказа из contracts/cli.md
  spintax.py      [#132] выбор вариантов спинтакса: без повтора на аккаунте, память за клипом
                  (таблица spin_picks, схема v9)
  store.py        [+] SQLite (WAL): задачи, статусы этапов, переходы, проверка выходов на диске
  joblog.py       [+] job.log в JSON Lines + короткие строки в терминал
  notify.py       [+] уведомление на ПК (macOS: osascript), фолбэк в лог и звуковой сигнал
  pipeline.py     [+] этапы по порядку с первого незавершённого, статусы, прогресс [k/7],
                      ошибки одной фразой, уведомление об успехе и ошибке;
                      режим pick: waiting_selection и accept_selection (сброс render..report);
                      возобновление: зависшие running → failed «Прервано», готовые клипы
                      при перезапуске нарезки не пересоздаются
  assets/         [+] шрифт Montserrat ExtraBold (OFL) для субтитров и хука, SHA-256;
                      иконка и лого: серо-чёрное металлическое кольцо с play (#112),
                      icon.png (окно, лого в боковой панели GUI), icon.icns (Dock,
                      .app), icon.ico (Windows); все из scripts/make_icon.py [003]
  core/           [+] чистая логика без I/O, покрытие ≥ 80%:
    subtitles.py      [002] фрагменты 2–4 слова, перенос, ASS со стилями Sub и Hook;
                      [004] стиль заголовка из CoverStyle (размер, цвет, плашка/обводка,
                      положение, прописные, длительность), ужатие длинного заголовка
    covers.py         [004] варианты обложки: кадры раз в 0,5 с, резкость, лицо, непохожесть,
                      разнос по времени; до 3 подобранных плюс момент шаблона
    template.py       [004] формулы {text}/{hook}/{hashtags}, проверки лимитов Instagram,
                      предупреждения (в т.ч. повтор и склейка мест подстановки), встроенный
                      «Стандартный», film_tags: хэштеги фильма (название слитно + жанры);
                      [#132] спинтакс {a|b|{c|d}}: expand_spintax, выбор через SpinChooser
    caption.py        [002] проверка ответа LLM, шаблон, хэштеги, лимиты Instagram
    schedule.py       [002] слоты по REELSCLIPPER_PUBLISH_TIMES в часовом поясе, перенос,
                      разбор «01.12 18:00 / +2d», план догона
                      [005] слоты «время + каждый день / дни недели / числа месяца»
                      (REELSCLIPPER_SCHEDULE, JSON), разбор «пн,ср 18:00», «1,15 12:00»
    tg_caption.py     [006] подпись Reel для Telegram: обрезка по слову до 1024, хэштеги и ссылка на Reel
    publish_state.py  [002] переходы статуса публикации, решение после сбоя, классы ошибок
    reels_limits.py   [002] требования Instagram к файлу и описанию до загрузки
    trim.py           [005] границы фраз (пауза ≥ 0,25 с), snap_to_phrase, упор в начало и
                      конец исходника, лимиты Reels 3 с – 15 мин, предупреждение вне 30–60 с,
                      сдвиг момента обложки на тот же кадр исходника
    banners.py        [005] геометрия баннера в долях кадра (прямоугольник всегда в кадре),
                      перекрытие заголовка и субтитров, overlay с enable=between(t,a,b),
                      стиль и событие ASS текстовой плашки (BorderStyle=3), проверка PNG
    count.py          N = clamp(ceil(D/6 мин), 5, 10), K = ceil(1,5·N)
    windows.py        окна 30–60 с по границам слов; без речи по паузам, сценам и сетке
    scoring.py        эвристика 0–100 с причинами, короткий список для LLM, 0,6·llm + 0,4·эвр.
    selection.py      жадный выбор без пересечений (зазор 1 с), сначала окна с оценкой LLM,
                      укорачивание к 30 с,
                      плотная упаковка; разбор выбора владельца «1,3,5-8», проверка 5–10
    reframe.py        треки лиц по IoU, говорящий по активности рта, удержание 1,5 с,
                      мёртвая зона 8%, ограничение скорости; letterbox для вертикали
    metadata_check.py сверка тегов, глав, обложки, GPS, creation_time, uid и байтов файла
  adapters/       [+] downloader (yt-dlp), ffmpeg (probe, WAV, scdet+YDIF, кодер из stdin,
                      перепаковка), transcriber (faster-whisper), llm (Ollama, JSON-схема),
                      faces (YuNet, SHA-256), exiftool (опционально),
                      instagram [002] (httpx, rupload.facebook.com; ключ IGAA… через
                      graph.instagram.com, ключ EAA… через Facebook Login через graph.facebook.com),
                      tmdb [004] (httpx: поиск фильма, данные на русском, постеры iso_639_1=null;
                      ключ v3 или v4, маскируется),
                      telegram [006] (httpx, api.telegram.org: getMe, каналы из getUpdates,
                      проверка прав бота, sendMessage, sendVideo (multipart, лимит 50 МБ и подпись 1024 до загрузки); токен в адресе, ошибки без адреса и
                      через secrets.mask; TelegramError с видом auth/chat/rights/net/limit/size),
                      youtube [#142] (httpx: OAuth 2.0 loopback + PKCE, обновление доступа,
                      channels.list mine, возобновляемая загрузка videos.insert с докачкой по
                      Content-Range; YouTubeError с видом auth/quota/net/other; секреты через
                      secrets.mask; clamp_title: хук + #Shorts до 100 символов),
                      tiktok [#164] (httpx: OAuth Login Kit loopback 127.0.0.1:8421 + PKCE с
                      hex SHA-256, обновление доступа с заменой токена обновления (on_refresh),
                      creator_info, init draft/direct, загрузка кусками по 10 МБ PUT Content-Range,
                      опрос статуса; TikTokError auth/limit/audit/net/other; clamp_caption 2200 UTF-16)
  stages/         [+] download, analyze, select, render, metadata, prepare [002], report
                      + общие помощники; metadata.clean_and_check общая для клипов и Reels;
                      prepare [004] собирает описание, заголовок и обложку по снимку шаблона,
                      подбирает варианты обложки (publish/covers/), кадр позже заголовка
                      ставит стоп-кадром 0,5 с в начало Reel (тот же проход кодека)
                      [005] отрезок клипа берётся из правки владельца (selected_in_time_order),
                      номера клипов не меняются; render_one, metadata_one и prepare(only=)
                      пересобирают один Reel
tests/
  conftest.py     [+] синтетические ролики ffmpeg (testsrc2 + sine, теги, главы, обложка)
  fakes.py        [+] FakeDownloader, FakeTranscriber, FakeLLM
  harness.py      [+] сборка конвейера с фейками
  unit/           [+] ядро, модели, хранилище, адаптеры; test_privacy: в сеть ходят только
                      загрузчик, разовая загрузка моделей, клиент Instagram Graph API и клиент Telegram Bot API;
                      test_instagram на httpx.MockTransport, test_secrets
  publish_helpers.py  [002] подготовленная задача без ffmpeg и подключённый аккаунт
  contract/       [+] CLI run/pick/status/jobs/stage/doctor, JSON-схемы report и candidates (боевой прогон 5 мин)
  integration/    [+] полный конвейер, режим выбора и перевыбор, возобновление после сбоя,
                      нехватка места, брак метаданных,
                      вертикальный и немой ролик; test_real_models (маркер models):
                      настоящие faster-whisper, Ollama и YuNet, только на ПК владельца
  gui_client.py   [003] вызов WSGI-приложения окна без сервера
  contract/test_gui_api.py      [003] весь HTTP API окна на фейках
  integration/test_gui_worker.py [003] воркер даёт те же клипы, что CLI; «сейчас» публикует один раз
  unit/test_template_*, test_cover_style_ass, test_store_templates  [004] формулы, проверки,
                      ASS по стилю, схема v3 и миграция
  integration/test_prepare_templates.py  [004] снимок, применение, выложенные клипы, равенство с 002
  contract/test_cli_templates.py         [004] группа reelsclipper templates
  integration/test_metadata_005.py       [005] SC-003: обрезанный Reel, Reel с баннером,
                      скачанные Reel и клип, свой ролик без тегов и байтов исходника
  gui/            [003] smoke в браузере (маркер gui, вне CI): все разделы, обе темы, без
                      ошибок консоли; [005] вкладки «Длина» и «Баннеры», окно своего ролика;
                      скриншоты в tests/gui/out/
scripts/
  make_icon.py    [003] генерация иконки и лого во всех форматах (uv run --with pillow)
  measure_idle.py [003] CPU и память окна в простое (uv run --with psutil)
  install.ps1     [006] установка на Windows: uv, ffmpeg (winget), uv sync, ярлык, планировщик
  install.sh      [006] установка на macOS: uv, ffmpeg (brew), uv sync, .app, планировщик
```

`core/` не знает о внешних инструментах, `adapters/` прячут их за узкими интерфейсами,
`stages/` склеивают одно с другим. Так ядро тестируется быстро, а в интеграционных
тестах адаптеры подменяются фейками.

## Хранение

- SQLite `<data_dir>/reelsclipper.db`: таблицы `jobs` и `stages`. Повторная ссылка
  находится по ключу `extractor:video_id`.
- Папка задачи `<jobs_dir>/<job_id>/`: полная раскладка в
  [`contracts/job-folder.md`](specs/001-link-to-clips/contracts/job-folder.md).

```
<job_id>/
  job.log          JSON Lines
  source/          video.mp4, info.json, source.json
  analysis/        audio.wav, transcript.json, signals.json
  candidates.json  кандидаты с оценками и выбором
  work/            промежуточный рендер, брак
  clips/           итоговые клипы clip_NN_<8hex>.mp4
  publish/         фича 002: captions.json, Reels с субтитрами, обложки (этап prepare)
  report.json, report.md
```

Фича 002 добавляет в базу таблицы `ig_account` (одна строка, токен вне базы) и
`publications` (очередь и статусы публикаций, уникальная пара задача + клип).
Схема v5 (#114) добавляет `media_stats`: лайки, комментарии и просмотры (`NULL` = нет
данных) опубликованных Reels по `media_id` и время обновления. Схема v6 (#115):
`analytics_channels` (канал аккаунта, статус ok/unavailable/new, причина, время обновления;
уникальна пара аккаунт + имя, удаляется вместе с аккаунтом) и `channel_media` (последние
25 видео канала: ссылка, превью, лайки, комментарии, просмотры).
Схема v14 (#164): у `ig_accounts` колонки `tt_open_id`, `tt_display_name`, `tt_linked_at`,
`tt_mode` (draft), `tt_privacy` (SELF_ONLY), `tt_problem`; таблица `tt_posts` (публикация,
open_id, режим, статус pending/sending/sent/failed/skipped, publish_id, время, ошибка, попытки; одна
строка на публикацию). Лимит за сутки считается по `tt_posts`. Токен аккаунта свой (keyring
`tiktok:<ig_user_id>`).
Схема v13 (#154): таблицы `posts` (карусель или фото-сторис аккаунта: вид, описание, слот,
статус queued/uploading/publishing/published/failed, контейнер, media_id, ссылка, попытки,
ошибка) и `post_items` (пункты по порядку: файл, photo|video, длительность, контейнер пункта;
`UNIQUE(post_id, position)`, удаляются вместе с постом). Файлы поста лежат в
`<data_dir>/posts/<id>/` (`item_N.ext` исходники, `prep_N.mp4` приведённые).
Схема v12 (#142): у `ig_accounts` колонки `yt_channel_id`, `yt_channel_title`, `yt_linked_at`,
`yt_privacy` (public), `yt_category` (24), `yt_problem`; таблица `yt_posts` (публикация, канал,
статус pending/sending/sent/failed/skipped, video_id, время, ошибка, попытки; одна строка на
публикацию). Счётчик загрузок за сутки считается по `yt_posts`. Токен канала у каждого
аккаунта свой (keyring `youtube:<ig_user_id>`).
Схема v11 (#134): у `ig_accounts` колонки `token_checked_at` и `token_problem` (итог ежесуточной
проверки токена).
Схема v10 (#133): `owner_prefs` (ключ/значение: чат владельца, переключатели событий).
Схема v9 (#132): `spin_picks` (выбранный вариант спинтакса по задаче, клипу, полю и группе,
по ней же берётся «прошлый вариант» аккаунта).
Раскладка: [`contracts/job-folder.md`](specs/002-instagram-publishing/contracts/job-folder.md).

Фича 004 (схема v3): таблица `templates` (шаблоны по ключу аккаунта `default` или
`ig:<id>`, версия, ровно один основной на аккаунт), колонки `jobs.account_key` и
`jobs.template_id`. Миграция v2 → v3 сама ставит задачам текущий ключ. В папке задачи
`publish/template.json` это снимок шаблона, по которому собраны Reels; правка шаблона его
не меняет, пока не нажать «Применить». Задачи без снимка собираются по «Стандартному».
Колонка `jobs.content_type` (`other` или `film`). У фильма `publish/film.json` (название,
год, жанры, выбранный постер) и `publish/posters/` (скачанные и свои постеры, `index.json`,
готовые обложки `cover_<k>_*.jpg`). Варианты обложки Reels: `publish/covers/index.json` и
превью `clip_NN_k.jpg`. Обрезка владельцем (фича 005, US2): `publish/edits/clip_NN.json`
(`start_s`, `end_s`, `snap`, `banners`); нет файла = отрезок системы без баннеров;
перевыбор моментов (`pick`) стирает правки. Баннер на Reel хранится копией (тип, картинка
`banners/<sha256>.png` или текст, стиль, `x`/`y` центра и `width` долями кадра, отрезок),
поэтому от библиотеки не зависит; отпечаток Reel включает баннеры, `PublishAsset.banners`
считает прожжённые. Ключ TMDB только в Keychain (`reelsclipper`/`tmdb`) или
`REELSCLIPPER_TMDB_TOKEN`.
Модель: [`data-model.md`](specs/004-publication-templates/data-model.md).

Фича 005 (схема v4): таблица `ig_accounts` вместо `ig_account` (несколько аккаунтов,
ровно один основной `is_default`; миграция переносит подключённый аккаунт основным),
таблица `banners` (библиотека баннеров), колонки `publications.account_id` (целевой
аккаунт, пусто = основной) и `publications.fixed` (точное время владельца), `jobs.kind`
(`link` или `upload`). Токен каждого аккаунта лежит в keyring под ключом
`instagram:<ig_user_id>`; общий ключ `instagram` фичи 002 при первом обращении
переносится основному аккаунту и удаляется.

Telegram (фича 006, схема v8, #121): колонки `ig_accounts.tg_chat_id`, `tg_chat_title`,
`tg_linked_at` (канал аккаунта; в канал идут только Reels, вышедшие после `tg_linked_at`) и
таблица `tg_posts` (одна отправка на опубликованный Reel, `UNIQUE(publication_id)`, статус
`pending/sending/sent/failed`, `message_id`, `sent_at`, `error` с маской). Строку в `tg_posts`
(#122) ставит `publisher._plan_telegram` после публикации Reel; `run_telegram` отправляет
`pending` после прохода по всем аккаунтам: `sending` на время загрузки, потом `sent` или `failed`
(с уведомлением). Автоповторов нет, `sending` после прерывания переводится в `failed` и ждёт
`tg send`. Подпись собирает `core/tg_caption.py`: обрезка по слову до 1024, хэштеги и ссылка
на Reel в Instagram остаются. Большие Reels (#123): `publisher._tg_video` отдаёт сам файл,
если он до 50 МБ, иначе облегчённую копию `publish/tg_<имя Reel>.mp4` (кеш; пишется в
`.part.mp4` и `os.replace`, устаревшая по mtime пересобирается). Копию делает
`FFmpeg.compress_to_size`: один проход libx264 с битрейтом из длины ролика на цель 48 МБ
(аудио 96 кбит/с, запас 6%), половина ядер, низкий приоритет, метаданные Reel возвращает
чистая перепаковка `remux_clean`. Если сжать нельзя (битрейт ниже 250 кбит/с, сбой,
результат всё ещё больше 50 МБ), уходит `sendPhoto` с обложкой, описанием и ссылкой
(обложка до 10 МБ), а без обложки `sendMessage`. Статус `sent`, причина в `tg_posts.error`,
уведомление «пост без видео». Токен бота лежит в keyring
(`reelsclipper`/`telegram`) или в `REELSCLIPPER_TG_BOT_TOKEN`, в базе его нет.
Окно (#124): вкладка «Telegram» (`viewTelegram` в app.js), маршруты в «Способах взаимодействия».
Повторную отправку из окна запускает воркер `tg_send` (лёгкая операция, как `publish_now`;
вызывает `reelsclipper tg send <pub> [--again]`). В `report.md` строку «Telegram: …» по номеру
клипа добавляет `stages/report.tg_by_clip` из `tg_posts`; `report.json` и его схема (архив 001)
не меняются. Представление аккаунта (`accounts.view`, `ig accounts --json`) получило поле
`telegram`: `{chat_id, title}` или `null`.

Свой ролик (фича 005, US5, R10): задача `jobs.kind = upload`, `url = file://<имя файла>`
(без пути на ПК). Этапы те же, ветки по виду задачи: `download` переносит
`source/upload.video` в `source/video.mp4` и проверяет его; `analyze` распознаёт речь только
с галочкой «Субтитры» или «Заголовок» и при наличии звука; `select` пишет один кандидат на
весь ролик («Свой ролик»); `prepare` вшивает субтитры только с галочкой и ставит пустой
заголовок без неё. Лимиты 5–10 клипов и 30–60 с к такой задаче не применяются:
`models.job_settings()` даёт пороги Reels (3 с – 15 мин) и `Settings.single_clip`, их берут
конвейер, обрезка и отчёт. Публикация после обработки (`services.publish_upload`): в план,
в точное время (`fixed`) или сразу (`queue now`); повтор не дублирует строку.

Расписание (фича 005, US4): слоты лежат в `REELSCLIPPER_SCHEDULE` (JSON-список
`ScheduleSlot`), без него действуют ежедневные слоты из `REELSCLIPPER_PUBLISH_TIMES`. В
местный день выходит не больше публикаций, чем слотов в этот день. Часовой пояс берётся
только с ПК: окно его не пишет и при сохранении убирает `REELSCLIPPER_TIMEZONE` из `.env`
(остаётся переопределением для тестов). Строка с точным временем (`publications.fixed`)
не двигается ни при смене слотов, ни при догоне; остальные строки перестраиваются
(`publisher.replan`) после `schedule set` и при смене пояса ПК (`replan_if_tz_changed`,
пояс прошлого расчёта в `data_dir/schedule_state.json`, а если файл не записался, в памяти процесса, чтобы перестройка не повторялась на каждом проходе). `replan` двигает только строки в `queued`/`paused` (`Store.move_publication`), а `schedule set` при сбое перестройки возвращает прежний `.env`. Догоняемые публикации не встают на точное время другой строки. `queue move` тоже фиксирует время.

Несколько аккаунтов (фича 005, US3): строка плана уходит в `publications.account_id`, пусто
значит основной (при смене основного такие строки получают явный id прежнего, чтобы не
переехать). Выбор в карточке Reel до очереди хранится в `CaptionEntry.account_id`, `queue
add --account` его перекрывает. Ёмкость слота: один Reel на аккаунт (`taken_slots`,
`replan`, догон и перенос по лимиту считаются по аккаунту). `Publisher.run` разбирает
аккаунты по очереди, клиент создаётся на аккаунт (`ig_factory(account)`) со своим
ключом; потеря доступа ставит на паузу только строки этого аккаунта, вход снова снимает
с паузы только их. Новый аккаунт получает свой «Стандартный» шаблон; если выбран аккаунт
с другим шаблоном, окно предлагает «Собрать» (`POST /api/jobs/<id>/template` с
`switch_account`), но само не пересобирает. Если аккаунт задачи удалили, пока она
обрабатывалась, перед снимком шаблона `templates.rebind_orphan` переводит задачу на
основной аккаунт: его ключ, его основной шаблон, у своего ролика пустой `account_id` в
`upload.json`. Так Reel и описание оба оказываются у основного.

## Способы взаимодействия

Окно `ReelsClipper.app` (фича 003, раздел ниже) или командная строка (полный контракт:
[`contracts/cli.md`](specs/001-link-to-clips/contracts/cli.md)):

| Команда | Что делает |
|---|---|
| `reelsclipper run <ссылка> [--pick] [--new]` | вся задача одной командой, или продолжение прерванной |
| `reelsclipper pick <задача> [--select 1,3,5-8 \| --from-file \| --default]` | выбор 5–10 кандидатов |
| `reelsclipper status [задача] [--json]` | этап, статус, причина ошибки |
| `reelsclipper jobs` | список задач |
| `reelsclipper stage <этап> <задача> [--force]` | один этап отдельно |
| `reelsclipper caption <задача> <№> [--hook …] [--text …] [--tags …]` | показать или поправить хук, описание и хэштеги Reel (фича 002) |
| `reelsclipper ig login [--token …] [--ig-user-id …]` / `ig status [@имя]` / `ig logout` | подключить аккаунт Instagram или добавить ещё один (токен скрытым вводом; ключ EAA… через Facebook Login, при необходимости с ID аккаунта), проверить доступ и квоту, выйти из основного |
| `reelsclipper ig accounts [--json]` / `ig default @имя` / `ig logout @имя [--move-to @имя \| --unqueue]` | список аккаунтов, основной, удалить аккаунт (с Reels в плане без решения код 4) (фича 005) |
| `reelsclipper tg login [--remove]` / `tg status` / `tg channels` / `tg link @канал\|id [@имя]` / `tg unlink [@имя]` / `tg test [@имя]` | Telegram-канал аккаунта (фича 006): токен бота скрытым вводом в Keychain, бот и каналы, привязка и отвязка, тестовое сообщение |
| `reelsclipper tg send ПУБЛИКАЦИЯ [--again]` | отправить опубликованный Reel в канал аккаунта вручную (после сбоя или прерывания); `--again` повторяет уже отправленный (фича 006) |
| `reelsclipper queue add <задача> --account @имя` / `queue account <№> @имя` | поставить Reels в другой аккаунт, сменить аккаунт строки плана (фича 005) |
| `reelsclipper queue add <задача>` | поставить Reels задачи в очередь по слотам |
| `reelsclipper queue [list] [--all] [--json]` | план публикаций в местном времени |
| `reelsclipper queue move <№> <когда>` / `remove` / `restore` / `retry` / `now` | перенести, снять, вернуть, повторить, опубликовать сразу |
| `reelsclipper publish --due` | один проход планировщика (его вызывает ОС каждые 5 минут) |
| `reelsclipper scheduler install [--dry-run]` / `uninstall` / `status` | автозапуск публикации каждые 5 минут, последний проход, ближайшая публикация |
| `reelsclipper doctor` | проверка ffmpeg (и libass), шрифта, Ollama, моделей, места |
| `reelsclipper templates [list] / show / new / edit / copy / rename / delete / default` | шаблоны публикаций: формула описания и заголовка, хэштеги, стиль обложки (фича 004) |
| `reelsclipper templates preview <шаблон> [--job … --clip N] [--out cover.jpg]` | собранное описание со счётчиками и кадр обложки (на образце или клипе задачи) |
| `reelsclipper queue add <задача> --clips 1,3` | в очередь только эти Reels; без флага только отмеченные «Публиковать» (фича 004) |
| `reelsclipper caption <задача> <№> [--hook ""] [--no-publish] [--cover-option K \| --cover-at SEC]` | убрать заголовок, снять Reel с публикации, выбрать вариант обложки или свой момент (фича 004) |
| `reelsclipper templates apply <задача> [--template …]` | пересобрать Reels задачи по новой версии шаблона; правки и выложенные клипы сохраняются |
| `reelsclipper run <ссылка> --template <имя\|id>` | нарезать с выбранным шаблоном вместо основного |
| `reelsclipper run <ссылка> --content film` | задача «Фильм»: обложки Reels из постера с названием, жанром и годом |
| `reelsclipper film key [--remove]` | ключ TMDB скрытым вводом, проверка, хранение в Keychain |
| `reelsclipper film search / set / posters / poster <задача>` | найти и подтвердить фильм, скачать постеры без надписей, выбрать постер или свой файл |
| `reelsclipper resume [задача]` | продолжить задачу с первого незавершённого этапа без вопросов (фича 003) |
| `reelsclipper delete <задача> [--yes]` | удалить задачу: остановить её работу, снять Reels с плана, стереть папку |
| `reelsclipper metadata <задача> <№> [--json]` | что изменилось в метаданных клипа по сравнению с исходником |
| `reelsclipper export <задача> <№> [--raw] [--to DIR]` | скачать готовый Reel или сырой клип в «Загрузки» (фича 005) |
| `reelsclipper trim <задача> <№> [--start S] [--end S] [--shift-start ±S] [--shift-end ±S] [--exact] [--reset]` | подрезать или удлинить один Reel и пересобрать только его; `--exact` без прилипания к фразе, `--reset` вернуть отрезок системы; код 4 длина вне 3 с – 15 мин или Reel выложен, 5 публикуется (фича 005) |
| `reelsclipper upload <файл> [--subtitles] [--hook] [--film] [--account @имя\|id] [--template] [--publish-now \| --at "ДД.ММ.ГГГГ ЧЧ:ММ" \| --queue]` | свой готовый ролик: задача с одним Reel 9:16, публикация по выбору; код 4 файл не подошёл (не видео, повреждён, вне 3 с – 15 мин, больше 4 ГБ) (фича 005) |
| `reelsclipper banners [list] [--json]` / `banners add-image <имя> <файл.png>` / `banners add-text <имя> <текст> [--color] [--bg] [--bg-opacity] [--size S\|M\|L]` / `banners delete <id\|имя>` | библиотека баннеров; удаление не меняет собранные Reels (фича 005) |
| `reelsclipper banner put <задача> <№> <id\|имя> [--x] [--y] [--width] [--from S --to S]` / `banner remove <задача> <№> <номер>` / `banner list <задача> <№>` | баннеры на одном Reel с пересборкой только его; перекрытие заголовка или субтитров печатается предупреждением; код 4 Reel выложен, 5 публикуется (фича 005) |
| `reelsclipper schedule show [--days 14] [--json]` / `schedule set "пн,ср 18:00" "1,15 12:00"` | слоты расписания, пояс ПК и ближайшие даты; замена слотов с перестройкой плана (фича 005) |
| `reelsclipper queue at <№> "ДД.ММ.ГГГГ ЧЧ:ММ"` / `queue at <№> --slot` | точное время публикации (не сдвигается вместе со слотами, «точно» в плане) / вернуть в слоты |
| `reelsclipper gui [--browser] [--demo] [--port N]` | открыть окно; `--browser` в браузере, `--demo` на демо-данных |
| `reelsclipper queue add-carousel ФАЙЛЫ... [--caption] [--account] [--at]` / `queue add-photo-story ФОТО [--account] [--at]` / `posts` / `posts retry\|now\|remove ПОСТ` | карусель из 2–10 фото и видео, фото-сторис, список и действия над постами (этап 3, B3) |
| `reelsclipper report [--out ПАПКА]` | собрать zip для диагностики в `<data_dir>/reports/`: версия, ОС, схема БД, настройки, @имена аккаунтов, сводка очереди, хвосты логов; секреты вырезаны, никуда не отправляется (этап 3, A7) |
| `reelsclipper update check` / `update apply` | есть ли новая версия в origin/main / обновить (git pull --ff-only, uv sync); отказывает, пока идёт работа или есть правки (этап 3, A6) |
| `reelsclipper app install` / `app uninstall` | поставить или убрать ReelsClipper.app в ~/Applications (macOS) или ярлык ReelsClipper в меню «Пуск» (Windows, `gui/bundle.py`, `scripts/install.ps1`) |

Настройки через переменные `REELSCLIPPER_*` или `.env` (папка задач, модели Whisper и
Ollama, уведомления). Ollama принимается только по локальному адресу.

Контракт команд публикации: [`contracts/cli.md`](specs/002-instagram-publishing/contracts/cli.md).
Код выхода 5: публиковать нельзя (аккаунт не подключён, доступ истёк, нет права).
Лог проходов: `<data_dir>/publish.log`, отметка последнего прохода `<data_dir>/publish.last`.
Контракт окна: [`contracts/gui-api.md`](specs/003-desktop-gui/contracts/gui-api.md),
экраны: [`contracts/screens.md`](specs/003-desktop-gui/contracts/screens.md).

## CI/CD

`.github/workflows/ci.yml`, запускается на каждый pull request и push в `main`, GitHub Actions
на ubuntu-latest. Три джобы: `lint` (`ruff check`, `ruff format --check`, `mypy src` strict),
`test` (матрица из 4 шардов, в каждом ffmpeg из apt с проверкой libass и
`pytest -m "not models and not instagram and not gui" -n auto`) и `coverage` (сводит покрытие
всех шардов и падает ниже 80% для `reelsclipper.core`). Подробно, с замерами и тем, как
обновлять баланс шардов: [`docs/ci.md`](ci.md).
Тесты не ходят в сеть и не скачивают модели (декодер faster-whisper проверяется без модели,
это ловит несовместимую версию `av`, она ограничена `av<17`); тест с настоящими моделями запускается
вручную: `uv run pytest -m models -s`, боевая публикация в Instagram тоже только вручную
(`-m instagram`). Smoke окна в браузере (`-m gui`) требует node с Playwright и запускается
вручную или в облачной сессии. Зелёный CI обязателен перед merge
([конституция](constitution.md), принцип VI). Релизов и деплоя нет: приложение ставится на ПК из git.

## Приложение для ПК (фича 003)

Окно ReelsClipper поверх того же ядра: pywebview (нативное окно Cocoa с системным
WKWebView), интерфейс на HTML/CSS/JS без сборки в `src/reelsclipper/gui/static/`. Решения:
[`research.md`](specs/003-desktop-gui/research.md), план:
[`plan.md`](specs/003-desktop-gui/plan.md).

```
ReelsClipper.app (~/Applications, скрипт запускает .venv проекта)
  -> reelsclipper gui: pywebview-окно + bottle на 127.0.0.1 (секрет сессии)
       /api/*  -> services.py (общий с CLI): задачи, очередь, Instagram, планировщик, настройки
       /media/* -> клипы и превью из папки задачи (Range для перемотки)
       GET .../clips/<n>/edit -> отрезок, фразы и `preview` (#108): {url исходника через /media
                  с токеном, frame_w, frame_h, mode, crop_w, track: [[t_s исходника, левый край
                  окна], ...]} или null, если размер исходника неизвестен; собирает
                  edits.preview_window из work/render/clip_NN.json (нет сборки = окно по центру).
                  Вкладка «Длина» (trimPlayer в app.js) показывает окно 9:16 поверх исходника:
                  «Просмотр», «Начало»/«Конец» (±1,5 с от границы), «Стоп»; вне отрезка затемнено.
                  Без субтитров, хука и баннеров, без кодирования
       /api/banners, /banner-image/<id> -> библиотека баннеров (005); PUT .../clips/<n>/edit
                  с banners и POST .../banners/preview (кадр с баннерами до сохранения)
       POST /api/uploads (сырое тело, X-Filename), POST /api/jobs/upload, DELETE
                  /api/uploads/<id> -> свой ролик (005, US5), воркер upload --job
       GET /api/analytics/hashtags?account=<id> -> рейтинг хештегов и остаток лимита поиска (#171);
                  POST /api/analytics/hashtags/search {account_id, tag, kind: top|recent} ->
                  медиа, хештеги рядом, лимит (409: лимит 30/7 дней, ключ IGAA, нет Public Content
                  Access)
       GET /api/dashboard -> раздел «Дашборд» (#185, маршрут #/dashboard): по строке на аккаунт
                  (здоровье, лимит Meta с планом на 24 ч, очередь, статистика за 30 дней из
                  `media_stats`, прогрев), без запросов к Instagram; PUT /api/ig/<id>/warmup
                  {start, target, days}, DELETE /api/ig/<id>/warmup (#184)
       GET /api/dm -> раздел «Директ» (#173, маршрут #/dm): аккаунты, правила, последние ответы,
                  пометка; POST /api/ig/<id>/dm {enabled}, POST|DELETE /api/ig/<id>/dm/rules[/<rid>],
                  PUT /api/dm/disclosure {text|null}, POST /api/ig/<id>/dm/check (один проход сейчас)
       GET /api/chat -> раздел «Помощник» (#174, маршрут #/chat): история, `pending`
                  ({question, waiting}: waiting значит вопрос ждёт heavy.lock), `error` последнего
                  сбоя; POST /api/chat {question} -> 202 + воркер `chat` (409, если предыдущий
                  вопрос ещё идёт); DELETE /api/chat очистка
       GET /api/ig/<id>/detail[?refresh=1] -> окно аккаунта (#114, маршрут #/ig/<id>):
                  вход (IGAA/EAA), доступ до, лимит за сутки, итоги и последние 50 Reels,
                  опубликованных приложением, со статистикой. Статистика из `media_stats`;
                  старше суток или по кнопке «Обновить» запрашивается у Instagram
                  (поля like_count, comments_count, insights views; без права
                  instagram_manage_insights просмотры «нет данных»). Ошибка Instagram не
                  роняет окно: сохранённые цифры и причина в `stats_problem`. Сторис = 0 до #116
       GET /api/analytics[?account=<id>&refresh=1] -> раздел «Аналитика» (#115, маршрут
                  #/analytics[/<id>]): переключатель аккаунта, каналы со статусом, карусель
                  залетевших. Каналы старше суток обновляются при открытии (один запрос
                  Business Discovery на канал); ключ IGAA даёт `problem` с пояснением, сохранённые
                  данные остаются. POST /api/analytics/channels {account_id, username},
                  DELETE /api/analytics/channels/<id>. Недоступный канал не ломает остальные,
                  сеть и ключ обрывают обновление с причиной в `problem`
       GET /api/tg -> {configured, accounts: [{id, username, chat_id, title}]} (006, #124, вкладка
                  «Telegram», #/telegram); PUT /api/tg {token} проверяет getMe и кладёт токен в
                  Keychain (422 при плохом токене или без хранилища); DELETE /api/tg убирает токен;
                  GET /api/tg/channels -> {bot, channels: [{chat_id, title}]} (getUpdates);
                  POST /api/ig/<id>/telegram {channel} привязывает канал, DELETE отвязывает,
                  POST /api/ig/<id>/telegram/test шлёт тестовое сообщение. Ошибки Telegram: 422,
                  сеть 502, нет токена 409
       GET /api/tg/owner -> {linked, chat_title, events: [{id, label, enabled}]} (#133);
                  POST /api/tg/owner/chats -> {chats} (личные чаты, писавшие боту за 24 ч);
                  PUT /api/tg/owner {chat_id} привязывает только найденный чат; DELETE отвязывает;
                  PUT /api/tg/owner/events {event, enabled}; POST /api/tg/owner/test
       POST /api/queue/<id>/telegram {again?} -> повторная отправка Reel в канал, воркер tg_send
                  (202, без дублей по публикации; 409: Reel не опубликован, нет канала, уже
                  отправлен без again, отправка идёт). Публикации в /api/queue и в клипах задачи
                  несут `telegram: {status, label, error, sent_at}` или null и
                  `youtube: {status, label, error, sent_at, url}` или null
       GET /api/posts -> {posts: [{id, kind carousel|photo_story, account, caption, status, when_local,
                  error, permalink, items}], carousels_per_day, limits} (#155, раздел «Карусели», #/posts);
                  POST /api/posts/files (сырое тело, заголовок X-Filename) кладёт фото или видео во
                  временную папку `post_uploads` (до суток) -> {file_id, name, kind}; DELETE
                  /api/posts/files/<id>; POST /api/posts {kind, files: [file_id], account_id?, caption?,
                  at?} -> 201 пост (422 с причиной: число файлов, длина видео, спинтакс);
                  POST /api/posts/<id>/now|retry (409, если статус не подходит); DELETE /api/posts/<id>
       POST /api/report -> {path, name, size}: собирает отчёт и показывает файл в Finder/Проводнике
                  (#156, карточка «Отчёт для диагностики» в «Настройках»)
       GET /api/update -> сохранённый статус {state: up_to_date|behind|unavailable, behind,
                  commits, reason, checked_at, stale}; POST /api/update/check проверяет сейчас;
                  POST /api/update/apply обновляет (409 с причиной, если занято; restart: true,
                  когда код поменялся) (#153, плашка в боковой панели и карточка в «Настройках»)
       GET /api/tt -> {keys, redirect_uri, accounts: [{id, username, open_id, name, mode, privacy,
                  problem, used, total, login}]} (#166, вкладка «TikTok», #/tiktok); PUT /api/tt/keys
                  {client_key, client_secret} (в ответе их нет; нужна Связка ключей); DELETE /api/tt/keys;
                  POST /api/ig/<id>/tiktok {mode?, privacy?} -> 202, вход в браузере в фоне (окно
                  опрашивает `login`); DELETE /api/ig/<id>/tiktok; PUT /api/ig/<id>/tiktok/mode
                  {mode?, privacy?}; POST /api/queue/<id>/tiktok {again?} -> воркер tt_send;
                  в строке очереди `tiktok: {status, label, mode, error, sent_at}` или null
       GET /api/yt -> {keys, accounts: [{id, username, channel_id, title, privacy, problem,
                  login}], quota: {used, total}} (#143, вкладка «YouTube», #/youtube);
                  PUT /api/yt/keys {client_id, client_secret} кладёт ключи приложения в Keychain
                  (в ответе их нет); DELETE /api/yt/keys; POST /api/ig/<id>/youtube {privacy?}
                  запускает вход в фоновом потоке (браузер открывается на этом ПК, итог
                  опрашивается через `login: {status: waiting|done|error, message}`; 409 без ключей);
                  DELETE /api/ig/<id>/youtube отвязывает; PUT /api/ig/<id>/youtube/privacy.
                  POST /api/queue/<id>/youtube {again?} -> повторная отправка Short, воркер yt_send
                  (202, правила 409 как у Telegram)
       тяжёлые операции -> python -m reelsclipper.worker <op> (nice 10, heavy.lock,
                           data_dir/workers/<id>.json), живут после закрытия окна
  интерфейс опрашивает /api/state: 1 с при работе, 15 с в простое, не опрашивает свернутым
```

Задачи, запущенные из терминала, видны в окне как идущие: пока идёт `Pipeline.run`, задача
держит замок `work/.running.lock`. Задача в статусе «идёт» без замка показывается как
прерванная с кнопкой «Продолжить» (`reelsclipper resume`).

Установка: `uv run reelsclipper app install` (заодно прогревает байткод окна, чтобы
первый запуск не тратил секунды на компиляцию), затем ReelsClipper в Launchpad или
`~/Applications`. Нагрузка в простое: `uv run --with psutil python scripts/measure_idle.py` (окно, его
дочерние процессы и XPC-процессы WebKit, запущенные вместе с ним).

Ключи Instagram двух видов. «Instagram API with Instagram login» (IGAA…) работает через
graph.instagram.com, живёт 60 дней и продлевается планировщиком. «Instagram API with
Facebook Login for Business» (EAA…, в том числе бессрочный ключ системного пользователя
бизнес-портфеля с правами instagram_basic и instagram_content_publish) работает через
graph.facebook.com: аккаунт берётся по ID (поле в окне, `--ig-user-id`) или ищется среди
страниц ключа, срок узнаётся через `debug_token`, бессрочный ключ не продлевается.

Публикация из окна. «Опубликовать сейчас» запускает `queue now`: при временном сбое
(например, 503 от сервера загрузки) команда сама повторяет через 1 и 5 минут, не дожидаясь
автопубликации. В «Публикациях» у идущего Reel виден шаг (загрузка с процентом, обработка
в Instagram, публикация; файл `<data_dir>/publish_progress/<id>.json`), причина ошибки
понятными словами (исходный текст под «Подробнее»), номер попытки и время повтора. Кнопки:
«Опубликовать повторно» (для упавших и ждущих повтора) и «Отменить» (останавливает загрузку,
Reel возвращается в план на ближайший свободный слот; шаг «публикация» не отменяется).
У упавшего Reel кнопки активны всегда; таблица перерисовывается и в момент, когда воркер
публикации завершился. Видео уходит на rupload.facebook.com одним телом с `Content-Length`
(chunked-тело сервер не принимает: 503/400); ошибку rupload (`debug_info`: тип, текст,
`retriable`) приложение показывает целиком, а не только код HTTP.

Карусели и фото-сторис (B3, #154). Instagram принимает файл с ПК только как видео (resumable
upload), а фото лишь по публичной ссылке, поэтому фото превращается в видео (5 с в карусели,
3 с в сторис) через `FFmpeg.fit_media`: вписано целиком, поля закрашены размытым фоном, формат
4:5 (1080×1350) для карусели и 9:16 (1080×1920) для сторис, метаданные сброшены. Карусель:
`InstagramClient.create_carousel_item_container` (`media_type=VIDEO`, `is_carousel_item=true`,
resumable) для каждого пункта, затем `create_carousel_container` (`media_type=CAROUSEL`,
`children`), опрос контейнеров и `media_publish`. Слоты: отдельный поток от Reels, не больше
`carousels_per_day` (по умолчанию 1) в местный день на аккаунт, слоты Reels не занимаются.
Сбой до `media_publish` даёт статус `failed` (автоповторов нет, повтор `posts retry`); на шаге
`media_publish` контейнер сохраняется и следующий проход сверяет его статус, поэтому потерянный
ответ не даёт дубля (до 3 проходов). Telegram и YouTube постов не касаются.

Автосторис (#116). Таблица `stories` (схема v7, одна строка на опубликованный Reel,
`UNIQUE(publication_id)`) и флаг `ig_accounts.stories_enabled` (по умолчанию 0; вход заново его
не сбрасывает). Когда `Publisher._published` публикует Reel аккаунта с включённым флагом, он
ставит сторис с `due_at = published_at + story_delay_min` (0 = сразу). Тот же проход
планировщика (`Publisher._stories`, не при «Опубликовать сейчас») берёт наступившие сторис:
файл Reel (длиннее `story_max_s` обрезается `FFmpeg.cut_head` до `story_max_s - 0.5` с),
`InstagramClient.create_story_container` (`media_type=STORIES`, `upload_type=resumable`), та же
загрузка на rupload, опрос контейнера, `media_publish`. Статус `publishing` с контейнером после
сбоя сверяется со статусом контейнера (не дублируем); сторис старше 12 ч пропускается. Сбой
сторис (до 3 попыток) не влияет на Reel; потеря доступа ставит очередь на паузу как у Reel.
Сбой на шаге `media_publish` сторис не сбрасывает контейнер: повтор сверяет его статус
(опубликован, готов, ещё обрабатывается), поэтому потерянный ответ не даёт дубля. Занятый
суточный лимит переносит сторис на час без расхода попыток. Обрезка `cut_head` сбрасывает
метаданные так же, как `remux_clean` (`-map_metadata -1`, bitexact).
