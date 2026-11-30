"""Командная строка ``reelsclipper`` (contracts/cli.md)."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from reelsclipper import __version__, osscheduler, services
from reelsclipper.adapters.downloader import source_key
from reelsclipper.config import Settings, load_settings
from reelsclipper.core.selection import SelectionError, parse_selection
from reelsclipper.errors import IgAuthError, SourceRejected, fmt_duration
from reelsclipper.joblog import JobLog
from reelsclipper.models import (
    STAGES,
    CandidateList,
    CaptionEntry,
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
    PAUSE_TEXT,
    PUBLISH_LOG,
    Publisher,
    publish_lock,
)
from reelsclipper.secrets import get_token, mask
from reelsclipper.services import KIND_LABELS, QUEUE_LABELS, TYPE_LABELS, ServiceError
from reelsclipper.stages import Adapters, AwaitingSelection, read_json
from reelsclipper.stages.download import check_probe
from reelsclipper.store import Store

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


def _access_until(account: Any, settings: Settings) -> str:
    if services.never_expires(account):
        return "бессрочный"
    return f"до {account.token_expires_at.astimezone(settings.tz):%d.%m.%Y}"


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
    try:
        return services.resolve_job(store, ref)
    except ServiceError as exc:
        _fail(exc.message, exc.code)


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


@app.command()
def resume(
    job_ref: str = typer.Argument("last", metavar="[JOB]", help="id, путь к папке или last."),
) -> None:
    """Продолжить задачу с первого незавершённого этапа (без повторной проверки ссылки)."""
    settings = _settings()
    adapters = make_adapters(settings)
    console = Console(highlight=False, soft_wrap=True)
    started = time.monotonic()
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        job = resolve_job(store, job_ref)
        if job.status == JobStatus.RUNNING:
            _fail(f"Задача {job.id} уже идёт", EXIT_ARGS)
        stage = store.first_unfinished_stage(job)
        if stage is None:
            console.print(f"Задача уже готова: {job.job_dir / 'clips'}")
            return
        console.print(f"Продолжаю задачу {job.id} с этапа «{LABELS[stage].lower()}»")
        job = _drive(store, settings, adapters, job, console, interactive=False)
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
    from reelsclipper.stages.prepare import captions_path, load_asset, load_captions

    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        job = resolve_job(store, job_ref)
        if hook is None and text is None and tags is None:
            if not captions_path(job).exists():
                _fail(f"Сначала подготовь задачу: reelsclipper stage prepare {job.id}", EXIT_ARGS)
            entry = load_captions(job).get(index)
            if entry is None:
                _fail(f"Клипа {index} нет в задаче {job.id}", EXIT_ARGS)
            console.print(_fmt_entry(entry, load_asset(job, index)))
            return
        try:
            new_entry = services.update_caption(
                store,
                job,
                index,
                hook=hook,
                text=text,
                tags=tags.split(",") if tags is not None else None,
            )
        except ServiceError as exc:
            _fail(exc.message, exc.code)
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
    checks = services.doctor_checks(settings, make_adapters(settings))
    for check in checks:
        typer.echo(f"[{check.mark}] {check.text}")
    raise typer.Exit(EXIT_STAGE if any(c.status == "fail" for c in checks) else EXIT_OK)


# --- Instagram: аккаунт, очередь, публикация (фича 002, contracts/cli.md) --------------

ig_app = typer.Typer(help="Аккаунт Instagram для публикации.", no_args_is_help=True)
queue_app = typer.Typer(help="Очередь публикаций Reels.", invoke_without_command=True)
app.add_typer(ig_app, name="ig")
app.add_typer(queue_app, name="queue")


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
    ig_user_id: str | None = typer.Option(
        None, "--ig-user-id", help="ID аккаунта Instagram (для ключа EAA… через Facebook Login)."
    ),
) -> None:
    """Подключить профессиональный аккаунт Instagram по долгоживущему токену."""
    settings = _settings()
    if token is None:
        token = typer.prompt("Токен Instagram", hide_input=True)
    try:
        account, resumed = services.ig_login(
            settings, token or "", make_instagram, _now(), ig_user_id
        )
    except ServiceError as exc:
        _fail(exc.message, exc.code)
    typer.echo(
        f"Подключён @{account.username} ({TYPE_LABELS[account.account_type.value]}), "
        f"доступ {_access_until(account, settings)}"
    )
    if resumed:
        typer.echo(f"Очередь снята с паузы: {resumed} публикаций.")
    _scheduler_hint(settings)


@ig_app.command("status")
def ig_status() -> None:
    """Аккаунт, срок доступа и суточная квота. Код 5, если публиковать нельзя."""
    settings = _settings()
    account = services.get_account(settings)
    if account is not None:
        typer.echo(f"Аккаунт: @{account.username} ({TYPE_LABELS[account.account_type.value]})")
        typer.echo(f"Доступ: {_access_until(account, settings)}")
    try:
        _, used, total = services.ig_check(settings, make_instagram, _now())
    except ServiceError as exc:
        _fail(exc.message, exc.code)
    typer.echo("Публикация: разрешена")
    typer.echo(f"Квота за сутки: {used} из {total}")


@ig_app.command("logout")
def ig_logout() -> None:
    """Удалить токен и поставить очередь на паузу."""
    paused = services.ig_logout(_settings())
    typer.echo("Токен удалён." + (f" Очередь на паузе: {paused} публикаций." if paused else ""))


def _short(text: str, limit: int = 32) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _print_plan(settings: Settings, store: Store, pubs: list[Publication]) -> None:
    typer.echo(f"{'№':<4}{'Когда (местное)':<20}{'Задача':<23}{'Клип':<6}{'Статус':<12}Описание")
    for row in services.plan_rows(store, pubs):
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
        pubs = services.list_plan(store, show_all)
        if as_json:
            payload = [
                r["pub"].model_dump(mode="json") | {"hook": r["hook"]}
                for r in services.plan_rows(store, pubs)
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
            added = services.queue_add(store, settings, job, _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
        if not added:
            typer.echo("Задача уже в очереди.")
            return
        _print_plan(settings, store, added)
    _scheduler_hint(settings)


@queue_app.command("move")
def queue_move(
    pub_id: int = typer.Argument(..., metavar="PUB", help="Номер из queue list."),
    when: list[str] = typer.Argument(..., metavar="ДАТА ВРЕМЯ", help="01.12 18:00 или +2d."),
) -> None:
    """Перенести публикацию на другое время."""
    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            pub = services.queue_move(store, settings, pub_id, " ".join(when), _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo(f"Публикация {pub.id} перенесена на {_local(settings, pub.slot_at)}")


@queue_app.command("remove")
def queue_remove(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Снять публикацию с очереди."""
    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            pub = services.queue_remove(store, pub_id)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo(f"Публикация {pub.id} снята с очереди. Вернуть: reelsclipper queue restore {pub.id}")


@queue_app.command("restore")
def queue_restore(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Вернуть снятую публикацию в конец плана."""
    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            pub = services.queue_restore(store, settings, pub_id, _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo(f"Публикация {pub.id} вернулась в очередь на {_local(settings, pub.slot_at)}")


@queue_app.command("retry")
def queue_retry(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Повторить упавшую публикацию при следующем проходе."""
    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            pub = services.queue_retry(store, pub_id, _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo(f"Публикация {pub.id} снова в очереди на {_local(settings, pub.slot_at)}")


@queue_app.command("now")
def queue_now(pub_id: int = typer.Argument(..., metavar="PUB")) -> None:
    """Опубликовать сразу, не дожидаясь слота; остальной план не сдвигается."""
    settings = _settings()
    with Store(settings.db_path) as store:
        now = _now()
        try:
            pub = services.prepare_publish_now(store, pub_id, now)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
        log = JobLog(settings.data_dir, name=PUBLISH_LOG)
        try:
            with publish_lock(settings.publish_lock) as locked:
                if not locked:
                    _fail("Идёт другой проход публикации, повтори через минуту.", EXIT_STAGE)
                result = _publisher(store, settings, log).run(now, only=pub.id)
                # Временный сбой (например, 503 при загрузке): повторяем здесь же, не
                # дожидаясь автопубликации, которая может быть выключена.
                for _ in range(NOW_RETRIES):
                    pub = store.get_publication(pub.id)
                    retry_at = pub.next_attempt_at
                    if pub.status not in INFLIGHT_NOW or retry_at is None:
                        break
                    wait = (retry_at - _now()).total_seconds()
                    if wait > NOW_MAX_WAIT_S:
                        break
                    typer.echo(
                        f"Instagram временно недоступен ({pub.error}), "
                        f"повтор в {retry_at.astimezone(settings.tz):%H:%M}"
                    )
                    _sleep(max(0.0, wait))
                    result = _publisher(store, settings, log).run(
                        max(_now(), retry_at), only=pub.id
                    )
        finally:
            log.close()
        pub = store.get_publication(pub.id)
    if pub.status == PublicationStatus.PUBLISHED:
        typer.echo(f"Опубликовано: {pub.permalink or pub.media_id}")
        return
    if result.paused:
        _fail(PAUSE_TEXT, EXIT_PUBLISH)
    _fail(f"Не опубликовано: {pub.error or QUEUE_LABELS[pub.status.value]}", EXIT_STAGE)


NOW_RETRIES = 2  # после первой попытки, паузы 1 и 5 мин (core.publish_state.RETRY_DELAYS)
NOW_MAX_WAIT_S = 6 * 60
INFLIGHT_NOW = (
    PublicationStatus.QUEUED,
    PublicationStatus.UPLOADING,
    PublicationStatus.PROCESSING,
    PublicationStatus.PUBLISHING,
)


def _sleep(seconds: float) -> None:
    """Пауза между повторами «опубликовать сейчас»; тесты подменяют её."""
    time.sleep(seconds)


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


def _scheduler_plan(settings: Settings) -> osscheduler.Plan:
    return services.scheduler_plan(settings)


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
    try:
        plan = services.scheduler_install(settings)
    except ServiceError as exc:
        _fail(exc.message, exc.code)
    typer.echo(f"Автозапуск установлен ({KIND_LABELS[plan.kind]}): каждые 5 минут из {Path.cwd()}")


@scheduler_app.command("uninstall")
def scheduler_uninstall() -> None:
    """Убрать автозапуск. Очередь остаётся, публиковать можно вручную."""
    services.scheduler_uninstall(_settings())
    typer.echo("Автозапуск убран.")


@scheduler_app.command("status")
def scheduler_status() -> None:
    """Установлен ли автозапуск, когда был последний проход, ближайшая публикация."""
    settings = _settings()
    state = services.scheduler_state(settings)
    on = state.installed
    typer.echo(f"Автозапуск: {'установлен' if on else 'не установлен'} ({KIND_LABELS[state.kind]})")
    last = state.last_pass
    typer.echo(f"Последний проход: {_local(settings, last) if last else 'ещё не было'}")
    nearest = state.next_publication
    if nearest is None:
        typer.echo("Ближайшая публикация: очередь пуста")
    else:
        typer.echo(
            f"Ближайшая публикация: {_local(settings, nearest.slot_at)} "
            f"(№ {nearest.id}, клип {nearest.clip_index})"
        )
    if not on:
        raise typer.Exit(EXIT_STAGE)


# --- приложение для ПК (фича 003, contracts/cli.md) -------------------------------------

app_app = typer.Typer(help="Приложение ReelsClipper.app для macOS.", no_args_is_help=True)
app.add_typer(app_app, name="app")


@app.command()
def gui(
    browser: bool = typer.Option(False, "--browser", help="Открыть в браузере вместо окна."),
    demo: bool = typer.Option(False, "--demo", help="Демо-данные (только с --browser)."),
    port: int | None = typer.Option(None, "--port", help="Порт для --browser."),
    no_open: bool = typer.Option(False, "--no-open", help="Не открывать браузер (тесты)."),
) -> None:
    """Открыть окно приложения."""
    from reelsclipper.gui.app import GuiUnavailable, run_browser, run_window

    if demo and not browser:
        _fail("--demo работает только с --browser", EXIT_ARGS)
    if browser:
        raise typer.Exit(run_browser(port=port, demo=demo, open_browser=not no_open))
    try:
        raise typer.Exit(run_window(_settings()))
    except GuiUnavailable as exc:
        _fail(
            f"Окно не открыть ({exc}). Открой интерфейс в браузере: reelsclipper gui --browser",
            EXIT_ARGS,
        )


@app_app.command("install")
def app_install(
    dest: Path | None = typer.Option(None, "--dest", help="Папка, по умолчанию ~/Applications."),
) -> None:
    """Положить ReelsClipper.app в «Программы»: он запускает код этого проекта."""
    from reelsclipper.gui import bundle

    if sys.platform != "darwin":
        _fail("Приложение .app есть только для macOS. Запуск окна: reelsclipper gui", EXIT_ARGS)
    try:
        path = bundle.install(project_dir=Path.cwd(), dest=dest)
    except bundle.BundleError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo("Готовлю быстрый первый запуск…")
    bundle.warm_up(Path.cwd())
    typer.echo(f"Готово: {path}")
    typer.echo("Открой из Spotlight: ReelsClipper")


@app_app.command("uninstall")
def app_uninstall(
    dest: Path | None = typer.Option(None, "--dest", help="Папка, по умолчанию ~/Applications."),
) -> None:
    """Удалить ReelsClipper.app. Задачи, очередь и настройки остаются."""
    from reelsclipper.gui import bundle

    removed = bundle.uninstall(dest=dest)
    typer.echo(f"Удалено: {removed}" if removed else "Приложение не установлено.")
