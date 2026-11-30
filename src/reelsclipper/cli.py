"""Командная строка ``reelsclipper`` (contracts/cli.md)."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from reelsclipper import __version__, osscheduler
from reelsclipper.adapters.downloader import source_key
from reelsclipper.config import Settings, load_settings
from reelsclipper.core.publish_state import error_phrase
from reelsclipper.core.schedule import ScheduleError, parse_when
from reelsclipper.core.selection import SelectionError, parse_selection
from reelsclipper.errors import IgAuthError, IgError, SourceRejected, fmt_duration
from reelsclipper.joblog import JobLog
from reelsclipper.models import (
    JOB_ID_RE,
    STAGES,
    CandidateList,
    CaptionEntry,
    Captions,
    IgAccount,
    IgAccountStatus,
    IgAccountType,
    Job,
    JobMode,
    JobStatus,
    Publication,
    PublicationStatus,
    PublishAsset,
    Stage,
    StageStatus,
    TextSource,
    utcnow,
)
from reelsclipper.pipeline import (
    INTERRUPTED,
    LABELS,
    Pipeline,
    PipelineError,
    accept_selection,
    fmt_elapsed,
)
from reelsclipper.publisher import (
    ACTIVE as ACTIVE_STATUSES,
)
from reelsclipper.publisher import (
    PAUSE_TEXT,
    PUBLISH_LOG,
    Publisher,
    QueueError,
    next_free_slot,
    pause_queue,
    publish_lock,
    queue_job,
    resume_queue,
)
from reelsclipper.secrets import delete_token, get_token, mask, remember, set_token
from reelsclipper.stages import Adapters, AwaitingSelection, atomic_write_json, read_json
from reelsclipper.stages.download import check_probe
from reelsclipper.store import INFLIGHT, JobNotFound, Store, StoreError

app = typer.Typer(
    name="reelsclipper",
    help="Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК.",
    no_args_is_help=True,
    add_completion=False,
)

EXIT_OK = 0
EXIT_STAGE = 1
EXIT_ARGS = 2
EXIT_WAITING = 3
EXIT_REJECTED = 4
EXIT_PUBLISH = 5
EXIT_INTERRUPTED = 130


def make_adapters(settings: Settings) -> Adapters:
    """Настоящие инструменты. Тесты подменяют эту функцию фейками."""
    from reelsclipper.adapters.downloader import YtDlpDownloader
    from reelsclipper.adapters.exiftool import ExifTool
    from reelsclipper.adapters.faces import YuNetFaces
    from reelsclipper.adapters.ffmpeg import FFmpeg
    from reelsclipper.adapters.llm import OllamaLLM
    from reelsclipper.adapters.transcriber import WhisperTranscriber

    return Adapters(
        downloader=YtDlpDownloader(),
        ffmpeg=FFmpeg(),
        transcriber=WhisperTranscriber(
            settings.whisper_model, settings.whisper_device, settings.models_dir / "whisper"
        ),
        llm=OllamaLLM(settings.llm_model, settings.ollama_host) if settings.llm_model else None,
        faces=YuNetFaces(settings.models_dir),
        exiftool=ExifTool(),
    )


def make_instagram(settings: Settings, token: str, user_id: str | None = None) -> Any:
    """Настоящий клиент Instagram. Тесты подменяют эту функцию фейком."""
    from reelsclipper.adapters.instagram import InstagramClient

    return InstagramClient(token, settings.ig_api_version, user_id=user_id)


def _err(message: str) -> None:
    sys.stderr.write(" ".join(message.split()) + "\n")
    sys.stderr.flush()


def _fail(message: str, code: int) -> NoReturn:
    _err(message)
    raise typer.Exit(code)


def _settings(**overrides: object) -> Settings:
    try:
        return load_settings(**overrides)
    except ValidationError as exc:
        first = exc.errors()[0]
        _fail(f"Неверная настройка: {first.get('msg', exc)}", EXIT_ARGS)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version, is_eager=True, help="Показать версию."
    ),
) -> None:
    """Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК."""


def resolve_job(store: Store, ref: str) -> Job:
    """``JOB``: id задачи, путь к её папке или ``last``."""
    if ref == "last":
        job = store.last_job()
        if job is None:
            _fail("Задач ещё нет", EXIT_ARGS)
        return job
    if JOB_ID_RE.match(ref):
        try:
            return store.get_job(ref)
        except JobNotFound:
            _fail(f"Задача не найдена: {ref}", EXIT_ARGS)
    found = store.find_by_dir(Path(ref).expanduser().resolve())
    if found is None:
        found = store.find_by_dir(Path(ref).expanduser())
    if found is None:
        _fail(f"Задача не найдена: {ref}", EXIT_ARGS)
    return found


def _load_candidates(job: Job, settings: Settings) -> CandidateList:
    return CandidateList.model_validate(
        read_json(job.job_dir / "candidates.json"), context={"settings": settings}
    )


def show_candidates(console: Console, cl: CandidateList) -> None:
    """Таблица кандидатов по убыванию оценки (№ = rank)."""
    table = Table(title=f"Кандидаты: выбери от 5 до 10 (по умолчанию лучшие {cl.n_clips})")
    for col in ("№", "Время", "Длина", "Оценка", "Уверенность", "Причина", "Начало текста"):
        table.add_column(col)
    for c in sorted(cl.candidates, key=lambda x: x.rank):
        text = c.text.strip()
        table.add_row(
            str(c.rank),
            f"{fmt_duration(c.start_s)}–{fmt_duration(c.end_s)}",
            f"{round(c.end_s - c.start_s)} с",
            str(c.score),
            c.confidence.value,
            c.reason,
            (text[:40] + "…") if len(text) > 40 else text,
        )
    console.print(table)


def _ask_selection(console: Console, job: Job, settings: Settings) -> list[int] | None:
    cl = _load_candidates(job, settings)
    show_candidates(console, cl)
    answer = typer.prompt(
        f"Номера клипов (например 1,3,5-8), Enter = лучшие {cl.n_clips}",
        default="",
        show_default=False,
    )
    try:
        return parse_selection(answer, len(cl.candidates)) or None
    except SelectionError as exc:
        _fail(str(exc), EXIT_ARGS)


def _accept(store: Store, settings: Settings, job: Job, ranks: list[int] | None, **kw: bool) -> Job:
    try:
        return accept_selection(store, settings, job, ranks, **kw)
    except PipelineError as exc:
        _fail(str(exc), exc.exit_code)


def _drive(
    store: Store,
    settings: Settings,
    adapters: Adapters,
    job: Job,
    console: Console,
    *,
    interactive: bool,
) -> Job:
    """Гоняет конвейер; в режиме выбора спрашивает номера или выходит с кодом 3."""
    pipeline = Pipeline(store, settings, adapters, progress=console.print)
    while True:
        try:
            return pipeline.run(job)
        except AwaitingSelection:
            job = store.get_job(job.id)
            if not interactive:
                console.print(
                    f"Задача ждёт выбора моментов: reelsclipper pick {job.id} "
                    f"(кандидаты в {job.job_dir / 'candidates.json'})"
                )
                raise typer.Exit(EXIT_WAITING) from None
            ranks = _ask_selection(console, job, settings)
            job = _accept(store, settings, job, ranks)
        except PipelineError as exc:
            _fail(str(exc), exc.exit_code)
        except KeyboardInterrupt:
            _fail("Прервано. Запусти ту же команду, чтобы продолжить.", EXIT_INTERRUPTED)


def _finish(console: Console, job: Job, started: float) -> None:
    clips = job.job_dir / "clips"
    console.print(f"Готово за {fmt_elapsed(time.monotonic() - started)}. Клипы: {clips}")


def _is_interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


@app.command()
def run(
    url: str = typer.Argument(..., help="Ссылка на один записанный ролик."),
    pick: bool = typer.Option(False, "--pick", help="Выбрать моменты из кандидатов вручную."),
    new: bool = typer.Option(False, "--new", help="Всегда новая задача для той же ссылки."),
    jobs_dir: Path | None = typer.Option(None, "--jobs-dir", help="Папка для задач."),
) -> None:
    """Создать задачу и пройти все этапы: от ссылки до готовых клипов."""
    settings = _settings(jobs_dir=jobs_dir)
    adapters = make_adapters(settings)
    if adapters.ffmpeg is not None and not adapters.ffmpeg.available():
        _fail("Не найден ffmpeg. Установи его и проверь окружение: reelsclipper doctor", 1)
    console = Console(highlight=False, soft_wrap=True)
    started = time.monotonic()
    mode = JobMode.PICK if pick else JobMode.AUTO
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        key: str | None = None
        existing: Job | None = None
        if not new:
            try:
                info = adapters.downloader.probe(url)
                check_probe(info, settings)
            except SourceRejected as exc:
                _fail(str(exc), EXIT_REJECTED)
            key = source_key(info)
            existing = store.find_by_source_key(key)
        if (
            existing is not None
            and existing.status == JobStatus.DONE
            and store.first_unfinished_stage(existing) is None
        ):
            console.print(f"Задача уже готова: {existing.job_dir / 'clips'}")
            return
        if existing is not None:
            stage = store.first_unfinished_stage(existing)
            label = LABELS[stage].lower() if stage else "конца"
            console.print(f"Продолжаю задачу {existing.id} с этапа «{label}»")
            job = existing
        else:
            job = store.create_job(url, settings.jobs_dir, mode, source_key=key)
        job = _drive(store, settings, adapters, job, console, interactive=_is_interactive())
    _finish(console, job, started)


@app.command(name="pick")
def pick_cmd(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    select: str | None = typer.Option(None, "--select", help="Номера: 1,3,5-8."),
    from_file: bool = typer.Option(
        False, "--from-file", help="Взять selected: true из candidates.json."
    ),
    default: bool = typer.Option(False, "--default", help="Лучшие N по оценке."),
) -> None:
    """Принять выбор моментов (5–10) и продолжить нарезку."""
    if sum([select is not None, from_file, default]) > 1:
        _fail("Укажи только один способ: --select, --from-file или --default", EXIT_ARGS)
    settings = _settings()
    adapters = make_adapters(settings)
    console = Console(highlight=False, soft_wrap=True)
    started = time.monotonic()
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        job = resolve_job(store, job_ref)
        if not (job.job_dir / "candidates.json").exists():
            _fail("Кандидатов ещё нет: дождись этапа выбора моментов", EXIT_ARGS)
        ranks: list[int] | None
        if select is not None:
            k = len(_load_candidates(job, settings).candidates)
            try:
                ranks = parse_selection(select, k)
            except SelectionError as exc:
                _fail(str(exc), EXIT_ARGS)
            if not ranks:
                _fail("Нужно выбрать от 5 до 10 клипов, выбрано: 0", EXIT_ARGS)
        elif from_file or default:
            ranks = None
        else:
            ranks = _ask_selection(console, job, settings)
        job = _accept(store, settings, job, ranks, from_file=from_file)
        job = _drive(store, settings, adapters, job, console, interactive=False)
    _finish(console, job, started)


def _fmt_time(value: object) -> str:
    from datetime import datetime

    if not isinstance(value, datetime):
        return "—"
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S")


@app.command()
def status(
    job_ref: str = typer.Argument("last", metavar="[JOB]", help="id, путь к папке или last."),
    as_json: bool = typer.Option(False, "--json", help="Машинный вывод: Job + stages[]."),
) -> None:
    """Статус задачи: этапы со временем, текущий этап, причина ошибки."""
    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        runs = store.get_stages(job.id)
    if as_json:
        payload = job.model_dump(mode="json") | {
            "stages": [r.model_dump(mode="json", exclude={"job_id"}) for r in runs]
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    typer.echo(f"Задача {job.id}: {job.status.value}")
    typer.echo(f"Ссылка: {job.url}")
    typer.echo(f"Папка: {job.job_dir}")
    for r in runs:
        took = ""
        if r.started_at and r.finished_at:
            took = f" ({fmt_elapsed((r.finished_at - r.started_at).total_seconds())})"
        line = (
            f"  [{r.stage.order + 1}/{len(STAGES)}] {LABELS[r.stage]:<15} {r.status.value:<8} "
            f"{_fmt_time(r.started_at)} → {_fmt_time(r.finished_at)}{took}"
        )
        typer.echo(line)
    if job.current_stage is not None and job.status != JobStatus.DONE:
        typer.echo(f"Текущий этап: {LABELS[job.current_stage]}")
    if job.error:
        typer.echo(f"Причина: {job.error}")


@app.command()
def jobs(
    limit: int = typer.Option(20, "--limit", min=1, help="Сколько задач показать."),
) -> None:
    """Список задач: id, статус, ссылка, дата, число клипов."""
    settings = _settings()
    with Store(settings.db_path) as store:
        items = store.list_jobs(limit)
    if not items:
        typer.echo("Задач ещё нет")
        return
    table = Table()
    for col in ("id", "Статус", "Ссылка", "Создана", "Клипов"):
        table.add_column(col)
    for job in items:
        clips = len(list((job.job_dir / "clips").glob("clip_*.mp4")))
        table.add_row(job.id, job.status.value, job.url, _fmt_time(job.created_at), str(clips))
    Console(highlight=False, width=200).print(table)


@app.command()
def stage(
    name: Stage = typer.Argument(..., metavar="STAGE", help="download, analyze, select, ..."),
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    force: bool = typer.Option(False, "--force", help="Перезапустить готовый этап."),
) -> None:
    """Запустить один этап отдельно; предыдущие этапы должны быть готовы."""
    settings = _settings()
    adapters = make_adapters(settings)
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        job = resolve_job(store, job_ref)
        for prev in STAGES[: name.order]:
            if not store.stage_is_done(job, prev):
                _fail(
                    f"Сначала нужен этап «{LABELS[prev].lower()}»: reelsclipper stage "
                    f"{prev.value} {job.id}",
                    EXIT_ARGS,
                )
        if store.stage_is_done(job, name) and not force:
            console.print(f"Этап «{LABELS[name].lower()}» уже готов. Перезапуск: --force")
            return
        store.reset_stages_from(job.id, name)
        if job.status == JobStatus.WAITING_SELECTION:
            job = store.update_job(job.id, status=JobStatus.RUNNING)
        pipeline = Pipeline(store, settings, adapters, progress=console.print)
        try:
            job = pipeline.run(job, only=name)
        except AwaitingSelection:
            console.print(f"Задача ждёт выбора моментов: reelsclipper pick {job.id}")
            raise typer.Exit(EXIT_WAITING) from None
        except PipelineError as exc:
            _fail(str(exc), exc.exit_code)
        except KeyboardInterrupt:
            _fail("Прервано. Запусти ту же команду, чтобы продолжить.", EXIT_INTERRUPTED)
        if store.get_stage(job.id, name).status != StageStatus.DONE:
            _fail(f"Этап «{LABELS[name].lower()}» не завершился", EXIT_STAGE)


def _fmt_entry(entry: CaptionEntry, asset: PublishAsset | None) -> str:
    source = {"llm": "LLM", "template": "шаблон", "owner": "твой"}[
        (TextSource.OWNER if entry.edited else entry.source).value
    ]
    lines = [
        f"Клип {entry.index} (текст: {source})",
        f"Хук: {entry.hook}",
        f"Описание: {entry.text}",
        f"Хэштеги: {' '.join('#' + t for t in entry.hashtags) or '—'}",
    ]
    if asset is not None:
        lines.append(f"Reel: {asset.file}")
    return "\n".join(lines)


@app.command()
def caption(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    index: int = typer.Argument(..., metavar="N", help="Номер клипа."),
    hook: str | None = typer.Option(None, "--hook", help="Заголовок на обложке, до 6 слов."),
    text: str | None = typer.Option(None, "--text", help="Описание без хэштегов."),
    tags: str | None = typer.Option(None, "--tags", help="Хэштеги через запятую, без #."),
) -> None:
    """Показать или поправить хук, описание и хэштеги клипа перед публикацией."""
    from reelsclipper.core.caption import normalize_hashtags
    from reelsclipper.stages.prepare import captions_path, load_asset, load_captions

    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        job = resolve_job(store, job_ref)
        if not captions_path(job).exists():
            _fail(f"Сначала подготовь задачу: reelsclipper stage prepare {job.id}", EXIT_ARGS)
        captions = load_captions(job)
        entry = captions.get(index)
        if entry is None:
            _fail(f"Клипа {index} нет в задаче {job.id}", EXIT_ARGS)
        if hook is None and text is None and tags is None:
            console.print(_fmt_entry(entry, load_asset(job, index)))
            return
        published = [
            p
            for p in store.job_publications(job.id)
            if p.clip_index == index and p.status == PublicationStatus.PUBLISHED
        ]
        if published:
            _fail(f"Клип {index} уже опубликован, правка не применится.", EXIT_ARGS)
        update: dict[str, object] = {"edited": True}
        if hook is not None:
            update["hook"] = hook
        if text is not None:
            update["text"] = text
        if tags is not None:
            update["hashtags"] = normalize_hashtags(tags.split(","))
        try:
            new_entry = CaptionEntry.model_validate(entry.model_dump() | update)
        except ValidationError as exc:
            msg = str(exc.errors()[0].get("msg", exc)).removeprefix("Value error, ")
            _fail(f"Не подходит: {msg}", EXIT_ARGS)
        clips = [new_entry if c.index == index else c for c in captions.clips]
        atomic_write_json(captions_path(job), Captions(clips=clips))
        pipeline = Pipeline(store, settings, make_adapters(settings), progress=console.print)
        try:
            pipeline.run(job, only=Stage.PREPARE)
        except PipelineError as exc:
            _fail(str(exc), exc.exit_code)
        console.print(_fmt_entry(new_entry, load_asset(job, index)))


@app.command()
def doctor() -> None:
    """Проверить окружение: ffmpeg, Ollama и модель, кэш моделей, exiftool, место на диске."""
    settings = _settings()
    adapters = make_adapters(settings)
    ok = True

    def line(mark: str, text: str) -> None:
        typer.echo(f"[{mark}] {text}")

    version = adapters.ffmpeg.version() if adapters.ffmpeg is not None else None
    if version:
        line("ok", f"ffmpeg/ffprobe: {version}")
    else:
        ok = False
        line("!!", "ffmpeg/ffprobe не найдены: установи ffmpeg (обязательно)")

    if not settings.llm_model:
        line("--", "LLM отключена (REELSCLIPPER_LLM_MODEL пусто): оценка только эвристикой")
    elif adapters.llm is not None and adapters.llm.available():
        line("ok", f"Ollama {settings.ollama_host}: модель {settings.llm_model} есть")
    else:
        line(
            "--",
            f"Ollama или модель недоступны: запусти Ollama и выполни "
            f"`ollama pull {settings.llm_model}` (без неё оценка только эвристикой)",
        )

    whisper_dir = settings.models_dir / "whisper"
    has_whisper = whisper_dir.exists() and any(whisper_dir.iterdir())
    line(
        "ok" if has_whisper else "--",
        f"Whisper {settings.whisper_model}: "
        + ("в кэше" if has_whisper else "скачается при первом запуске"),
    )
    faces_cached = adapters.faces is not None and adapters.faces.cached()
    line(
        "ok" if faces_cached else "--",
        "YuNet (лица): " + ("в кэше" if faces_cached else "скачается при первом запуске"),
    )
    if version:
        if adapters.ffmpeg.has_filter("ass"):
            line("ok", "ffmpeg: фильтр ass (libass) для субтитров есть")
        else:
            ok = False
            line("!!", "ffmpeg собран без libass: субтитры не вшить, поставь полный ffmpeg")
    from reelsclipper.assets import FONT_FILE, FONT_SHA256

    font_ok = (
        FONT_FILE.exists() and hashlib.sha256(FONT_FILE.read_bytes()).hexdigest() == FONT_SHA256
    )
    if not font_ok:
        ok = False
    line(
        "ok" if font_ok else "!!",
        f"Шрифт субтитров: {FONT_FILE.name}" + ("" if font_ok else " повреждён или отсутствует"),
    )
    has_exif = adapters.exiftool is not None and adapters.exiftool.available()
    line(
        "ok" if has_exif else "--",
        "exiftool: " + ("есть" if has_exif else "не установлен (необязательно)"),
    )
    target = settings.jobs_dir
    while not target.exists() and target.parent != target:
        target = target.parent
    free_gb = shutil.disk_usage(target).free / 1e9
    line("ok" if free_gb >= 5 else "--", f"Свободно в {settings.jobs_dir}: {free_gb:.1f} ГБ")
    raise typer.Exit(EXIT_OK if ok else EXIT_STAGE)


# --- Instagram: аккаунт, очередь, публикация (фича 002, contracts/cli.md) --------------

ig_app = typer.Typer(help="Аккаунт Instagram для публикации.", no_args_is_help=True)
queue_app = typer.Typer(help="Очередь публикаций Reels.", invoke_without_command=True)
app.add_typer(ig_app, name="ig")
app.add_typer(queue_app, name="queue")

TYPE_LABELS = {"BUSINESS": "Business", "MEDIA_CREATOR": "Creator"}
TOKEN_DAYS = 60  # токен из панели Meta живёт 60 дней (research.md R11)


def _now() -> datetime:
    """Текущее время; тесты подменяют его, чтобы не зависеть от часов."""
    return utcnow()


def _notifier(settings: Settings, log: JobLog | None = None) -> Callable[[str], None]:
    from reelsclipper.notify import notify

    def send(message: str) -> None:
        notify(mask(message), enabled=settings.notify, log=log)

    return send


def _publisher(store: Store, settings: Settings, log: JobLog) -> Publisher:
    def factory() -> Any:
        token = get_token(settings)
        if not token:
            raise IgAuthError("токен Instagram не найден", 190)
        account = store.get_account()
        return make_instagram(settings, token, account.ig_user_id if account else None)

    def probe(path: Path) -> dict[str, Any]:
        return dict(make_adapters(settings).ffmpeg.probe(path))

    return Publisher(
        store=store,
        settings=settings,
        ig_factory=factory,
        probe=probe,
        notify=_notifier(settings, log),
        log=log,
    )


def _local(settings: Settings, when: datetime | None) -> str:
    return f"{when.astimezone(settings.tz):%d.%m %H:%M}" if when else "—"


@ig_app.command("login")
def ig_login(
    token: str | None = typer.Option(None, "--token", help="Токен; без флага спросит скрыто."),
) -> None:
    """Подключить профессиональный аккаунт Instagram по долгоживущему токену."""
    settings = _settings()
    if token is None:
        token = typer.prompt("Токен Instagram", hide_input=True)
    token = (token or "").strip()
    if not token:
        _fail("Токен пустой", EXIT_ARGS)
    remember(token)
    client = make_instagram(settings, token)
    try:
        me = client.me()
    except IgAuthError as exc:
        _fail(f"Токен не подошёл: {error_phrase(exc)}", EXIT_PUBLISH)
    except IgError as exc:
        _fail(f"Instagram не ответил: {error_phrase(exc)}", EXIT_STAGE)
    username = str(me.get("username") or "")
    kind = str(me.get("account_type") or "")
    if kind not in TYPE_LABELS:
        _fail(
            f"Аккаунт @{username} личный. Переключи его на Business или Creator "
            "в настройках Instagram.",
            EXIT_ARGS,
        )
    stored = set_token(token)
    env_token = settings.ig_access_token.get_secret_value() if settings.ig_access_token else ""
    if not stored and env_token != token:
        _fail(
            "Системного хранилища секретов нет. Положи токен в .env "
            "(REELSCLIPPER_IG_ACCESS_TOKEN) и повтори ig login без --token.",
            EXIT_ARGS,
        )
    now = _now()
    account = IgAccount(
        ig_user_id=str(me.get("user_id") or me.get("id") or ""),
        username=username,
        account_type=IgAccountType(kind),
        token_issued_at=now,
        token_expires_at=now + timedelta(days=TOKEN_DAYS),
    )
    with Store(settings.db_path) as store:
        store.upsert_account(account)
        resumed = resume_queue(store)
    typer.echo(
        f"Подключён @{username} ({TYPE_LABELS[kind]}), "
        f"доступ до {account.token_expires_at.astimezone(settings.tz):%d.%m.%Y}"
    )
    if resumed:
        typer.echo(f"Очередь снята с паузы: {resumed} публикаций.")
    _scheduler_hint(settings)


@ig_app.command("status")
def ig_status() -> None:
    """Аккаунт, срок доступа и суточная квота. Код 5, если публиковать нельзя."""
    settings = _settings()
    with Store(settings.db_path) as store:
        account = store.get_account()
    if account is None:
        _fail("Instagram не подключён: reelsclipper ig login", EXIT_PUBLISH)
    typer.echo(f"Аккаунт: @{account.username} ({TYPE_LABELS[account.account_type.value]})")
    typer.echo(f"Доступ до: {account.token_expires_at.astimezone(settings.tz):%d.%m.%Y}")
    token = get_token(settings)
    if account.status != IgAccountStatus.ACTIVE or not token:
        _fail("Доступа нет: reelsclipper ig login", EXIT_PUBLISH)
    if account.token_expires_at <= _now():
        _fail("Доступ истёк: reelsclipper ig login", EXIT_PUBLISH)
    try:
        used, total = make_instagram(settings, token, account.ig_user_id).publishing_limit()
    except IgAuthError as exc:
        _fail(f"Нет права на публикацию: {error_phrase(exc)}", EXIT_PUBLISH)
    except IgError as exc:
        _fail(f"Instagram не ответил: {error_phrase(exc)}", EXIT_STAGE)
    typer.echo("Публикация: разрешена")
    typer.echo(f"Квота за сутки: {used} из {total}")


@ig_app.command("logout")
def ig_logout() -> None:
    """Удалить токен и поставить очередь на паузу."""
    settings = _settings()
    delete_token()
    with Store(settings.db_path) as store:
        if store.get_account() is not None:
            store.set_account_status(IgAccountStatus.REVOKED)
        paused = pause_queue(store)
    typer.echo("Токен удалён." + (f" Очередь на паузе: {paused} публикаций." if paused else ""))


QUEUE_LABELS = {
    "queued": "в очереди",
    "uploading": "загрузка",
    "processing": "обработка",
    "publishing": "публикация",
    "published": "опубликован",
    "failed": "ошибка",
    "paused": "пауза",
    "removed": "снят",
}


def _short(text: str, limit: int = 32) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _plan_rows(store: Store, pubs: list[Publication]) -> list[dict[str, Any]]:
    from reelsclipper.stages.prepare import load_asset

    jobs: dict[str, Job | None] = {}
    rows = []
    for p in pubs:
        if p.job_id not in jobs:
            try:
                jobs[p.job_id] = store.get_job(p.job_id)
            except JobNotFound:
                jobs[p.job_id] = None
        job = jobs[p.job_id]
        asset = load_asset(job, p.clip_index) if job is not None else None
        rows.append({"pub": p, "hook": asset.hook if asset else ""})
    return rows


def _print_plan(settings: Settings, store: Store, pubs: list[Publication]) -> None:
    typer.echo(f"{'№':<4}{'Когда (местное)':<20}{'Задача':<23}{'Клип':<6}{'Статус':<12}Описание")
    for row in _plan_rows(store, pubs):
        p = row["pub"]
        when = p.published_at if p.status == PublicationStatus.PUBLISHED else p.slot_at
        typer.echo(
            f"{p.id:<4}{_local(settings, when):<20}{p.job_id:<23}{p.clip_index:<6}"
            f"{QUEUE_LABELS[p.status.value]:<12}{_short(row['hook'])}"
        )


@queue_app.callback()
def queue_main(ctx: typer.Context) -> None:
    """План публикаций; без подкоманды то же, что queue list."""
    if ctx.invoked_subcommand is None:
        queue_list(show_all=False, as_json=False)


@queue_app.command("list")
def queue_list(
    show_all: bool = typer.Option(False, "--all", help="С опубликованными и снятыми."),
    as_json: bool = typer.Option(False, "--json", help="Машинный вывод."),
) -> None:
    """План публикаций по времени."""
    settings = _settings()
    with Store(settings.db_path) as store:
        pubs = store.list_publications(
            None if show_all else (*ACTIVE_STATUSES, PublicationStatus.FAILED)
        )
        if as_json:
            payload = [
                r["pub"].model_dump(mode="json") | {"hook": r["hook"]}
                for r in _plan_rows(store, pubs)
            ]
            typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        if not pubs:
            typer.echo("Очередь пуста.")
            return
        _print_plan(settings, store, pubs)


@queue_app.command("add")
def queue_add(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
) -> None:
    """Поставить подготовленную задачу в очередь: клипы по убыванию оценки."""
    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        try:
            added = queue_job(store, settings, job, _now())
        except QueueError as exc:
            _fail(str(exc), EXIT_ARGS)
        if not added:
            typer.echo("Задача уже в очереди.")
            return
        _print_plan(settings, store, added)
    _scheduler_hint(settings)


def _get_pub(store: Store, pub_id: int) -> Publication:
    try:
        return store.get_publication(pub_id)
    except StoreError:
        _fail(f"Публикация не найдена: {pub_id}", EXIT_ARGS)


def _editable(pub: Publication) -> None:
    if pub.status == PublicationStatus.PUBLISHED:
        _fail(f"Публикация {pub.id} уже вышла, её нельзя менять.", EXIT_ARGS)
    if pub.status in INFLIGHT:
        _fail(f"Публикация {pub.id} загружается прямо сейчас, подожди.", EXIT_ARGS)


@queue_app.command("move")
def queue_move(
    pub_id: int = typer.Argument(..., metavar="PUB", help="Номер из queue list."),
    when: list[str] = typer.Argument(..., metavar="ДАТА ВРЕМЯ", help="01.12 18:00 или +2d."),
) -> None:
    """Перенести публикацию на другое время."""
    settings = _settings()
    with Store(settings.db_path) as store:
        pub = _get_pub(store, pub_id)
        _editable(pub)
        try:
            slot = parse_when(" ".join(when), _now(), settings.tz)
        except ScheduleError as exc:
            _fail(str(exc), EXIT_ARGS)
        store.update_publication(pub.id, slot_at=slot, next_attempt_at=None)
    typer.echo(f"Публикация {pub.id} перенесена на {_local(settings, slot)}")


@queue_app.command("remove")
def queue_remove(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Снять публикацию с очереди."""
    settings = _settings()
    with Store(settings.db_path) as store:
        pub = _get_pub(store, pub_id)
        _editable(pub)
        if pub.status != PublicationStatus.REMOVED:
            store.update_publication(pub.id, status=PublicationStatus.REMOVED)
    typer.echo(f"Публикация {pub.id} снята с очереди. Вернуть: reelsclipper queue restore {pub.id}")


@queue_app.command("restore")
def queue_restore(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Вернуть снятую публикацию в конец плана."""
    settings = _settings()
    with Store(settings.db_path) as store:
        pub = _get_pub(store, pub_id)
        if pub.status != PublicationStatus.REMOVED:
            _fail(f"Публикация {pub.id} не снята с очереди.", EXIT_ARGS)
        slot = next_free_slot(store, settings, _now(), exclude=pub.id)
        store.update_publication(
            pub.id, status=PublicationStatus.QUEUED, slot_at=slot, next_attempt_at=None
        )
    typer.echo(f"Публикация {pub.id} вернулась в очередь на {_local(settings, slot)}")


def _requeue(store: Store, pub: Publication, slot: datetime) -> Publication:
    return store.update_publication(
        pub.id,
        status=PublicationStatus.QUEUED,
        slot_at=slot,
        attempts=0,
        error=None,
        container_id=None,
        next_attempt_at=None,
    )


@queue_app.command("retry")
def queue_retry(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Повторить упавшую публикацию при следующем проходе."""
    settings = _settings()
    with Store(settings.db_path) as store:
        pub = _get_pub(store, pub_id)
        if pub.status != PublicationStatus.FAILED:
            _fail(f"Публикация {pub.id} не упала, повторять нечего.", EXIT_ARGS)
        now = _now()
        pub = _requeue(store, pub, max(pub.slot_at, now))
    typer.echo(f"Публикация {pub.id} снова в очереди на {_local(settings, pub.slot_at)}")


@queue_app.command("now")
def queue_now(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Опубликовать сразу, не дожидаясь слота; остальной план не сдвигается."""
    settings = _settings()
    with Store(settings.db_path) as store:
        pub = _get_pub(store, pub_id)
        _editable(pub)
        account = store.get_account()
        if account is None or account.status != IgAccountStatus.ACTIVE:
            _fail("Instagram не подключён: reelsclipper ig login", EXIT_PUBLISH)
        now = _now()
        _requeue(store, pub, now)
        log = JobLog(settings.data_dir, name=PUBLISH_LOG)
        try:
            with publish_lock(settings.publish_lock) as locked:
                if not locked:
                    _fail("Идёт другой проход публикации, повтори через минуту.", EXIT_STAGE)
                result = _publisher(store, settings, log).run(now, only=pub.id)
        finally:
            log.close()
        pub = store.get_publication(pub.id)
    if pub.status == PublicationStatus.PUBLISHED:
        typer.echo(f"Опубликовано: {pub.permalink or pub.media_id}")
        return
    if result.paused:
        _fail(PAUSE_TEXT, EXIT_PUBLISH)
    _fail(f"Не опубликовано: {pub.error or QUEUE_LABELS[pub.status.value]}", EXIT_STAGE)


@app.command("publish")
def publish_cmd(
    due: bool = typer.Option(False, "--due", help="Опубликовать всё, чему пора."),
) -> None:
    """Один проход планировщика: публикует Reels, у которых наступил слот."""
    if not due:
        _fail("Укажи --due или используй queue now <PUB>", EXIT_ARGS)
    settings = _settings()
    osscheduler.touch_stamp(settings.data_dir, _now())
    if not settings.db_path.exists():
        return
    with publish_lock(settings.publish_lock) as locked:
        if not locked:
            return
        with Store(settings.db_path) as store:
            log = JobLog(settings.data_dir, name=PUBLISH_LOG)
            try:
                _publisher(store, settings, log).run(_now())
            finally:
                log.close()


# --- фоновый планировщик (US3, research.md R8) -----------------------------------------

scheduler_app = typer.Typer(help="Автозапуск публикации каждые 5 минут.", no_args_is_help=True)
app.add_typer(scheduler_app, name="scheduler")
KIND_LABELS = {
    "launchd": "macOS LaunchAgent",
    "systemd": "systemd user timer",
    "schtasks": "Планировщик заданий Windows",
}


def _scheduler_plan(settings: Settings) -> osscheduler.Plan:
    return osscheduler.render(
        osscheduler.platform_kind(),
        cmd=osscheduler.command(),
        workdir=Path.cwd().resolve(),
        data_dir=settings.data_dir,
    )


def _scheduler_hint(settings: Settings) -> None:
    try:
        if osscheduler.installed(_scheduler_plan(settings)):
            return
    except Exception:
        return
    typer.echo("Автозапуск публикации не установлен: reelsclipper scheduler install")


@scheduler_app.command("install")
def scheduler_install(
    dry_run: bool = typer.Option(False, "--dry-run", help="Показать конфигурацию, не ставить."),
) -> None:
    """Запускать publish --due каждые 5 минут и при входе в систему."""
    settings = _settings()
    plan = _scheduler_plan(settings)
    if dry_run:
        typer.echo(osscheduler.dry_run_text(plan), nl=False)
        return
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        osscheduler.install(plan)
    except osscheduler.SchedulerError as exc:
        _fail(str(exc), EXIT_STAGE)
    typer.echo(f"Автозапуск установлен ({KIND_LABELS[plan.kind]}): каждые 5 минут из {Path.cwd()}")


@scheduler_app.command("uninstall")
def scheduler_uninstall() -> None:
    """Убрать автозапуск. Очередь остаётся, публиковать можно вручную."""
    settings = _settings()
    osscheduler.uninstall(_scheduler_plan(settings))
    typer.echo("Автозапуск убран.")


@scheduler_app.command("status")
def scheduler_status() -> None:
    """Установлен ли автозапуск, когда был последний проход, ближайшая публикация."""
    settings = _settings()
    plan = _scheduler_plan(settings)
    on = osscheduler.installed(plan)
    typer.echo(f"Автозапуск: {'установлен' if on else 'не установлен'} ({KIND_LABELS[plan.kind]})")
    last = osscheduler.last_pass(settings.data_dir)
    typer.echo(f"Последний проход: {_local(settings, last) if last else 'ещё не было'}")
    nearest = None
    if settings.db_path.exists():
        with Store(settings.db_path) as store:
            queued = store.list_publications((PublicationStatus.QUEUED,))
            nearest = queued[0] if queued else None
    if nearest is None:
        typer.echo("Ближайшая публикация: очередь пуста")
    else:
        typer.echo(
            f"Ближайшая публикация: {_local(settings, nearest.slot_at)} "
            f"(№ {nearest.id}, клип {nearest.clip_index})"
        )
    if not on:
        raise typer.Exit(EXIT_STAGE)
