"""Командная строка ``reelsclipper`` (contracts/cli.md)."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from reelsclipper import __version__, accounts, osscheduler, services, templates, uploads
from reelsclipper.adapters.downloader import source_key
from reelsclipper.config import Settings, load_settings
from reelsclipper.core.schedule import ScheduleError, parse_when
from reelsclipper.core.selection import SelectionError, parse_selection
from reelsclipper.errors import IgAuthError, SourceRejected, fmt_duration
from reelsclipper.joblog import JobLog
from reelsclipper.models import (
    STAGES,
    CandidateList,
    CaptionEntry,
    ContentType,
    IgAccount,
    Job,
    JobKind,
    JobMode,
    JobStatus,
    PostKind,
    Publication,
    PublicationStatus,
    PublishAsset,
    Stage,
    StageStatus,
    TextSource,
    job_settings,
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
from reelsclipper.secrets import mask
from reelsclipper.services import KIND_LABELS, QUEUE_LABELS, TYPE_LABELS, ServiceError
from reelsclipper.stages import Adapters, AwaitingSelection, read_json
from reelsclipper.stages.download import check_probe
from reelsclipper.store import Store, StoreError

app = typer.Typer(
    name="reelsclipper",
    help="Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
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
        read_json(job.job_dir / "candidates.json"),
        context={"settings": job_settings(settings, job)},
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
    template: str | None = typer.Option(
        None, "--template", help="Шаблон публикаций (id или имя), по умолчанию основной."
    ),
    content: str = typer.Option(
        "other", "--content", help="Что нарезается: film (обложка из постера) или other."
    ),
) -> None:
    """Создать задачу и пройти все этапы: от ссылки до готовых клипов."""
    if content not in ("film", "other"):
        _fail("--content: film или other", EXIT_ARGS)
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
            template_id = None
            if template is not None:
                try:
                    templates.ensure_templates(store, settings)
                    template_id = templates.get(store, template).id
                except templates.TemplatesError as exc:
                    _fail(exc.message, EXIT_ARGS)
            job = store.create_job(
                url,
                settings.jobs_dir,
                mode,
                source_key=key,
                template_id=template_id,
                content_type=content,
            )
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
            if job.kind == JobKind.UPLOAD:
                _after_upload(store, settings, job)  # публикация могла не успеть
            return
        console.print(f"Продолжаю задачу {job.id} с этапа «{LABELS[stage].lower()}»")
        job = _drive(store, settings, adapters, job, console, interactive=False)
        _finish(console, job, started)
        if job.kind == JobKind.UPLOAD:
            _after_upload(store, settings, job)


@app.command(name="upload")
def upload_cmd(
    file: Path | None = typer.Argument(None, metavar="ФАЙЛ", help="Готовый ролик с этого ПК."),
    subtitles: bool = typer.Option(False, "--subtitles", help="Крупные субтитры (речь локально)."),
    hook: bool = typer.Option(False, "--hook", help="Заголовок по формуле шаблона."),
    film: bool = typer.Option(False, "--film", help="Контент «Фильм»: обложка из постера."),
    account_ref: str | None = typer.Option(
        None, "--account", help="@имя или номер аккаунта; описание по его основному шаблону."
    ),
    template: str | None = typer.Option(None, "--template", help="Шаблон (id или имя)."),
    publish_now: bool = typer.Option(False, "--publish-now", help="Опубликовать сразу."),
    at: str | None = typer.Option(None, "--at", help="Точное время: «02.12.2026 19:00»."),
    queue: bool = typer.Option(False, "--queue", help="Поставить в план по слотам."),
    job_ref: str | None = typer.Option(None, "--job", hidden=True, help="Продолжить задачу."),
) -> None:
    """Свой готовый ролик: задача с одним Reel 9:16 и публикация по выбору."""
    if sum((publish_now, at is not None, queue)) > 1:
        _fail("Выбери одно: --publish-now, --at или --queue", EXIT_ARGS)
    if (file is None) == (job_ref is None):
        _fail("Укажи файл ролика", EXIT_ARGS)
    settings = _settings()
    adapters = make_adapters(settings)
    if adapters.ffmpeg is not None and not adapters.ffmpeg.available():
        _fail("Не найден ffmpeg. Установи его и проверь окружение: reelsclipper doctor", 1)
    console = Console(highlight=False, soft_wrap=True)
    started = time.monotonic()
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        if job_ref is not None:
            job = resolve_job(store, job_ref)
            if job.kind != JobKind.UPLOAD:
                _fail(f"Задача {job.id} не свой ролик", EXIT_ARGS)
        else:
            assert file is not None
            job = _new_upload(
                store,
                settings,
                adapters,
                file,
                subtitles=subtitles,
                hook=hook,
                film=film,
                account_ref=account_ref,
                template=template,
                publish="now" if publish_now else "at" if at else "queue" if queue else "none",
                at=at,
            )
            for line in uploads.load_options(job).warnings:  # type: ignore[union-attr]
                console.print(f"Внимание: {line}")
        job = _drive(store, settings, adapters, job, console, interactive=False)
        _finish(console, job, started)
        _after_upload(store, settings, job)


def _after_upload(store: Store, settings: Settings, job: Job) -> None:
    """Свой ролик готов: в план, в точное время или сразу в Instagram (FR-045)."""
    try:
        pubs, now = services.publish_upload(store, settings, job, _now())
    except ServiceError as exc:
        _fail(exc.message, exc.code)
    if now and pubs:
        _publish_now(store, settings, pubs[0].id)
    elif pubs:
        _print_plan(settings, store, pubs)
        _scheduler_hint(settings)


def _new_upload(
    store: Store,
    settings: Settings,
    adapters: Adapters,
    file: Path,
    *,
    subtitles: bool,
    hook: bool,
    film: bool,
    account_ref: str | None,
    template: str | None,
    publish: uploads.Publish,
    at: str | None,
) -> Job:
    """Проверка файла до обработки (FR-041), затем задача ``kind=upload``."""
    account = _account_ref(settings, account_ref) if account_ref else None
    when = None
    if at is not None:
        try:
            when = services.check_upload_time(settings, at, _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    template_id = None
    if template is not None:
        try:
            templates.ensure_templates(store, settings)
            template_id = templates.get(store, template).id
        except templates.TemplatesError as exc:
            _fail(exc.message, EXIT_ARGS)
    uploads.cleanup(settings)
    try:
        up = uploads.receive_file(settings, adapters.ffmpeg, file.expanduser())
        return uploads.create_job(
            store,
            settings,
            up.upload_id,
            subtitles=subtitles,
            hook=hook,
            content_type=ContentType.FILM if film else ContentType.OTHER,
            account_id=account.id if account else None,
            template_id=template_id,
            publish=publish,
            at=when,
        )
    except uploads.UploadError as exc:
        _fail(exc.message, exc.code)


@app.command(name="delete")
def delete_cmd(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Не спрашивать подтверждение."),
) -> None:
    """Удалить задачу: остановить её работу, снять Reels с плана, стереть папку."""
    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        try:
            job = resolve_job(store, job_ref)
            if not yes and not typer.confirm(f"Удалить задачу {job.id} и её папку?"):
                raise typer.Exit(EXIT_ARGS)
            res = services.delete_job(store, settings, job)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    kept = res["published_kept"]
    tail = f" Выложенные Reels ({kept}) остаются в Instagram." if kept else ""
    console.print(f"Задача {res['deleted']} удалена.{tail}")


@app.command(name="metadata")
def metadata_cmd(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    clip: int = typer.Argument(..., metavar="N", help="Номер клипа."),
    as_json: bool = typer.Option(False, "--json", help="Вывести JSON."),
) -> None:
    """Какие метаданные клипа изменились по сравнению с исходным роликом."""
    from reelsclipper import metadata_view
    from reelsclipper.adapters.ffmpeg import FFmpeg

    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
    try:
        res = metadata_view.changes(job, clip, FFmpeg().probe)
    except metadata_view.MetadataViewError as exc:
        _fail(exc.message, EXIT_ARGS)
    console = Console(highlight=False, soft_wrap=True)
    if as_json:
        console.print_json(json.dumps(res, ensure_ascii=False, default=str))
        return
    verdict = "чисто" if res["passed"] else "найдены исходные данные: " + ", ".join(res["leaked"])
    console.print(f"Клип {clip}: {verdict}")
    for r in res["rows"]:
        if r["state"] == "same":
            continue
        was, now = r["before"] or "—", r["after"] or "—"
        console.print(f"  {r['state_label']:<10} {r['label']}: {was} → {now}")
    for r in res["source"]:
        where = "найдено" if r["in_clip"] else "нет в клипе"
        console.print(f"  {where:<10} {r['label']}: {r['value']}")


@app.command(name="export")
def export_cmd(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    clip: int = typer.Argument(..., metavar="N", help="Номер Reel."),
    raw: bool = typer.Option(False, "--raw", help="Сырой клип без субтитров и надписей."),
    to: Path | None = typer.Option(None, "--to", help="Папка вместо «Загрузок»."),
) -> None:
    """Скачать готовый Reel (или сырой клип) в «Загрузки»."""
    from reelsclipper import exports

    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
    try:
        done = exports.export(job, clip, "raw" if raw else "reel", to)
    except exports.ExportError as exc:
        _fail(exc.message, EXIT_ARGS if exc.status in (400, 422) else EXIT_STAGE)
    typer.echo(f"Сохранено: {done.path} ({done.size_bytes / 1_048_576:.1f} МБ)")


def _clock(seconds: float) -> str:
    m, s = divmod(max(0.0, seconds), 60)
    return f"{int(m)}:{s:05.2f}"


@app.command(name="trim")
def trim_cmd(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    clip: int = typer.Argument(..., metavar="N", help="Номер Reel."),
    start: float | None = typer.Option(None, "--start", help="Начало, секунды исходника."),
    end: float | None = typer.Option(None, "--end", help="Конец, секунды исходника."),
    shift_start: float | None = typer.Option(None, "--shift-start", help="Сдвиг начала, ±секунды."),
    shift_end: float | None = typer.Option(None, "--shift-end", help="Сдвиг конца, ±секунды."),
    exact: bool = typer.Option(False, "--exact", help="Не прилипать к границе фразы."),
    reset: bool = typer.Option(False, "--reset", help="Вернуть отрезок, выбранный системой."),
) -> None:
    """Подрезать или удлинить один Reel и пересобрать только его."""
    from reelsclipper import edits

    if start is not None and shift_start is not None:
        _fail("Укажи либо --start, либо --shift-start", EXIT_ARGS)
    if end is not None and shift_end is not None:
        _fail("Укажи либо --end, либо --shift-end", EXIT_ARGS)
    moves = [start, end, shift_start, shift_end]
    if reset and any(v is not None for v in moves):
        _fail("--reset нельзя совмещать с новыми границами", EXIT_ARGS)
    if not reset and all(v is None for v in moves):
        _fail("Укажи новые границы (--start/--end, --shift-start/--shift-end) или --reset", 2)
    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        try:
            edits.ensure_ready(store, job)
            edits.ensure_unlocked(store, job, clip)
            bounds = None
            if not reset:
                cur = edits.current_segment(job, settings, clip)
                new_start = start if start is not None else cur.start_s + (shift_start or 0.0)
                new_end = end if end is not None else cur.end_s + (shift_end or 0.0)
                bounds = edits.plan(job, settings, clip, new_start, new_end, snap=not exact)
                console.print(
                    f"Reel {clip}: {_clock(bounds.start_s)}–{_clock(bounds.end_s)}, "
                    f"длина {bounds.duration_s:.1f} с"
                )
                for w in bounds.warnings:
                    console.print(f"Внимание: {w}")
            seg = edits.apply(
                store,
                settings,
                make_adapters(settings),
                job,
                clip,
                bounds,
                snap=not exact,
                progress=console.print,
            )
        except edits.EditError as exc:
            _fail(exc.message, exc.code)
        except Exception as exc:
            first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            _fail(f"Пересборка Reel {clip} не удалась: {first}", EXIT_STAGE)
    label = "Отрезок системы возвращён" if reset else "Готово"
    console.print(
        f"{label}: Reel {clip} {_clock(seg.start_s)}–{_clock(seg.end_s)}, {seg.duration_s:.1f} с"
    )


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
        f"Хук: {entry.hook or 'без заголовка'}",
        f"Описание: {entry.text}",
        f"Свои хэштеги: {' '.join('#' + t for t in entry.hashtags) if entry.own_tags else '—'}",
        f"Публиковать: {'да' if entry.publish else 'нет'}",
        "Обложка: "
        + ("момент шаблона" if entry.cover_at_s is None else f"{entry.cover_at_s:.1f} с"),
    ]
    if asset is not None:
        lines.append(
            f"Reel: {asset.file}" + (" (стоп-кадр обложки в начале)" if asset.has_still else "")
        )
    return "\n".join(lines)


@app.command()
def caption(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    index: int = typer.Argument(..., metavar="N", help="Номер клипа."),
    hook: str | None = typer.Option(None, "--hook", help="Заголовок на обложке, до 6 слов."),
    text: str | None = typer.Option(None, "--text", help="Описание без хэштегов."),
    tags: str | None = typer.Option(None, "--tags", help="Хэштеги через запятую, без #."),
    publish: bool | None = typer.Option(
        None, "--publish/--no-publish", help="Отметка «Публиковать»: попадёт ли Reel в очередь."
    ),
    cover_at: float | None = typer.Option(
        None, "--cover-at", help="Свой момент обложки, секунды клипа."
    ),
    cover_option: int | None = typer.Option(
        None, "--cover-option", help="Вариант обложки (0 = момент шаблона, 1–3 подобранные)."
    ),
) -> None:
    """Показать или поправить хук, описание и хэштеги клипа перед публикацией.

    Пустой ``--hook ""`` убирает заголовок с обложки.
    """
    from reelsclipper.stages.prepare import captions_path, load_asset, load_captions

    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        job = resolve_job(store, job_ref)
        cover = cover_at is not None or cover_option is not None
        if hook is None and text is None and tags is None and publish is None and not cover:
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
                publish=publish,
            )
            if cover:
                new_entry = services.set_cover(
                    store, job, index, option=cover_option, at_s=cover_at
                )
        except ServiceError as exc:
            _fail(exc.message, exc.code)
        if hook is None and text is None and tags is None and not cover:
            console.print(
                f"Reel {index}: {'публикуется' if new_entry.publish else 'не публикуется'}"
            )
            return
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
tg_app = typer.Typer(help="Кросспостинг в Telegram-канал.", no_args_is_help=True)
tg_notify_app = typer.Typer(
    help="Уведомления владельцу в личный чат Telegram.", no_args_is_help=True
)
tg_app.add_typer(tg_notify_app, name="notify")
app.add_typer(tg_app, name="tg")
yt_app = typer.Typer(help="Публикация Shorts на YouTube.", no_args_is_help=True)
app.add_typer(yt_app, name="yt")
tt_app = typer.Typer(help="Публикация Reels в TikTok.", no_args_is_help=True)
app.add_typer(tt_app, name="tt")
hashtags_app = typer.Typer(help="Хештеги: рейтинг из каналов и поиск.", no_args_is_help=True)
app.add_typer(hashtags_app, name="hashtags")
warmup_app = typer.Typer(
    help="Прогрев аккаунта: плавный рост числа Reels в сутки.", no_args_is_help=True
)
app.add_typer(warmup_app, name="warmup")
dm_app = typer.Typer(help="Автоответ в Директе (Instagram Messaging API).", no_args_is_help=True)
app.add_typer(dm_app, name="dm")
chat_app = typer.Typer(help="Чат-помощник на локальной модели.", no_args_is_help=True)
app.add_typer(chat_app, name="chat")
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
    def factory(account: IgAccount | None) -> Any:
        account = account or store.get_account()
        token = services.account_token(settings, account)
        if not token:
            raise IgAuthError("токен Instagram не найден", 190)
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
        ffmpeg=make_adapters(settings).ffmpeg,
        cut=lambda src, dest, seconds: make_adapters(settings).ffmpeg.cut_head(src, dest, seconds),
        tg_compress=lambda src, dest, secs, size: make_adapters(settings).ffmpeg.compress_to_size(
            src, dest, secs, size
        ),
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


def _account_ref(settings: Settings, ref: str | None) -> IgAccount | None:
    """Аккаунт по ``@имя`` или номеру; без ``ref`` основной. Нет такого: код 2."""
    if ref is None:
        return services.get_account(settings)
    if not settings.db_path.exists():
        _fail(f"Нет аккаунта {ref}: reelsclipper ig accounts", EXIT_ARGS)
    with Store(settings.db_path) as store:
        try:
            return accounts.resolve(store, ref)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    return None


@ig_app.command("status")
def ig_status(
    ref: str | None = typer.Argument(None, metavar="[@имя|id]", help="Без него основной."),
) -> None:
    """Аккаунт, срок доступа и суточная квота. Код 5, если публиковать нельзя."""
    settings = _settings()
    account = _account_ref(settings, ref)
    if account is not None:
        typer.echo(f"Аккаунт: @{account.username} ({TYPE_LABELS[account.account_type.value]})")
        typer.echo(f"Доступ: {_access_until(account, settings)}")
    try:
        _, used, total = services.ig_check(
            settings, make_instagram, _now(), account.id if account else None
        )
    except ServiceError as exc:
        _fail(exc.message, exc.code)
    typer.echo("Публикация: разрешена")
    typer.echo(f"Квота за сутки: {used} из {total}")


@ig_app.command("accounts")
def ig_accounts(as_json: bool = typer.Option(False, "--json", help="Машинный вывод.")) -> None:
    """Подключённые аккаунты: номер, @имя, статус, доступ до, основной, Reels в плане."""
    settings = _settings()
    if not settings.db_path.exists():
        data: dict[str, Any] = {"accounts": [], "default_id": None}
    else:
        with Store(settings.db_path) as store:
            data = accounts.list_view(store, settings, _now())
    if as_json:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return
    if not data["accounts"]:
        typer.echo("Аккаунтов нет: reelsclipper ig login")
        return
    typer.echo(f"{'№':<4}{'Аккаунт':<24}{'Статус':<14}{'Доступ до':<13}{'В плане':<9}")
    for a in data["accounts"]:
        status = {"active": "активен", "expired": "истёк", "revoked": "отозван"}[a["status"]]
        typer.echo(
            f"{a['id']:<4}{'@' + a['username']:<24}{status:<14}{a['access_until']:<13}"
            f"{a['queued']:<9}{'основной' if a['is_default'] else ''}".rstrip()
        )


@ig_app.command("health")
def ig_health() -> None:
    """Здоровье аккаунтов: токен, публикации за 24 часа, последняя ошибка, очередь."""
    settings = _settings()
    if not settings.db_path.exists():
        typer.echo("Аккаунтов нет: reelsclipper ig login")
        return
    with Store(settings.db_path) as store:
        data = accounts.list_view(store, settings, _now())
    if not data["accounts"]:
        typer.echo("Аккаунтов нет: reelsclipper ig login")
        return
    names = {"ok": "в порядке", "warn": "внимание", "bad": "нужно действие"}
    for a in data["accounts"]:
        hl = a["health"]
        typer.echo(f"@{a['username']}: {names[hl['level']]}")
        typer.echo(f"  токен: {hl['token']['text']}")
        typer.echo(f"  публикаций за 24 ч: {hl['quota']['used']} из {hl['quota']['total']}")
        ok = hl["last_success_at"]
        typer.echo(
            f"  последняя успешная: {ok.astimezone(settings.tz):%d.%m %H:%M}"
            if ok
            else "  последняя успешная: ещё не было"
        )
        err = hl["last_error"]
        typer.echo(f"  последняя ошибка: {err['text']}" if err else "  последняя ошибка: нет")
        typer.echo(f"  в очереди: {hl['queued']}")


@ig_app.command("default")
def ig_default(ref: str = typer.Argument(..., metavar="@имя|id")) -> None:
    """Сделать аккаунт основным: в него идут новые Reels без выбранного аккаунта."""
    settings = _settings()
    account = _account_ref(settings, ref)
    assert account is not None and account.id is not None
    with Store(settings.db_path) as store:
        account = accounts.set_default(store, account.id)
    typer.echo(f"Основной аккаунт: @{account.username}")


@ig_app.command("stories")
def ig_stories(
    ref: str = typer.Argument(..., metavar="@имя|id"),
    state: str = typer.Argument(..., metavar="on|off"),
) -> None:
    """Автосторис аккаунта: к каждому новому Reel выходит сторис с тем же роликом."""
    if state not in ("on", "off"):
        typer.echo("Укажи on или off")
        raise typer.Exit(EXIT_ARGS)
    settings = _settings()
    account = _account_ref(settings, ref)
    assert account is not None and account.id is not None
    with Store(settings.db_path) as store:
        accounts.set_stories(store, account.id, state == "on")
    typer.echo(f"Автосторис @{account.username}: {'включены' if state == 'on' else 'выключены'}")


def _write_private(path: Any, text: str) -> None:
    """Файл с секретами создаётся сразу с правами 0600 (не читается другими даже мгновение)."""
    import os

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)


def _yt_client(settings: Settings, account: Any) -> Any:
    from reelsclipper import youtube
    from reelsclipper.adapters.youtube import YouTubeError

    try:
        return youtube.make_client(settings, account)
    except YouTubeError as exc:
        _fail(str(exc), EXIT_ARGS)


@yt_app.command("login")
def yt_login(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
    privacy: str = typer.Option("public", "--privacy", help="public, unlisted или private."),
    keys: bool = typer.Option(False, "--keys", help="Ввести ключи приложения Google заново."),
    remove: bool = typer.Option(False, "--remove", help="Удалить ключи приложения Google."),
) -> None:
    """Вход в YouTube: канал в браузере привязывается к аккаунту Instagram.

    Ключи приложения Google спрашиваются один раз и хранятся в системном хранилище; вход в
    браузере у каждого аккаунта свой (канал аккаунта = канал, выбранный при входе).
    """
    from reelsclipper.adapters.youtube import (
        PRIVACIES,
        Credentials,
        YouTubeClient,
        YouTubeError,
        login,
    )
    from reelsclipper.secrets import (
        delete_yt_credentials,
        get_yt_credentials,
        set_yt_account_token,
        set_yt_credentials,
    )

    if remove:
        delete_yt_credentials()
        typer.echo("Ключи приложения Google удалены (токены каналов остаются: yt unlink).")
        return
    if privacy not in PRIVACIES:
        _fail(f"Приватность: {', '.join(PRIVACIES)}", EXIT_ARGS)
    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None or account.id is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    saved = get_yt_credentials(settings)
    if saved and not keys:
        client_id, client_secret = saved[0], saved[1]
    else:
        client_id = typer.prompt(
            "client_id приложения Google", default=saved[0] if saved else None
        ).strip()
        client_secret = typer.prompt(
            "client_secret",
            hide_input=True,
            default=saved[1] if saved else None,
            show_default=False,
        ).strip()
    typer.echo(f"Открываю браузер: войди в Google и выбери канал для @{account.username}.")
    try:
        token = login(Credentials(client_id, client_secret))
        with YouTubeClient(Credentials(client_id, client_secret, token)) as client:
            channel = client.channel()
    except YouTubeError as exc:
        _fail(str(exc), EXIT_ARGS)
    stored = set_yt_credentials(client_id, client_secret, saved[2] if saved else None)
    stored = set_yt_account_token(account.ig_user_id, token) and stored
    if not stored:
        from reelsclipper import envfile

        path = envfile.env_path()
        prior = path.read_text(encoding="utf-8") if path.exists() else ""
        kept = [ln for ln in prior.splitlines() if not ln.startswith("REELSCLIPPER_YT_")]
        lines = [
            f"REELSCLIPPER_YT_CLIENT_ID={client_id}",
            f"REELSCLIPPER_YT_CLIENT_SECRET={client_secret}",
            f"REELSCLIPPER_YT_REFRESH_TOKEN={token}",
        ]
        _write_private(path, "\n".join([*kept, *lines]) + "\n")
        typer.echo(
            f"Системного хранилища нет: ключи записаны в {path} (права 0600). Без хранилища "
            "поддерживается один канал на все аккаунты."
        )
    with Store(settings.db_path) as store:
        store.set_account_youtube(account.id, channel.channel_id, channel.title, None, privacy)
    typer.echo(f"Канал «{channel.title}» привязан к @{account.username}.")


@yt_app.command("status")
def yt_status() -> None:
    """Привязки аккаунтов и загрузки за сутки."""
    from reelsclipper.health import YT_DAILY_LIMIT

    settings = _settings()
    if not settings.db_path.exists():
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        for a in store.list_accounts():
            note = f", проблема: {a.yt_problem}" if a.yt_problem else ""
            if a.yt_channel_id:
                typer.echo(f"@{a.username}: {a.yt_channel_title} ({a.yt_privacy}){note}")
            else:
                typer.echo(f"@{a.username}: канал не привязан")
        used = store.count_yt_sent_since(datetime.now(UTC) - timedelta(hours=24))
    typer.echo(f"Загрузок за сутки: {used} из {YT_DAILY_LIMIT}")


@yt_app.command("test")
def yt_test(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Проверка доступа без загрузки: запрос канала аккаунта."""
    from reelsclipper.adapters.youtube import YouTubeError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    client = _yt_client(settings, account)
    try:
        with client:
            channel = client.channel()
    except YouTubeError as exc:
        _fail(str(exc), EXIT_PUBLISH)
    typer.echo(f"Доступ жив, канал «{channel.title}».")


@yt_app.command("unlink")
def yt_unlink(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Отвязать канал и удалить его токен."""
    from reelsclipper import youtube

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        had = youtube.unlink(store, account)
    typer.echo("Канал отвязан." if had else "У аккаунта не было канала.")


@yt_app.command("privacy")
def yt_privacy(
    value: str = typer.Argument(..., metavar="public|unlisted|private"),
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Приватность новых Shorts аккаунта."""
    from reelsclipper import youtube
    from reelsclipper.adapters.youtube import YouTubeError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    try:
        with Store(settings.db_path) as store:
            youtube.set_privacy(store, account, value)
    except YouTubeError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(f"Новые Shorts @{account.username}: {value}.")


@yt_app.command("send")
def yt_send(
    pub_id: int = typer.Argument(..., metavar="ПУБЛИКАЦИЯ", help="Номер из reelsclipper queue."),
    again: bool = typer.Option(False, "--again", help="Отправить ещё раз, даже если уже ушло."),
) -> None:
    """Отправить опубликованный Reel на канал аккаунта (после сбоя или вручную)."""
    from reelsclipper import youtube
    from reelsclipper.adapters.youtube import YouTubeError
    from reelsclipper.models import YtStatus

    settings = _settings()
    if not settings.db_path.exists():
        _fail("Нет публикации: reelsclipper queue", EXIT_ARGS)
    log = JobLog(settings.data_dir, name=PUBLISH_LOG)
    try:
        with Store(settings.db_path) as store:
            with publish_lock(settings.publish_lock) as locked:
                if not locked:
                    _fail("Идёт другой проход публикации, повтори через минуту.", EXIT_STAGE)
                try:
                    youtube.prepare_send(store, pub_id, again=again)
                except YouTubeError as exc:
                    _fail(str(exc), EXIT_ARGS)
                _publisher(store, settings, log).run_youtube(_now(), only=pub_id)
            post = store.get_yt_post(pub_id)
    finally:
        log.close()
    if post is None or post.status != YtStatus.SENT:
        _fail(f"Не отправлено: {post.error if post else 'нет данных'}", EXIT_PUBLISH)
    typer.echo(f"Short отправлен: https://youtube.com/shorts/{post.video_id}")


def _tt_client(settings: Settings, account: Any) -> Any:
    from reelsclipper import tiktok
    from reelsclipper.adapters.tiktok import TikTokError

    try:
        return tiktok.make_client(settings, account)
    except TikTokError as exc:
        _fail(str(exc), EXIT_ARGS)


@tt_app.command("login")
def tt_login(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
    mode: str = typer.Option("draft", "--mode", help="draft (черновик) или direct (прямая)."),
    privacy: str = typer.Option("SELF_ONLY", "--privacy", help="Приватность прямой публикации."),
    keys: bool = typer.Option(False, "--keys", help="Ввести ключи приложения заново."),
    remove: bool = typer.Option(False, "--remove", help="Удалить ключи приложения TikTok."),
) -> None:
    """Вход в TikTok: аккаунт в браузере привязывается к аккаунту Instagram.

    Ключи приложения (client_key и client_secret с developers.tiktok.com) спрашиваются один раз
    и хранятся в Связке ключей. В приложении TikTok должен быть внесён redirect URI
    http://127.0.0.1:8421/callback/ (порт REELSCLIPPER_TT_PORT).
    """
    from reelsclipper.adapters.tiktok import (
        MODES,
        PRIVACIES,
        Credentials,
        TikTokClient,
        TikTokError,
        login,
    )
    from reelsclipper.secrets import (
        can_store,
        delete_tt_credentials,
        get_tt_credentials,
        set_tt_account_token,
        set_tt_credentials,
    )

    if remove:
        delete_tt_credentials()
        typer.echo("Ключи приложения TikTok удалены (токены аккаунтов остаются: tt unlink).")
        return
    if mode not in MODES:
        _fail(f"Режим: {', '.join(MODES)}", EXIT_ARGS)
    if privacy not in PRIVACIES:
        _fail(f"Приватность: {', '.join(PRIVACIES)}", EXIT_ARGS)
    if not can_store():
        _fail("Для TikTok нужна Связка ключей (Keychain).", EXIT_ARGS)
    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None or account.id is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    saved = get_tt_credentials(settings)
    if saved and not keys:
        key, secret = saved[0], saved[1]
    else:
        key = typer.prompt(
            "client_key приложения TikTok", default=saved[0] if saved else None
        ).strip()
        secret = typer.prompt(
            "client_secret",
            hide_input=True,
            default=saved[1] if saved else None,
            show_default=False,
        ).strip()
    typer.echo(
        f"Открываю браузер: войди в TikTok для @{account.username}. "
        f"Адрес возврата должен быть внесён в приложение: {tiktok_redirect(settings)}"
    )
    try:
        done = login(Credentials(key, secret), mode=mode, port=settings.tt_port)
        saved_refresh: list[str] = []
        with TikTokClient(
            Credentials(key, secret, done.refresh_token), on_refresh=saved_refresh.append
        ) as client:
            open_id, name = client.profile()
    except TikTokError as exc:
        _fail(str(exc), EXIT_ARGS)
    token = saved_refresh[-1] if saved_refresh else done.refresh_token
    if not (set_tt_credentials(key, secret) and set_tt_account_token(account.ig_user_id, token)):
        _fail("Не удалось записать ключи в Связку ключей.", EXIT_ARGS)
    with Store(settings.db_path) as store:
        store.set_account_tiktok(account.id, open_id, name, None, mode, privacy)
    note = (
        "Файл придёт в приложение TikTok: опубликуй его там."
        if mode == "draft"
        else ("Пока приложение TikTok не прошло аудит, посты будут только приватными.")
    )
    typer.echo(f"TikTok «{name}» привязан к @{account.username} (режим {mode}). {note}")


def tiktok_redirect(settings: Settings) -> str:
    from reelsclipper.adapters.tiktok import redirect_uri

    return redirect_uri(settings.tt_port)


@tt_app.command("status")
def tt_status() -> None:
    """Привязки аккаунтов и отправки за сутки."""
    from reelsclipper.health import TT_DAILY

    settings = _settings()
    if not settings.db_path.exists():
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        for a in store.list_accounts():
            if not a.tt_open_id:
                typer.echo(f"@{a.username}: TikTok не привязан")
                continue
            note = f", проблема: {a.tt_problem}" if a.tt_problem else ""
            used = store.count_tt_sent_since(
                a.tt_open_id, a.tt_mode, datetime.now(UTC) - timedelta(hours=24)
            )
            extra = f", {a.tt_privacy}" if a.tt_mode == "direct" else ""
            typer.echo(
                f"@{a.username}: {a.tt_display_name} (режим {a.tt_mode}{extra}), "
                f"за сутки {used} из {TT_DAILY[a.tt_mode]}{note}"
            )


@tt_app.command("test")
def tt_test(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Проверка доступа без загрузки: запрос профиля аккаунта TikTok."""
    from reelsclipper.adapters.tiktok import TikTokError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    client = _tt_client(settings, account)
    try:
        with client:
            _, name = client.profile()
    except TikTokError as exc:
        _fail(str(exc), EXIT_PUBLISH)
    typer.echo(f"Доступ жив, аккаунт «{name}».")


@tt_app.command("unlink")
def tt_unlink(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Отвязать аккаунт TikTok и удалить его токен."""
    from reelsclipper import tiktok

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        had = tiktok.unlink(store, account)
    typer.echo("TikTok отвязан." if had else "У аккаунта не было TikTok.")


@tt_app.command("mode")
def tt_mode(
    value: str = typer.Argument(..., metavar="draft|direct"),
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Режим аккаунта: черновик или прямая публикация (смена режима: повтори `tt login --mode`)."""
    from reelsclipper import tiktok
    from reelsclipper.adapters.tiktok import TikTokError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    try:
        with Store(settings.db_path) as store:
            tiktok.set_mode(store, account, value)
    except TikTokError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(
        f"Режим @{account.username}: {value}. Если вход делался в другом режиме, "
        f"повтори `reelsclipper tt login --mode {value}`."
    )


@tt_app.command("privacy")
def tt_privacy(
    value: str = typer.Argument(..., metavar="SELF_ONLY|MUTUAL_FOLLOW_FRIENDS|…"),
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Приватность прямой публикации (до аудита TikTok принимает только SELF_ONLY)."""
    from reelsclipper import tiktok
    from reelsclipper.adapters.tiktok import TikTokError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    try:
        with Store(settings.db_path) as store:
            tiktok.set_mode(store, account, None, value)
    except TikTokError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(f"Приватность прямых постов @{account.username}: {value}.")


@tt_app.command("send")
def tt_send(
    pub_id: int = typer.Argument(..., metavar="ПУБЛИКАЦИЯ", help="Номер из reelsclipper queue."),
    again: bool = typer.Option(False, "--again", help="Отправить ещё раз, даже если уже ушло."),
) -> None:
    """Отправить опубликованный Reel в TikTok аккаунта (после сбоя или вручную)."""
    from reelsclipper import tiktok
    from reelsclipper.adapters.tiktok import TikTokError
    from reelsclipper.models import TtStatus

    settings = _settings()
    if not settings.db_path.exists():
        _fail("Нет публикации: reelsclipper queue", EXIT_ARGS)
    log = JobLog(settings.data_dir, name=PUBLISH_LOG)
    try:
        with Store(settings.db_path) as store:
            with publish_lock(settings.publish_lock) as locked:
                if not locked:
                    _fail("Идёт другой проход публикации, повтори через минуту.", EXIT_STAGE)
                try:
                    tiktok.prepare_send(store, pub_id, again=again)
                except TikTokError as exc:
                    _fail(str(exc), EXIT_ARGS)
                _publisher(store, settings, log).run_tiktok(_now(), only=pub_id)
            post = store.get_tt_post(pub_id)
    finally:
        log.close()
    if post is None or post.status != TtStatus.SENT:
        _fail(f"Не отправлено: {post.error if post else 'нет данных'}", EXIT_PUBLISH)
    where = "в черновики TikTok: опубликуй в приложении" if post.mode == "draft" else "в TikTok"
    typer.echo(f"Reel отправлен {where}.")


def _tg_client(settings: Settings) -> Any:
    from reelsclipper import telegram
    from reelsclipper.adapters.telegram import TelegramError

    try:
        return telegram.make_client(settings)
    except TelegramError as exc:
        _fail(str(exc), EXIT_ARGS)


@tg_app.command("login")
def tg_login(
    remove: bool = typer.Option(False, "--remove", help="Удалить сохранённый токен."),
) -> None:
    """Токен бота от @BotFather, скрытым вводом; хранится в системном хранилище секретов."""
    from reelsclipper.adapters.telegram import TelegramClient, TelegramError
    from reelsclipper.secrets import delete_tg_token, set_tg_token

    if remove:
        delete_tg_token()
        typer.echo("Токен бота удалён.")
        return
    token = typer.prompt("Токен бота Telegram", hide_input=True).strip()
    try:
        with TelegramClient(token) as client:
            bot = client.me()
    except TelegramError as exc:
        _fail(str(exc), EXIT_ARGS)
    if set_tg_token(token):
        typer.echo(f"Бот @{bot.username} проверен, токен сохранён в системном хранилище.")
    else:
        typer.echo(
            f"Бот @{bot.username} подошёл, но системного хранилища нет: добавь токен в .env "
            "как REELSCLIPPER_TG_BOT_TOKEN"
        )


@tg_app.command("status")
def tg_status() -> None:
    """Бот и каналы аккаунтов."""
    from reelsclipper.adapters.telegram import TelegramError

    settings = _settings()
    client = _tg_client(settings)
    try:
        with client:
            bot = client.me()
    except TelegramError as exc:
        _fail(str(exc), EXIT_PUBLISH)
    typer.echo(f"Бот: @{bot.username}")
    rows = []
    if settings.db_path.exists():
        with Store(settings.db_path) as store:
            rows = store.list_accounts()
    for a in rows:
        typer.echo(f"@{a.username}: {a.tg_chat_title or 'канал не привязан'}")
    if not rows:
        typer.echo("Аккаунтов нет: reelsclipper ig login")


@tg_app.command("channels")
def tg_channels() -> None:
    """Каналы, где бота недавно сделали админом (Telegram помнит это 24 часа)."""
    from reelsclipper.adapters.telegram import TelegramError

    client = _tg_client(_settings())
    try:
        with client:
            found = client.channels()
    except TelegramError as exc:
        _fail(str(exc), EXIT_PUBLISH)
    if not found:
        typer.echo(
            "Новых каналов нет. Добавь бота админом канала и повтори, "
            "или укажи канал напрямую: reelsclipper tg link @имя_канала"
        )
        return
    for c in found:
        typer.echo(f"{c.chat_id:<16}{c.label}")


@tg_app.command("link")
def tg_link(
    channel: str = typer.Argument(..., metavar="@канал|id"),
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Привязать канал к аккаунту Instagram: его новые Reels пойдут и в канал."""
    from reelsclipper import telegram
    from reelsclipper.adapters.telegram import TelegramError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    client = _tg_client(settings)
    try:
        with client, Store(settings.db_path) as store:
            found = telegram.link(store, client, account, channel)
    except TelegramError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(
        f"@{account.username} → канал {found.label}. "
        "В канал пойдут только Reels, вышедшие после этого."
    )


@tg_app.command("unlink")
def tg_unlink(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Отвязать канал от аккаунта."""
    from reelsclipper import telegram

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        had = telegram.unlink(store, account)
    typer.echo("Канал отвязан." if had else "У аккаунта не было канала.")


@tg_app.command("send")
def tg_send(
    pub_id: int = typer.Argument(..., metavar="ПУБЛИКАЦИЯ", help="Номер из reelsclipper queue."),
    again: bool = typer.Option(False, "--again", help="Отправить ещё раз, даже если уже ушло."),
) -> None:
    """Отправить опубликованный Reel в канал аккаунта (после сбоя или вручную)."""
    from reelsclipper import telegram
    from reelsclipper.adapters.telegram import TelegramError
    from reelsclipper.models import TgStatus

    settings = _settings()
    if not settings.db_path.exists():
        _fail("Нет публикации: reelsclipper queue", EXIT_ARGS)
    log = JobLog(settings.data_dir, name=PUBLISH_LOG)
    try:
        with Store(settings.db_path) as store:
            # Замок берём до сброса статуса: идущий проход не должен получить дубль.
            with publish_lock(settings.publish_lock) as locked:
                if not locked:
                    _fail("Идёт другой проход публикации, повтори через минуту.", EXIT_STAGE)
                try:
                    telegram.prepare_send(store, pub_id, again=again)
                except TelegramError as exc:
                    _fail(str(exc), EXIT_ARGS)
                _publisher(store, settings, log).run_telegram(_now(), only=pub_id)
            post = store.get_tg_post(pub_id)
    finally:
        log.close()
    if post is None or post.status != TgStatus.SENT:
        _fail(f"Не отправлено: {post.error if post else 'нет данных'}", EXIT_PUBLISH)
    typer.echo("Отправлено в канал.")


@tg_app.command("test")
def tg_test(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Отправить тестовое сообщение в канал аккаунта."""
    from reelsclipper import telegram
    from reelsclipper.adapters.telegram import TelegramError

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    client = _tg_client(settings)
    try:
        with client:
            telegram.send_test(client, account)
    except TelegramError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(f"Тестовое сообщение отправлено в {account.tg_chat_title}.")


@tg_notify_app.command("status")
def tg_notify_status() -> None:
    """Привязан ли чат владельца и какие события включены."""
    from reelsclipper import owner_notify

    settings = _settings()
    with Store(settings.db_path) as store:
        st = owner_notify.state(store)
    typer.echo(f"Чат: {st['chat_title'] or 'не привязан (reelsclipper tg notify bind)'}")
    for ev in st["events"]:
        typer.echo(f"{'вкл ' if ev['enabled'] else 'выкл'}  {ev['id']:<15}{ev['label']}")


@tg_notify_app.command("bind")
def tg_notify_bind(
    chat: str | None = typer.Option(None, "--chat", help="id чата, если найдено несколько."),
) -> None:
    """Привязать личный чат: сначала напиши боту /start."""
    from reelsclipper import owner_notify
    from reelsclipper.adapters.telegram import TelegramError

    settings = _settings()
    client = _tg_client(settings)
    try:
        with client, Store(settings.db_path) as store:
            found = client.private_chats()
            if not found:
                _fail("Чатов нет: напиши боту /start и повтори", EXIT_ARGS)
            picked = [c for c in found if c.chat_id == chat]
            if len(picked) != 1:  # чужой /start не должен привязаться сам: id называет владелец
                lines = "\n".join(f"{c.chat_id:<14}{c.label}" for c in found)
                _fail(f"Выбери свой чат: reelsclipper tg notify bind --chat ID\n{lines}", EXIT_ARGS)
            owner_notify.bind(store, client, picked[0])
    except TelegramError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(f"Чат владельца: {picked[0].label}. Проверочное сообщение отправлено.")


@tg_notify_app.command("unbind")
def tg_notify_unbind() -> None:
    """Отвязать чат владельца: уведомления в Telegram прекращаются."""
    from reelsclipper import owner_notify

    with Store(_settings().db_path) as store:
        owner_notify.unbind(store)
    typer.echo("Чат отвязан.")


@tg_notify_app.command("test")
def tg_notify_test() -> None:
    """Отправить тестовое уведомление в чат владельца."""
    from reelsclipper import owner_notify
    from reelsclipper.adapters.telegram import TelegramError

    settings = _settings()
    client = _tg_client(settings)
    try:
        with client, Store(settings.db_path) as store:
            owner_notify.send_test(store, client)
    except TelegramError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo("Тестовое уведомление отправлено.")


@tg_notify_app.command("on")
def tg_notify_on(event: str = typer.Argument(..., metavar="СОБЫТИЕ")) -> None:
    """Включить событие (см. status)."""
    _tg_notify_toggle(event, True)


@tg_notify_app.command("off")
def tg_notify_off(event: str = typer.Argument(..., metavar="СОБЫТИЕ")) -> None:
    """Выключить событие (см. status)."""
    _tg_notify_toggle(event, False)


def _tg_notify_toggle(event: str, enabled: bool) -> None:
    from reelsclipper import owner_notify

    try:
        with Store(_settings().db_path) as store:
            owner_notify.set_event(store, event, enabled)
    except ValueError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo(f"{event}: {'включено' if enabled else 'выключено'}")


@ig_app.command("logout")
def ig_logout(
    ref: str | None = typer.Argument(
        None, metavar="[@имя|id]", help="Удалить этот аккаунт. Без него выход из основного."
    ),
    move_to: str | None = typer.Option(
        None, "--move-to", help="Перевести его Reels из плана на этот аккаунт."
    ),
    unqueue: bool = typer.Option(False, "--unqueue", help="Снять его Reels с плана."),
) -> None:
    """Без аргумента: удалить токен основного аккаунта, его Reels на паузу (как в 002).

    С аккаунтом: удалить его из приложения. Если у него Reels в плане, нужен --move-to или
    --unqueue, иначе код 4.
    """
    settings = _settings()
    if ref is None:
        if move_to or unqueue:
            _fail("--move-to и --unqueue только вместе с аккаунтом", EXIT_ARGS)
        paused = services.ig_logout(settings)
        typer.echo("Токен удалён." + (f" Очередь на паузе: {paused} публикаций." if paused else ""))
        return
    account = _account_ref(settings, ref)
    target = _account_ref(settings, move_to) if move_to else None
    assert account is not None and account.id is not None
    with Store(settings.db_path) as store:
        try:
            done = accounts.remove(
                settings,
                store,
                account.id,
                _now(),
                move_to=target.id if target else None,
                unqueue=unqueue,
            )
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    parts = [f"Аккаунт @{account.username} удалён."]
    if done["moved"] and target is not None:
        parts.append(f"Переведено на @{target.username}: {done['moved']}.")
    if done["unqueued"]:
        parts.append(f"Снято с плана: {done['unqueued']}.")
    if done["paused"]:
        parts.append(f"На паузе до нового входа: {done['paused']}.")
    typer.echo(" ".join(parts))


def _short(text: str, limit: int = 32) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _print_plan(settings: Settings, store: Store, pubs: list[Publication]) -> None:
    typer.echo(
        f"{'№':<4}{'Когда (местное)':<20}{'Задача':<23}{'Клип':<6}{'Аккаунт':<18}"
        f"{'Статус':<12}Описание"
    )
    for row in services.plan_rows(store, pubs):
        p = row["pub"]
        when = p.published_at if p.status == PublicationStatus.PUBLISHED else p.slot_at
        acc = row["account"]
        name = _short("@" + acc.username, 17) if acc else "—"
        typer.echo(
            f"{p.id:<4}{_local(settings, when):<20}{p.job_id:<23}{p.clip_index:<6}{name:<18}"
            f"{QUEUE_LABELS[p.status.value]:<12}{'точно ' if p.fixed else ''}"
            f"{_short(row['hook'])}"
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
                r["pub"].model_dump(mode="json")
                | {
                    "hook": r["hook"],
                    "account": {"id": r["account"].id, "username": r["account"].username}
                    if r["account"]
                    else None,
                }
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
    clips: str | None = typer.Option(
        None, "--clips", help="Только эти Reels: 1,3,5-6. Без флага отмеченные «Публиковать»."
    ),
    account_ref: str | None = typer.Option(
        None, "--account", help="@имя или номер аккаунта; без флага выбор из карточки Reel."
    ),
) -> None:
    """Поставить подготовленную задачу в очередь: клипы по убыванию оценки."""
    settings = _settings()
    account = _account_ref(settings, account_ref) if account_ref else None
    chosen: list[int] | None = None
    if clips is not None:
        try:
            chosen = parse_selection(clips, 99)
        except SelectionError as exc:
            _fail(str(exc), EXIT_ARGS)
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        try:
            added = services.queue_add(
                store, settings, job, _now(), chosen, account.id if account else None
            )
        except ServiceError as exc:
            _fail(exc.message, exc.code)
        if not added:
            typer.echo("Задача уже в очереди.")
            return
        _print_plan(settings, store, added)
    _scheduler_hint(settings)


@queue_app.command("also")
def queue_also(
    pub_id: int = typer.Argument(..., metavar="PUB", help="Номер из queue list."),
    ref: str = typer.Argument(..., metavar="@имя|id", help="В какой ещё аккаунт выложить клип."),
) -> None:
    """Выложить клип публикации ещё и в другой аккаунт: Reel собирается по его шаблону."""
    from reelsclipper import variants
    from reelsclipper.publisher import account_of

    settings = _settings()
    adapters = make_adapters(settings)
    if adapters.ffmpeg is not None and not adapters.ffmpeg.available():
        _fail("Не найден ffmpeg. Установи его и проверь окружение: reelsclipper doctor", 1)
    account = _account_ref(settings, ref)
    if account is None or account.id is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        try:
            pub = store.get_publication(pub_id)
        except StoreError:
            _fail(f"Нет публикации {pub_id}: reelsclipper queue list", EXIT_ARGS)
        if account_of(store)(pub.account_id) == account.id:
            _fail(f"Этот Reel уже идёт в @{account.username}", EXIT_ARGS)
        job = store.get_job(pub.job_id)
        try:
            copy = variants.copy_for_account(store, settings, job, account, [pub.clip_index])
        except variants.VariantError as exc:
            _fail(str(exc), EXIT_ARGS)
        try:
            copy = Pipeline(store, settings, adapters).run(copy, only=Stage.PREPARE)
        except PipelineError as exc:
            _fail(f"Копия {copy.id} создана, но Reel не собрался: {exc}", exc.exit_code)
        try:
            added = services.queue_add(store, settings, copy, _now(), None, account.id)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
        typer.echo(f"Клип {pub.clip_index} пойдёт и в @{account.username} (задача {copy.id}).")
        _print_plan(settings, store, added)
    _scheduler_hint(settings)


@queue_app.command("add-folder")
def queue_add_folder(
    folder: Path = typer.Argument(..., metavar="ПАПКА", help="Папка с готовыми роликами."),
    queue: bool = typer.Option(
        True, "--queue/--no-queue", help="Ставить готовые Reels в план по слотам."
    ),
    subtitles: bool = typer.Option(False, "--subtitles", help="Крупные субтитры."),
    hook: bool = typer.Option(False, "--hook", help="Заголовок по формуле шаблона."),
    film: bool = typer.Option(False, "--film", help="Контент «Фильм»."),
    account_ref: str | None = typer.Option(None, "--account", help="@имя или номер аккаунта."),
    template: str | None = typer.Option(None, "--template", help="Шаблон (id или имя)."),
) -> None:
    """Пакет «Свой ролик»: каждый видеофайл папки становится задачей, идут по одной."""
    settings = _settings()
    adapters = make_adapters(settings)
    if adapters.ffmpeg is not None and not adapters.ffmpeg.available():
        _fail("Не найден ffmpeg. Установи его и проверь окружение: reelsclipper doctor", 1)
    account = _account_ref(settings, account_ref) if account_ref else None
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        store.fail_stale_running(INTERRUPTED)
        template_id = None
        if template is not None:
            try:
                templates.ensure_templates(store, settings)
                template_id = templates.get(store, template).id
            except templates.TemplatesError as exc:
                _fail(exc.message, EXIT_ARGS)
        uploads.cleanup(settings)
        try:
            items = uploads.add_folder(
                store,
                settings,
                adapters.ffmpeg,
                folder.expanduser(),
                subtitles=subtitles,
                hook=hook,
                content_type=ContentType.FILM if film else ContentType.OTHER,
                account_id=account.id if account else None,
                template_id=template_id,
                publish="queue" if queue else "none",
            )
        except uploads.UploadError as exc:
            _fail(exc.message, exc.code)
        made = [i for i in items if i.job_id]
        for i in items:
            if i.reason:
                console.print(f"Пропущен {i.name}: {i.reason}")
        console.print(f"Задач создано: {len(made)}, пропущено: {len(items) - len(made)}.")
        failed = 0
        for n, item in enumerate(made, start=1):
            assert item.job_id is not None
            job = store.get_job(item.job_id)
            console.print(f"[{n}/{len(made)}] {item.name}")
            try:
                job = _drive(store, settings, adapters, job, console, interactive=False)
                _after_upload(store, settings, job)
            except (typer.Exit, SystemExit) as exc:
                code = getattr(exc, "exit_code", getattr(exc, "code", None))
                if code == EXIT_INTERRUPTED:  # Ctrl+C прерывает весь пакет, а не один файл
                    raise
                failed += 1
                console.print(f"Не удалось: {item.name}, остальные продолжаются.")
        if failed:
            _fail(f"Не получилось: {failed} из {len(made)}", EXIT_STAGE)


@queue_app.command("account")
def queue_account(
    pub_id: int = typer.Argument(..., metavar="PUB", help="Номер из queue list."),
    ref: str = typer.Argument(..., metavar="@имя|id"),
) -> None:
    """Сменить аккаунт строки плана до начала публикации."""
    settings = _settings()
    account = _account_ref(settings, ref)
    assert account is not None and account.id is not None
    with Store(settings.db_path) as store:
        try:
            pub = services.queue_account(store, settings, pub_id, account.id, _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
        _print_plan(settings, store, [pub])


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


def _add_post(
    kind: PostKind, files: list[Path], caption: str, ref: str | None, at: str | None
) -> None:
    from reelsclipper import posts

    settings = _settings()
    adapters = make_adapters(settings)
    if adapters.ffmpeg is not None and not adapters.ffmpeg.available():
        _fail("Не найден ffmpeg. Установи его и проверь окружение: reelsclipper doctor", 1)
    account = _account_ref(settings, ref)
    if account is None or account.id is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    now = _now()
    when = None
    if at is not None:
        try:
            when = parse_when(at.replace("T", " "), now, settings.tz)
        except ScheduleError as exc:
            _fail(str(exc), EXIT_ARGS)
    with Store(settings.db_path) as store:
        try:
            post = posts.add_post(
                store,
                settings,
                adapters.ffmpeg.probe,
                account=account,
                kind=kind,
                files=files,
                caption=caption,
                now=now,
                at=when,
            )
        except posts.PostError as exc:
            _fail(exc.message, exc.code)
    what = "Карусель" if kind == PostKind.CAROUSEL else "Фото-сторис"
    typer.echo(f"{what} {post.id} для @{account.username} выйдет {_local(settings, post.slot_at)}")
    _scheduler_hint(settings)


@queue_app.command("add-carousel")
def queue_add_carousel(
    files: list[Path] = typer.Argument(..., help="2–10 файлов: фото и видео в нужном порядке."),
    caption: str = typer.Option("", "--caption", help="Описание; {a|b} раскрывается один раз."),
    account: str | None = typer.Option(None, "--account", help="@имя или номер аккаунта."),
    at: str | None = typer.Option(None, "--at", help='Точное время: "01.12.2026 18:00".'),
) -> None:
    """Карусель из 2–10 фото и видео: встаёт на слот аккаунта, не вытесняя Reels."""
    _add_post(PostKind.CAROUSEL, files, caption, account, at)


@queue_app.command("add-photo-story")
def queue_add_photo_story(
    photo: Path = typer.Argument(..., help="Фото для сторис."),
    account: str | None = typer.Option(None, "--account", help="@имя или номер аккаунта."),
    at: str | None = typer.Option(None, "--at", help='Точное время: "01.12.2026 18:00".'),
) -> None:
    """Фото-сторис (3 с, 9:16, размытый фон): встаёт на слот аккаунта."""
    _add_post(PostKind.PHOTO_STORY, [photo], "", account, at)


posts_app = typer.Typer(help="Карусели и фото-сторис.", invoke_without_command=True)
app.add_typer(posts_app, name="posts")


@posts_app.callback()
def posts_list(ctx: typer.Context) -> None:
    """Список постов: номер, вид, аккаунт, слот, статус."""
    if ctx.invoked_subcommand is not None:
        return
    settings = _settings()
    if not settings.db_path.exists():
        typer.echo("Постов нет.")
        return
    with Store(settings.db_path) as store:
        rows = store.list_posts()
        names = {a.id: a.username for a in store.list_accounts()}
    if not rows:
        typer.echo("Постов нет.")
    for p in rows:
        kind = "карусель" if p.kind == PostKind.CAROUSEL else "фото-сторис"
        tail = f" ({p.error})" if p.error else ""
        typer.echo(
            f"{p.id:>3}  {kind:<11} @{names.get(p.account_id, '?')}  "
            f"{_local(settings, p.slot_at)}  {p.status.value}  файлов {len(p.items)}{tail}"
        )


def _post_action(action: str, post_id: int) -> None:
    from reelsclipper import posts

    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            if action == "retry":
                post = posts.retry(store, settings, post_id, _now())
            elif action == "now":
                post = posts.publish_now(store, post_id, _now())
            else:
                posts.remove(store, settings, post_id)
                typer.echo(f"Пост {post_id} удалён.")
                return
        except posts.PostError as exc:
            _fail(exc.message, exc.code)
        except StoreError:
            _fail(f"Нет поста {post_id}: reelsclipper posts", EXIT_ARGS)
    typer.echo(f"Пост {post.id} выйдет {_local(settings, post.slot_at)}")
    _scheduler_hint(settings)


@posts_app.command("retry")
def posts_retry(post_id: int = typer.Argument(..., metavar="ПОСТ")) -> None:
    """Повторить упавший пост (автоповторов нет)."""
    _post_action("retry", post_id)


@posts_app.command("now")
def posts_now(post_id: int = typer.Argument(..., metavar="ПОСТ")) -> None:
    """Выложить пост в ближайший проход (publish --due или автозапуск)."""
    _post_action("now", post_id)


@posts_app.command("remove")
def posts_remove(post_id: int = typer.Argument(..., metavar="ПОСТ")) -> None:
    """Удалить пост и его файлы."""
    _post_action("remove", post_id)


@queue_app.command("at")
def queue_at(
    pub_id: int = typer.Argument(..., metavar="PUB", help="Номер из queue list."),
    when: list[str] | None = typer.Argument(
        None, metavar="ДАТА ВРЕМЯ", help="Точное время: 01.12.2026 18:00."
    ),
    slot: bool = typer.Option(False, "--slot", help="Вернуть в слоты расписания."),
) -> None:
    """Точное время публикации: не сдвигается вместе со слотами."""
    if slot == bool(when):
        _fail("Укажи время («01.12.2026 18:00») или --slot", EXIT_ARGS)
    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            pub = services.queue_at(
                store, settings, pub_id, None if slot else " ".join(when or []), _now()
            )
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    if pub.fixed:
        typer.echo(f"Публикация {pub.id} выйдет точно в {_local(settings, pub.slot_at)}")
    else:
        typer.echo(f"Публикация {pub.id} вернулась в слоты: {_local(settings, pub.slot_at)}")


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
        _publish_now(store, settings, pub_id)


def _publish_now(store: Store, settings: Settings, pub_id: int) -> None:
    """Публикация одной строки плана сейчас (``queue now``, ``upload --publish-now``)."""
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
                result = _publisher(store, settings, log).run(max(_now(), retry_at), only=pub.id)
    finally:
        log.close()
    pub = store.get_publication(pub.id)
    if pub.status == PublicationStatus.PUBLISHED:
        typer.echo(f"Опубликовано: {pub.permalink or pub.media_id}")
        return
    if result.paused:
        _fail(PAUSE_TEXT, EXIT_PUBLISH)
    if pub.id in result.busy:
        _fail("Reel сейчас пересобирается (обрезка или баннеры), повтори через минуту.", 5)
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

schedule_app = typer.Typer(help="Слоты расписания публикаций (часовой пояс берётся с ПК).")


@schedule_app.command("show")
def schedule_show(
    days: int = typer.Option(14, "--days", min=1, max=60, help="Сколько ближайших дат."),
    as_json: bool = typer.Option(False, "--json", help="Машинный вывод."),
) -> None:
    """Слоты, часовой пояс ПК и ближайшие даты публикаций."""
    settings = _settings()
    view = services.schedule_view(settings, _now(), days)
    if as_json:
        typer.echo(json.dumps(view, ensure_ascii=False, indent=2))
        return
    tz = view["tz"]
    typer.echo(f"Часовой пояс ПК: {tz['name']} ({tz['offset']})")
    for i, text in enumerate(view["text"], start=1):
        typer.echo(f"  {i}. {text}")
    for w in view["warnings"]:
        typer.echo(f"Внимание: {w}")
    typer.echo("Ближайшие: " + ", ".join(view["upcoming"]))


@schedule_app.command("set")
def schedule_set(
    slots: list[str] = typer.Argument(
        ..., metavar="СЛОТ…", help="«пн,ср 18:00», «1,15 12:00», «каждый день 09:30»."
    ),
) -> None:
    """Заменить все слоты; план по слотам перестраивается, точное время остаётся."""
    from reelsclipper import envfile

    settings = _settings()
    try:
        parsed = services.parse_slots(slots)
        with Store(settings.db_path) as store:
            new, moved = services.schedule_set(store, settings, parsed, _now(), envfile.env_path())
    except ServiceError as exc:
        _fail(exc.message, exc.code)
    view = services.schedule_view(new, _now())
    typer.echo("Слоты: " + "; ".join(view["text"]))
    for w in view["warnings"]:
        typer.echo(f"Внимание: {w}")
    if moved:
        typer.echo(f"Перестроено публикаций: {moved}")


app.add_typer(schedule_app, name="schedule")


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

app_app = typer.Typer(
    help="Приложение ReelsClipper: .app для macOS, ярлык меню «Пуск» для Windows.",
    no_args_is_help=True,
)
app.add_typer(app_app, name="app")


@app.command()
def gui(
    browser: bool = typer.Option(False, "--browser", help="Открыть в браузере вместо окна."),
    demo: bool = typer.Option(False, "--demo", help="Демо-данные (только с --browser)."),
    port: int | None = typer.Option(None, "--port", help="Порт для --browser."),
    no_open: bool = typer.Option(False, "--no-open", help="Не открывать браузер (тесты)."),
) -> None:
    """Открыть окно приложения."""
    from reelsclipper.gui import bundle
    from reelsclipper.gui.app import GuiUnavailable, run_browser, run_window

    bundle.attach_log()  # pythonw (ярлык Windows) запускается без консоли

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
    dest: Path | None = typer.Option(
        None, "--dest", help="Папка: ~/Applications (macOS) или «Программы» меню «Пуск» (Windows)."
    ),
) -> None:
    """Положить ReelsClipper.app (macOS) или ярлык «Пуск» (Windows); код берётся из проекта."""
    from reelsclipper.gui import bundle

    if sys.platform not in ("darwin", "win32"):
        _fail("Приложение есть для macOS и Windows. Запуск окна: reelsclipper gui", EXIT_ARGS)
    try:
        if sys.platform == "win32":
            path = bundle.install_windows(project_dir=Path.cwd(), dest=dest)
        else:
            path = bundle.install(project_dir=Path.cwd(), dest=dest)
    except bundle.BundleError as exc:
        _fail(str(exc), EXIT_ARGS)
    typer.echo("Готовлю быстрый первый запуск…")
    bundle.warm_up(Path.cwd())
    typer.echo(f"Готово: {path}")
    if sys.platform == "win32":
        typer.echo("Открой из меню «Пуск»: ReelsClipper")
    else:
        typer.echo("Открой из Spotlight: ReelsClipper")


@app_app.command("uninstall")
def app_uninstall(
    dest: Path | None = typer.Option(None, "--dest", help="Папка установки."),
) -> None:
    """Удалить ReelsClipper.app или ярлык. Задачи, очередь и настройки остаются."""
    from reelsclipper.gui import bundle

    if sys.platform == "win32":
        removed = bundle.uninstall_windows(dest=dest)
    else:
        removed = bundle.uninstall(dest=dest)
    typer.echo(f"Удалено: {removed}" if removed else "Приложение не установлено.")


@app.command()
def report(
    out: Path | None = typer.Option(
        None, "--out", help="Папка для отчёта (по умолчанию в данных)."
    ),
) -> None:
    """Собрать отчёт для диагностики: zip с логами и состоянием, секреты вырезаны."""
    from reelsclipper import report_bundle

    settings = _settings()
    try:
        path = report_bundle.build(settings, _now(), out, Path.cwd())
    except OSError as exc:
        _fail(f"Отчёт не собран: {exc}", EXIT_STAGE)
    typer.echo(f"Отчёт: {path}")
    typer.echo(
        "Токены, ключи, chat id и имя пользователя вырезаны. Просмотри файлы перед отправкой."
    )


# --- обновление приложения (этап 3, A6) -------------------------------------------------

update_app = typer.Typer(help="Обновление приложения из origin/main.", no_args_is_help=True)
app.add_typer(update_app, name="update")


@update_app.command("check")
def update_check() -> None:
    """Есть ли новая версия в origin/main (ничего не меняет)."""
    from reelsclipper import updater

    settings = _settings()
    try:
        root = updater.project_root()
    except updater.UpdateError as exc:
        _fail(exc.message, EXIT_STAGE)
    status = updater.check(root, utcnow())
    updater.save_cache(settings.data_dir, status)
    if status.state == "unavailable":
        _fail(f"Проверка недоступна: {status.reason}", EXIT_STAGE)
    if status.state == "up_to_date":
        typer.echo("Установлена последняя версия.")
        return
    typer.echo(f"Доступна новая версия, новых изменений: {status.behind}")
    for line in status.commits:
        typer.echo(f"  {line}")
    typer.echo("Обновить: reelsclipper update apply")


@update_app.command("apply")
def update_apply() -> None:
    """Обновить: git pull --ff-only и uv sync. Отказывает, пока идёт работа или есть правки."""
    from reelsclipper import updater

    settings = _settings()
    try:
        _, updated = updater.apply(
            updater.project_root(), settings.data_dir, settings.publish_lock, utcnow()
        )
    except updater.UpdateError as exc:
        _fail(exc.message, EXIT_STAGE)
    typer.echo(
        "Готово. Перезапусти приложение (закрой окно и открой снова)."
        if updated
        else "Версия уже последняя."
    )


# --- шаблоны публикаций (фича 004, contracts/cli.md) ---------------------------------

templates_app = typer.Typer(help="Шаблоны публикаций аккаунта.", no_args_is_help=True)
app.add_typer(templates_app, name="templates")


def _tpl_fail(exc: templates.TemplatesError) -> NoReturn:
    where = f" (поле {exc.field})" if exc.field else ""
    _fail(exc.message + where, exc.code)


def _print_warnings(items: list[Any]) -> None:
    for w in items:
        _err(f"Внимание: {w.message}")


def _tpl_data(
    file: Path | None,
    caption: str | None,
    hashtags: str | None,
    hook: str | None,
    cover: dict[str, Any],
) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if file is not None:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _fail(f"Не читается файл шаблона {file}: {exc}", EXIT_ARGS)
        if not isinstance(data, dict):
            _fail("Файл шаблона должен содержать JSON-объект", EXIT_ARGS)
    if caption is not None:
        data["caption_formula"] = caption.replace("\\n", "\n")
    if hashtags is not None:
        data["hashtags"] = hashtags
    if hook is not None:
        data["hook_formula"] = hook
    style = {k: v for k, v in cover.items() if v is not None}
    if style:
        data["cover"] = (data.get("cover") or {}) | style
    return data


_CAPTION_OPT = typer.Option(None, "--caption", help="Формула описания: {text} {hook} {hashtags}.")
_TAGS_OPT = typer.Option(None, "--hashtags", help="Постоянные хэштеги через пробел или запятую.")
_HOOK_OPT = typer.Option(None, "--hook", help="Формула заголовка с {hook}; пусто = без заголовка.")
_FILE_OPT = typer.Option(None, "--file", help="Тело шаблона JSON (как в show --json).")


def _cover_opts(
    color: str | None,
    size: str | None,
    backdrop: str | None,
    backdrop_color: str | None,
    opacity: int | None,
    position: str | None,
    uppercase: bool | None,
    duration: float | None,
    cover_at: float | None,
) -> dict[str, Any]:
    return {
        "text_color": color,
        "size": size,
        "backdrop": backdrop,
        "backdrop_color": backdrop_color,
        "backdrop_opacity": opacity,
        "position": position,
        "uppercase": uppercase,
        "duration_s": duration,
        "cover_at": cover_at,
    }


@templates_app.command("list")
def templates_list(
    as_json: bool = typer.Option(False, "--json", help="Вывести JSON."),
) -> None:
    """Шаблоны аккаунта; основной помечен звёздочкой."""
    settings = _settings()
    with Store(settings.db_path) as store:
        views = templates.list_views(store, settings)
    if as_json:
        typer.echo(json.dumps(views, ensure_ascii=False, indent=2))
        return
    for acc in views["accounts"]:
        title = "Аккаунт не подключён" if acc["key"] == "default" else acc["key"]
        typer.echo(title if acc["current"] else f"{title} (другой аккаунт)")
        for t in acc["templates"]:
            mark = "*" if t["is_default"] else " "
            if t.get("broken"):
                typer.echo(f" {mark} {t['id']:>3}  {t['name']}  ПОВРЕЖДЁН")
                continue
            typer.echo(f" {mark} {t['id']:>3}  {t['name']}  v{t['version']}  задач: {t['jobs']}")


@templates_app.command("show")
def templates_show(
    ref: str = typer.Argument(..., metavar="TEMPLATE", help="id или имя."),
    as_json: bool = typer.Option(False, "--json", help="Вывести JSON."),
) -> None:
    """Показать шаблон целиком."""
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            tpl = templates.get(store, ref)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
        data = templates.view(tpl, store.template_job_counts().get(tpl.id or 0, 0))
    if as_json:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
        return
    typer.echo(f"{data['name']} (id {data['id']}, v{data['version']})")
    typer.echo("Описание:\n" + data["caption_formula"])
    typer.echo("Хэштеги: " + " ".join("#" + t for t in data["hashtags"]))
    typer.echo("Заголовок: " + (data["hook_formula"] or "без заголовка"))
    typer.echo("Обложка: " + ", ".join(f"{k}={v}" for k, v in data["cover"].items()))
    for w in data["warnings"]:
        typer.echo(f"Внимание: {w['message']}")


def _save_cmd(
    ref: str | None,
    name: str | None,
    src: str | None,
    data: dict[str, Any],
) -> None:
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            if name is not None:
                data["name"] = name
            if src is not None:
                data["from"] = templates.get(store, src).id
            tid = templates.get(store, ref).id if ref is not None else None
            tpl, warnings = templates.save(store, settings, data, tid)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
    _print_warnings(warnings)
    typer.echo(f"Сохранён шаблон «{tpl.name}» (id {tpl.id}, v{tpl.version})")


@templates_app.command("new")
def templates_new(
    name: str = typer.Argument(..., help="Название шаблона."),
    src: str | None = typer.Option(None, "--from", help="Взять за основу шаблон (id или имя)."),
    file: Path | None = _FILE_OPT,
    caption: str | None = _CAPTION_OPT,
    hashtags: str | None = _TAGS_OPT,
    hook: str | None = _HOOK_OPT,
    color: str | None = typer.Option(None, "--color", help="Цвет заголовка #RRGGBB."),
    size: str | None = typer.Option(None, "--size", help="S, M, L или XL."),
    backdrop: str | None = typer.Option(None, "--backdrop", help="none, box или outline."),
    backdrop_color: str | None = typer.Option(None, "--backdrop-color", help="#RRGGBB."),
    opacity: int | None = typer.Option(None, "--opacity", help="Непрозрачность подложки 0–100."),
    position: str | None = typer.Option(None, "--position", help="top, center, above_subs."),
    uppercase: bool | None = typer.Option(None, "--uppercase/--no-uppercase"),
    duration: float | None = typer.Option(None, "--duration", help="Секунд заголовка, 1–5."),
    cover_at: float | None = typer.Option(None, "--cover-at", help="Момент обложки, 0.1–0.9."),
) -> None:
    """Создать шаблон."""
    cover = _cover_opts(
        color, size, backdrop, backdrop_color, opacity, position, uppercase, duration, cover_at
    )
    _save_cmd(None, name, src, _tpl_data(file, caption, hashtags, hook, cover))


@templates_app.command("edit")
def templates_edit(
    ref: str = typer.Argument(..., metavar="TEMPLATE", help="id или имя."),
    file: Path | None = _FILE_OPT,
    caption: str | None = _CAPTION_OPT,
    hashtags: str | None = _TAGS_OPT,
    hook: str | None = _HOOK_OPT,
    color: str | None = typer.Option(None, "--color", help="Цвет заголовка #RRGGBB."),
    size: str | None = typer.Option(None, "--size", help="S, M, L или XL."),
    backdrop: str | None = typer.Option(None, "--backdrop", help="none, box или outline."),
    backdrop_color: str | None = typer.Option(None, "--backdrop-color", help="#RRGGBB."),
    opacity: int | None = typer.Option(None, "--opacity", help="Непрозрачность подложки 0–100."),
    position: str | None = typer.Option(None, "--position", help="top, center, above_subs."),
    uppercase: bool | None = typer.Option(None, "--uppercase/--no-uppercase"),
    duration: float | None = typer.Option(None, "--duration", help="Секунд заголовка, 1–5."),
    cover_at: float | None = typer.Option(None, "--cover-at", help="Момент обложки, 0.1–0.9."),
) -> None:
    """Изменить шаблон (версия +1)."""
    cover = _cover_opts(
        color, size, backdrop, backdrop_color, opacity, position, uppercase, duration, cover_at
    )
    _save_cmd(ref, None, None, _tpl_data(file, caption, hashtags, hook, cover))


@templates_app.command("copy")
def templates_copy(
    ref: str = typer.Argument(..., metavar="TEMPLATE"),
    name: str = typer.Argument(..., help="Название копии."),
) -> None:
    """Скопировать шаблон."""
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            tpl = templates.copy(store, settings, ref, name)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
    typer.echo(f"Скопирован в «{tpl.name}» (id {tpl.id})")


@templates_app.command("rename")
def templates_rename(
    ref: str = typer.Argument(..., metavar="TEMPLATE"),
    name: str = typer.Argument(..., help="Новое название."),
) -> None:
    """Переименовать шаблон."""
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            tpl = templates.rename(store, settings, ref, name)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
    typer.echo(f"Теперь «{tpl.name}»")


@templates_app.command("delete")
def templates_delete(ref: str = typer.Argument(..., metavar="TEMPLATE")) -> None:
    """Удалить шаблон (основной удалить нельзя)."""
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            templates.delete(store, ref)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
    typer.echo("Шаблон удалён")


@templates_app.command("default")
def templates_default(ref: str = typer.Argument(..., metavar="TEMPLATE")) -> None:
    """Сделать шаблон основным для аккаунта."""
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            tpl = templates.set_default(store, ref)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
    typer.echo(f"Основной шаблон: «{tpl.name}»")


@templates_app.command("preview")
def templates_preview(
    ref: str = typer.Argument(..., metavar="TEMPLATE", help="id или имя."),
    job: str | None = typer.Option(None, "--job", help="Задача-образец (id, папка, last)."),
    clip: int | None = typer.Option(None, "--clip", help="Номер клипа задачи."),
    out: Path = typer.Option(Path("preview_cover.jpg"), "--out", help="Куда записать обложку."),
) -> None:
    """Собрать публикацию по шаблону: описание со счётчиками и кадр обложки."""
    import shutil

    from reelsclipper.adapters.ffmpeg import FFmpeg

    if (job is None) != (clip is None):
        _fail("--job и --clip указываются вместе", code=2)
    settings = _settings()
    with Store(settings.db_path) as store:
        templates.ensure_templates(store, settings)
        try:
            tpl = templates.get(store, ref)
            data: dict[str, Any] = {"template": tpl.body().model_dump(mode="json")}
            if job is not None:
                data |= {"job_id": resolve_job(store, job).id, "clip": clip}
            res = templates.preview(store, settings, FFmpeg(), data)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
    for p in res["problems"]:
        _err(f"Ошибка: {p['message']}")
    for w in res["warnings"]:
        _err(f"Внимание: {w['message']}")
    if res["cover"] is None:
        raise typer.Exit(2)
    typer.echo("Заголовок: " + (res["hook"] or "без заголовка"))
    typer.echo("Описание:\n" + res["caption"])
    c = res["counts"]
    typer.echo(
        f"Символов {c['chars']}/2200, хэштегов {c['hashtags']}/30, упоминаний {c['mentions']}/20"
    )
    shutil.copyfile(settings.data_dir / "preview" / res["cover"], out)
    typer.echo(f"Обложка: {out}")


@templates_app.command("apply")
def templates_apply(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    template: str | None = typer.Option(None, "--template", help="Шаблон (id или имя)."),
) -> None:
    """Применить шаблон к задаче и пересобрать её Reels (правки и выложенные целы)."""
    from reelsclipper.stages.prepare import load_assets, load_captions

    settings = _settings()
    adapters = make_adapters(settings)
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        if not store.stage_is_done(job, Stage.METADATA):
            _fail("Сначала дождись готовых клипов", EXIT_ARGS)
        before = {a.clip_index: a for a in load_assets(job)}
        try:
            job = templates.apply_to_job(store, settings, job, template)
        except templates.TemplatesError as exc:
            _tpl_fail(exc)
        try:
            job = Pipeline(store, settings, adapters).run(job, only=Stage.PREPARE)
        except PipelineError as exc:
            _fail(str(exc), exc.exit_code)
        after = load_assets(job)
        caps = load_captions(job)
    rebuilt = sum(
        1 for a in after if a.clip_index in before and before[a.clip_index].file != a.file
    )
    same = sum(1 for a in after if before.get(a.clip_index) == a)
    edited = sum(1 for c in caps.clips if c.edited)
    typer.echo(
        f"Шаблон «{templates.load_snapshot(job, settings).name}» применён: "
        f"пересобрано видео {rebuilt}, только текст {len(after) - rebuilt - same}, "
        f"без изменений {same}, правок сохранено {edited}"
    )


# --- фильмы (фича 004, US8, contracts/cli.md) -------------------------------------------

film_app = typer.Typer(help="Фильм задачи и постеры для обложки.", no_args_is_help=True)
app.add_typer(film_app, name="film")


def _film_fail(exc: Any) -> NoReturn:
    _fail(exc.message, EXIT_ARGS if exc.status in (412, 422) else 1)


@film_app.command("key")
def film_key(
    remove: bool = typer.Option(False, "--remove", help="Удалить сохранённый ключ."),
) -> None:
    """Ввести ключ TMDB скрытым вводом; он хранится в системном хранилище секретов."""
    from reelsclipper.adapters.tmdb import TmdbClient, TmdbError
    from reelsclipper.secrets import delete_tmdb_key, set_tmdb_key

    if remove:
        delete_tmdb_key()
        typer.echo("Ключ TMDB удалён.")
        return
    key = typer.prompt("Ключ TMDB (API Key или Read Access Token)", hide_input=True).strip()
    try:
        with TmdbClient(key) as client:
            client.check()
    except TmdbError as exc:
        _fail(str(exc), EXIT_ARGS)
    if set_tmdb_key(key):
        typer.echo("Ключ TMDB проверен и сохранён в системном хранилище.")
    else:
        typer.echo(
            "Ключ подошёл, но системного хранилища нет: добавь его в .env как "
            "REELSCLIPPER_TMDB_TOKEN"
        )


@film_app.command("search")
def film_search(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    query: str | None = typer.Option(None, "--query", help="Название; без него из ролика."),
) -> None:
    """Совпадения в TMDB: id, название, год."""
    from reelsclipper import films

    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
    try:
        res = films.search(settings, job, query)
    except films.FilmsError as exc:
        _film_fail(exc)
    typer.echo(f"Запрос: {res['query'] or '—'}")
    if not res["results"]:
        typer.echo('Ничего не нашлось. Уточни: --query "Название"')
    for r in res["results"]:
        orig = f" / {r['original_title']}" if r["original_title"] not in (None, r["title"]) else ""
        typer.echo(f"{r['tmdb_id']:>8}  {r['title']}{orig}  {r['year'] or ''}")


@film_app.command("set")
def film_set(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    tmdb: int | None = typer.Option(None, "--tmdb", help="id фильма из film search."),
    title: str | None = typer.Option(None, "--title", help="Название, если вводишь вручную."),
    year: int | None = typer.Option(None, "--year", help="Год выхода."),
    genres: str | None = typer.Option(None, "--genres", help="Жанры через запятую, до 3."),
    overview: str = typer.Option("", "--overview", help="Описание фильма для {plot}."),
) -> None:
    """Подтвердить фильм задачи: из TMDB или вручную."""
    from reelsclipper import films

    if (tmdb is None) == (title is None):
        _fail("Укажи --tmdb или --title", EXIT_ARGS)
    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        if job.content_type.value != "film":
            job = store.update_job(job.id, content_type=ContentType.FILM)
    try:
        if tmdb is not None:
            film = films.confirm_tmdb(settings, job, tmdb)
        else:
            tags = [g for g in (genres or "").split(",") if g.strip()]
            film = films.confirm_manual(job, title or "", year, tags, overview)
    except films.FilmsError as exc:
        _film_fail(exc)
    typer.echo(f"Фильм: {film.title}" + (f" · {film.meta_line}" if film.meta_line else ""))


@film_app.command("posters")
def film_posters(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
) -> None:
    """Скачать постеры без надписей (до 6) и показать список."""
    from reelsclipper import films

    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
    try:
        posters = films.fetch_posters(settings, job)
    except films.FilmsError as exc:
        _film_fail(exc)
    film = films.load_film(job)
    if not posters:
        typer.echo("Постеров нет. Добавь свой: reelsclipper film poster <id> --file poster.jpg")
    for p in posters:
        mark = "*" if film is not None and film.poster == p.k else " "
        src = "TMDB" if p.source == "tmdb" else "свой"
        typer.echo(f" {mark} {p.k}  {src}  {p.width}×{p.height}  {job.job_dir / p.file}")


@film_app.command("poster")
def film_poster(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id, путь к папке или last."),
    option: int | None = typer.Option(None, "--option", help="Номер постера из film posters."),
    file: Path | None = typer.Option(None, "--file", help="Свой постер JPEG/PNG/WebP."),
) -> None:
    """Выбрать постер для обложек всех Reels задачи и пересобрать их."""
    from reelsclipper import films

    if (option is None) == (file is None):
        _fail("Укажи --option или --file", EXIT_ARGS)
    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        try:
            k = films.add_own(job, file).k if file is not None else option
            films.choose(job, k)
        except films.FilmsError as exc:
            _film_fail(exc)
        if not store.stage_is_done(job, Stage.METADATA):
            typer.echo("Постер выбран, обложки соберутся при подготовке Reels.")
            return
        pipeline = Pipeline(store, settings, make_adapters(settings), progress=console.print)
        try:
            pipeline.run(job, only=Stage.PREPARE)
        except PipelineError as exc:
            _fail(str(exc), exc.exit_code)
    typer.echo("Постер выбран, Reels пересобраны.")


# --- баннеры (фича 005, US6) ---------------------------------------------------------

banners_app = typer.Typer(help="Библиотека баннеров: картинки PNG и текстовые плашки.")
banner_app = typer.Typer(help="Баннеры на одном Reel.", no_args_is_help=True)
app.add_typer(banners_app, name="banners")
app.add_typer(banner_app, name="banner")


def _lib_fail(exc: Any) -> NoReturn:
    _fail(exc.message, exc.code)


def _banner_label(b: Any) -> str:
    if b.kind.value == "image":
        return "картинка"
    return f"текст «{b.text}»"


def _span(p: Any) -> str:
    if p.start_s is None:
        return "весь ролик"
    return f"с {p.start_s:g} по {p.end_s:g} с"


@banners_app.callback(invoke_without_command=True)
def banners_main(ctx: typer.Context) -> None:
    """Без подкоманды: список библиотеки."""
    if ctx.invoked_subcommand is None:
        banners_list(as_json=False)


@banners_app.command("list")
def banners_list(as_json: bool = typer.Option(False, "--json", help="Вывод в JSON.")) -> None:
    """Баннеры в библиотеке."""
    from reelsclipper import banners as lib

    settings = _settings()
    with Store(settings.db_path) as store:
        items = store.list_banners()
    if as_json:
        typer.echo(json.dumps([lib.view(b) for b in items], ensure_ascii=False, indent=2))
        return
    if not items:
        typer.echo("Библиотека пуста. Добавь: banners add-image или banners add-text")
        return
    for b in items:
        typer.echo(f"{b.id:>3}  {b.name}  ({_banner_label(b)})")


@banners_app.command("add-image")
def banners_add_image(
    name: str = typer.Argument(..., help="Имя баннера в библиотеке."),
    file: Path = typer.Argument(..., help="Картинка PNG (прозрачность сохраняется)."),
) -> None:
    """Добавить картинку PNG (до 5 МБ, сторона до 4096 px)."""
    from reelsclipper import banners as lib

    settings = _settings()
    try:
        data = file.read_bytes()
    except OSError as exc:
        _fail(f"Не читается файл {file}: {exc}", EXIT_ARGS)
    with Store(settings.db_path) as store:
        try:
            b = lib.add_image(store, settings, name, data)
        except lib.LibraryError as exc:
            _lib_fail(exc)
    typer.echo(f"Добавлен баннер {b.id}: {b.name}")


@banners_app.command("add-text")
def banners_add_text(
    name: str = typer.Argument(..., help="Имя баннера в библиотеке."),
    text: str = typer.Argument(..., help="Текст плашки, до 80 символов."),
    color: str = typer.Option("#FFFFFF", "--color", help="Цвет текста #RRGGBB."),
    bg: str = typer.Option("#000000", "--bg", help="Цвет фона #RRGGBB."),
    bg_opacity: int = typer.Option(60, "--bg-opacity", help="Непрозрачность фона 0–100."),
    size: str = typer.Option("M", "--size", help="Размер текста S, M или L."),
) -> None:
    """Добавить текстовую плашку."""
    from reelsclipper import banners as lib

    settings = _settings()
    style = {
        "text_color": color.upper(),
        "backdrop_color": bg.upper(),
        "backdrop_opacity": bg_opacity,
        "size": size.upper(),
    }
    with Store(settings.db_path) as store:
        try:
            b = lib.add_text(store, name, text, style)
        except lib.LibraryError as exc:
            _lib_fail(exc)
    typer.echo(f"Добавлен баннер {b.id}: {b.name}")


@banners_app.command("delete")
def banners_delete(ref: str = typer.Argument(..., metavar="ID|ИМЯ")) -> None:
    """Удалить баннер из библиотеки; собранные Reels не меняются."""
    from reelsclipper import banners as lib

    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            b = lib.delete(store, settings, ref)
        except lib.LibraryError as exc:
            _lib_fail(exc)
    typer.echo(f"Удалён баннер {b.name}. Reels, где он стоит, не меняются.")


def _apply_banners(job_ref: str, clip: int, change: Callable[[list[Any]], list[Any]]) -> None:
    from reelsclipper import edits
    from reelsclipper.stages.render import load_edit

    settings = _settings()
    console = Console(highlight=False, soft_wrap=True)
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        try:
            edits.ensure_ready(store, job)
            edits.auto_segment(job, settings, clip)
            edits.ensure_unlocked(store, job, clip)
            edit = load_edit(job, clip)
            placements = change(list(edit.banners) if edit is not None else [])
            warnings = edits.set_banners(
                store,
                settings,
                make_adapters(settings),
                job,
                clip,
                placements,
                progress=console.print,
            )
        except edits.EditError as exc:
            _fail(exc.message, exc.code)
        except typer.Exit:
            raise
        except Exception as exc:
            first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            _fail(f"Пересборка Reel {clip} не удалась: {first}", EXIT_STAGE)
    for w in warnings:
        console.print(f"Внимание: {w}")
    console.print(f"Готово: на Reel {clip} баннеров {len(placements)}")


@banner_app.command("put")
def banner_put(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    clip: int = typer.Argument(..., metavar="N", help="Номер Reel."),
    ref: str = typer.Argument(..., metavar="ID|ИМЯ", help="Баннер из библиотеки."),
    x: float | None = typer.Option(None, "--x", help="Центр по горизонтали, 0–1."),
    y: float | None = typer.Option(None, "--y", help="Центр по вертикали, 0–1."),
    width: float | None = typer.Option(None, "--width", help="Ширина, доля кадра 0.05–1."),
    start: float | None = typer.Option(None, "--from", help="Показ с секунды Reel."),
    end: float | None = typer.Option(None, "--to", help="Показ по секунду Reel."),
) -> None:
    """Поставить баннер из библиотеки на Reel и пересобрать его."""
    from reelsclipper import banners as lib

    if (start is None) != (end is None):
        _fail("Отрезок задаётся вместе: --from и --to", EXIT_ARGS)
    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            p = lib.placement(lib.find(store, ref), x=x, y=y, width=width, start_s=start, end_s=end)
        except lib.LibraryError as exc:
            _lib_fail(exc)
    _apply_banners(job_ref, clip, lambda cur: [*cur, p])


@banner_app.command("remove")
def banner_remove(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    clip: int = typer.Argument(..., metavar="N", help="Номер Reel."),
    number: int = typer.Argument(..., metavar="НОМЕР", help="Номер баннера на Reel (banner list)."),
) -> None:
    """Убрать баннер с Reel и пересобрать его."""

    def drop(cur: list[Any]) -> list[Any]:
        if not 1 <= number <= len(cur):
            _fail(f"На Reel {clip} нет баннера {number}", EXIT_ARGS)
        return [p for i, p in enumerate(cur, start=1) if i != number]

    _apply_banners(job_ref, clip, drop)


@banner_app.command("set", hidden=True)
def banner_set(
    job_ref: str = typer.Argument(..., metavar="JOB"),
    clip: int = typer.Argument(..., metavar="N"),
    data: str = typer.Option(..., "--data", help="Список баннеров Reel в JSON (для окна)."),
) -> None:
    """Заменить все баннеры Reel списком из окна и пересобрать его."""
    from pydantic import TypeAdapter, ValidationError

    from reelsclipper.models import BannerPlacement

    try:
        items = TypeAdapter(list[BannerPlacement]).validate_json(data)
    except ValidationError as exc:
        _fail(f"Неверный список баннеров: {exc.errors()[0].get('msg')}", EXIT_ARGS)
    _apply_banners(job_ref, clip, lambda _cur: list(items))


@banner_app.command("list")
def banner_list(
    job_ref: str = typer.Argument(..., metavar="JOB", help="id задачи, путь к папке или last."),
    clip: int = typer.Argument(..., metavar="N", help="Номер Reel."),
    as_json: bool = typer.Option(False, "--json", help="Вывод в JSON."),
) -> None:
    """Баннеры на Reel и предупреждения о перекрытии."""
    from reelsclipper import edits
    from reelsclipper.stages.render import load_edit

    settings = _settings()
    with Store(settings.db_path) as store:
        job = resolve_job(store, job_ref)
        names = {b.id: b.name for b in store.list_banners()}
    edit = load_edit(job, clip)
    items = list(edit.banners) if edit is not None else []
    warnings = edits.banner_warnings(job, settings, clip, items)
    if as_json:
        payload = {
            "banners": [p.model_dump(mode="json") for p in items],
            "warnings": warnings,
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if not items:
        typer.echo(f"На Reel {clip} баннеров нет")
        return
    for i, p in enumerate(items, start=1):
        name = names.get(p.banner_id) or ("картинка" if p.image else f"«{p.text}»")
        typer.echo(f"{i}. {name}: x {p.x:g}, y {p.y:g}, ширина {p.width:g}, {_span(p)}")
    for w in warnings:
        typer.echo(f"Внимание: {w}")


# --- хештеги (#171) -------------------------------------------------------------------


@hashtags_app.command("top")
def hashtags_top(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
    line: bool = typer.Option(False, "--line", help="Только строка #тег #тег для шаблона."),
) -> None:
    """Рейтинг хештегов из подписей роликов каналов «Аналитики» (залетевшие первыми)."""
    from reelsclipper import hashtags as ht

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        rows = ht.ranking(store, int(account.id or 0))
    if line:
        typer.echo(ht.as_line([r["tag"] for r in rows[:10]]))
        return
    if not rows:
        typer.echo("Хештегов нет: добавь каналы в «Аналитике» и обнови данные.")
        return
    for r in rows:
        typer.echo(
            f"#{r['tag']}: у залетевших {r['viral']}, роликов {r['posts']}, лайков {r['likes']}"
        )


@hashtags_app.command("search")
def hashtags_search(
    tag: str = typer.Argument(..., metavar="ХЕШТЕГ"),
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
    recent: bool = typer.Option(False, "--recent", help="Свежие вместо топа."),
) -> None:
    """Поиск по хештегу через Instagram API (лимит 30 разных хештегов за 7 дней)."""
    from reelsclipper import hashtags as ht

    settings = _settings()
    account = _account_ref(settings, ref)
    if account is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    with Store(settings.db_path) as store:
        try:
            found = ht.search(
                store,
                settings,
                make_instagram,
                int(account.id or 0),
                tag,
                _now(),
                "recent" if recent else "top",
            )
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo(f"#{found['tag']}: найдено {len(found['media'])}")
    for m in found["media"][:10]:
        typer.echo(f"  {m['likes'] if m['likes'] is not None else '-'} лайков  {m['permalink']}")
    if found["near"]:
        typer.echo("Рядом: " + " ".join(f"#{n['tag']}" for n in found["near"]))
    q = found["quota"]
    typer.echo(f"Лимит Instagram: {q['used']} из {q['total']} хештегов за 7 дней")


# --- автоответ в Директе (#173) -------------------------------------------------------


def _dm_account(settings: Settings, ref: str | None) -> IgAccount:
    account = _account_ref(settings, ref)
    if account is None or account.id is None:
        _fail("Аккаунтов нет: reelsclipper ig login", EXIT_ARGS)
    return account


@dm_app.command("status")
def dm_status(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Включён ли автоответ, правила, последние ответы."""
    from reelsclipper import dm

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        st = dm.status(store, int(account.id or 0), _now())
    typer.echo(f"@{account.username}: автоответ {'включён' if st['enabled'] else 'выключен'}")
    typer.echo(f"Пометка об автоответе: {st['disclosure'] or 'выключена'}")
    if st["problem"]:
        typer.echo(f"Проблема: {st['problem']}")
    for r in st["rules"]:
        words = ", ".join(r["keywords"]) or "по умолчанию"
        mark = " [позвать человека]" if r["human"] else ""
        typer.echo(f"{r['id']}. {words}{mark}: {r['reply']}")
    if not st["rules"]:
        typer.echo("Правил нет: reelsclipper dm add --words цена --reply ...")
    for m in st["recent"][:5]:
        typer.echo(f"  {m['replied_at'][:16]} {m['status']} {(m['text'] or '')[:60]}")


@dm_app.command("add")
def dm_add(
    reply: str = typer.Option(..., "--reply", help="Текст ответа (можно {а|б})."),
    words: str = typer.Option(
        "", "--words", help="Слова через запятую; без них ответ по умолчанию."
    ),
    human: bool = typer.Option(
        False, "--human", help="Позвать человека: ещё и уведомить владельца."
    ),
    ref: str | None = typer.Option(None, "--account", metavar="@аккаунт|id"),
) -> None:
    """Добавляет правило автоответа."""
    from reelsclipper import dm

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        try:
            rule = dm.add_rule(store, int(account.id or 0), words, reply, human)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo(f"Правило {rule['id']} добавлено")


@dm_app.command("remove")
def dm_remove(
    rule_id: int = typer.Argument(..., metavar="НОМЕР"),
    ref: str | None = typer.Option(None, "--account", metavar="@аккаунт|id"),
) -> None:
    """Удаляет правило."""
    from reelsclipper import dm

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        try:
            dm.remove_rule(store, int(account.id or 0), rule_id)
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    typer.echo("Правило удалено")


def _dm_switch(ref: str | None, on: bool) -> None:
    from reelsclipper import dm

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        dm.set_enabled(store, int(account.id or 0), on, _now())
    typer.echo(f"@{account.username}: автоответ {'включён' if on else 'выключен'}")
    if on:
        typer.echo("Отвечаю только на сообщения, пришедшие после включения.")


@dm_app.command("on")
def dm_on(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Включает автоответ (по умолчанию выключен)."""
    _dm_switch(ref, True)


@dm_app.command("off")
def dm_off(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Выключает автоответ."""
    _dm_switch(ref, False)


@dm_app.command("disclosure")
def dm_disclosure(
    text: str | None = typer.Option(None, "--text", help="Своя пометка об автоответе."),
    off: bool = typer.Option(False, "--off", help="Убрать пометку."),
    default: bool = typer.Option(False, "--default", help="Вернуть «Это автоответ.»."),
) -> None:
    """Пометка об автоответе в конце сообщения (требование Meta, по умолчанию включена)."""
    from reelsclipper import dm

    settings = _settings()
    with Store(settings.db_path) as store:
        if off:
            dm.set_disclosure(store, "")
        elif default:
            dm.set_disclosure(store, None)
        elif text is not None:
            dm.set_disclosure(store, text)
        typer.echo(f"Пометка: {dm.disclosure(store) or 'выключена'}")


@dm_app.command("check")
def dm_check(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Один проход по Директу сейчас (иначе раз в 5 минут в планировщике)."""
    from reelsclipper import dm

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        try:
            res = dm.check_now(store, settings, make_instagram, int(account.id or 0), _now())
        except ServiceError as exc:
            _fail(exc.message, exc.code)
    if res.problem:
        _fail(res.problem, EXIT_PUBLISH)
    typer.echo(
        f"Переписок {res.checked}, отвечено {res.replied}, позвали человека {res.human}, "
        f"не отправилось {res.failed}"
    )
    for note in res.notes:
        typer.echo(f"Внимание: {note}")


# --- чат-помощник (#174) --------------------------------------------------------------


@chat_app.command("ask")
def chat_ask(
    text: str = typer.Option(..., "--text", help="Вопрос помощнику."),
) -> None:
    """Вопрос локальной модели; ответ печатается и сохраняется в истории."""
    from reelsclipper import chat

    settings = _settings()
    with Store(settings.db_path) as store:
        try:
            typer.echo(chat.ask(store, settings, text, _now()))
        except ServiceError as exc:
            _fail(exc.message, exc.code)


@chat_app.command("history")
def chat_history() -> None:
    """Последние сообщения чата."""
    from reelsclipper import chat

    settings = _settings()
    if not settings.db_path.exists():
        typer.echo("Истории нет")
        return
    with Store(settings.db_path) as store:
        rows = chat.history(store, 20)
    for m in rows:
        typer.echo(f"{'Ты' if m['role'] == 'user' else 'Помощник'}: {m['text']}")
    if not rows:
        typer.echo("Истории нет")


@chat_app.command("clear")
def chat_clear() -> None:
    """Очищает историю чата."""
    from reelsclipper import chat

    settings = _settings()
    with Store(settings.db_path) as store:
        chat.clear(store)
    typer.echo("История очищена")


# --- Прогрев аккаунта (#184) ---------------------------------------------------------------


def _warmup_pubs(store: Store, account_id: int) -> list[Any]:
    from reelsclipper.publisher import account_of

    owner = account_of(store)
    return [p for p in store.list_publications() if owner(p.account_id) == account_id]


@warmup_app.command("start")
def warmup_start(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
    start: int = typer.Option(1, "--start", help="Reels в сутки в первый день."),
    target: int = typer.Option(3, "--target", help="Reels в сутки в последний день (до 25)."),
    days: int = typer.Option(14, "--days", help="За сколько дней норма вырастает до цели."),
) -> None:
    """Запускает план: норма Reels в сутки растёт от --start до --target за --days дней."""
    from reelsclipper import warmup

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        try:
            plan = warmup.start_plan(
                store,
                int(account.id or 0),
                start=start,
                target=target,
                days=days,
                today=_now().astimezone(settings.tz).date(),
            )
        except warmup.WarmupError as exc:
            _fail(str(exc), EXIT_ARGS)
    typer.echo(
        f"@{account.username}: прогрев запущен, {plan.start} -> {plan.target} Reels в сутки "
        f"за {plan.days} дн. Лишние Reels за день переносятся на следующий."
    )


@warmup_app.command("status")
def warmup_status(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Норма на сегодня и на неделю вперёд."""
    from reelsclipper import warmup

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        st = warmup.status(
            store,
            int(account.id or 0),
            _warmup_pubs(store, int(account.id or 0)),
            _now(),
            settings.tz,
        )
    if st is None:
        typer.echo(f"@{account.username}: прогрев не запущен (reelsclipper warmup start)")
        return
    done = " (план пройден, норма остаётся на цели)" if st["finished"] else ""
    typer.echo(
        f"@{account.username}: день {st['day']} из {st['days']}{done}, "
        f"сегодня {st['used_today']} из {st['cap_today']}"
    )
    for d in st["next_days"]:
        typer.echo(f"  {d['date']}: норма {d['cap']}, в плане {d['planned']}")


@warmup_app.command("stop")
def warmup_stop(
    ref: str | None = typer.Argument(None, metavar="[@аккаунт|id]", help="Без него основной."),
) -> None:
    """Останавливает прогрев: ограничения нормы снимаются (лимит Meta остаётся)."""
    from reelsclipper import warmup

    settings = _settings()
    account = _dm_account(settings, ref)
    with Store(settings.db_path) as store:
        had = warmup.stop_plan(store, int(account.id or 0))
    typer.echo(f"@{account.username}: прогрев {'остановлен' if had else 'не был запущен'}")
<<<<<<< HEAD


@app.command("dashboard")
def dashboard_cmd() -> None:
    """Сводка по всем аккаунтам: здоровье, лимит Meta, очередь, статистика, прогрев."""
    from reelsclipper import dashboard

    settings = _settings()
    if not settings.db_path.exists():
        typer.echo("Аккаунтов нет: reelsclipper ig login")
        return
    with Store(settings.db_path) as store:
        data = dashboard.build(store, settings, _now())
    if not data["accounts"]:
        typer.echo("Аккаунтов нет: reelsclipper ig login")
        return
    names = {"ok": "в порядке", "warn": "внимание", "bad": "нужно действие"}
    t = data["totals"]
    typer.echo(
        f"Аккаунтов {t['accounts']}, требуют внимания {t['attention']}, в очереди {t['queued']}"
    )
    for a in data["accounts"]:
        m, q, an = a["meta_limit"], a["queue"], a["analytics"]
        typer.echo(f"@{a['username']}: {names[a['level']]}")
        typer.echo(f"  токен: {a['health']['token']['text']}")
        typer.echo(
            f"  лимит Meta: за 24 ч {m['used']} из {m['total']}, в плане на 24 ч ещё {m['planned']}"
        )
        nxt = q["next_slot_at"]
        when = f", ближайший {nxt.astimezone(settings.tz):%d.%m %H:%M}" if nxt else ""
        typer.echo(f"  очередь: {q['queued']}{when}")
        views = "нет данных" if an["views"] is None else str(an["views"])
        typer.echo(
            f"  за {an['days']} дн.: Reels {an['reels']}, просмотры {views}, "
            f"лайки {an['likes'] if an['likes'] is not None else 'нет данных'}"
        )
        w = a["warmup"]
        if w:
            typer.echo(
                f"  прогрев: {w['day']} из {w['days']}, сегодня {w['used_today']} из "
                f"{w['cap_today']}"
            )
=======
>>>>>>> origin/main
