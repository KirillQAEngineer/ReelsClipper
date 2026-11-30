"""Командная строка ``reelsclipper`` (contracts/cli.md)."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path
from typing import NoReturn

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from reelsclipper import __version__
from reelsclipper.adapters.downloader import source_key
from reelsclipper.config import Settings, load_settings
from reelsclipper.core.selection import SelectionError, parse_selection
from reelsclipper.errors import SourceRejected, fmt_duration
from reelsclipper.models import (
    JOB_ID_RE,
    STAGES,
    CandidateList,
    CaptionEntry,
    Captions,
    Job,
    JobMode,
    JobStatus,
    PublicationStatus,
    PublishAsset,
    Stage,
    StageStatus,
    TextSource,
)
from reelsclipper.pipeline import (
    INTERRUPTED,
    LABELS,
    Pipeline,
    PipelineError,
    accept_selection,
    fmt_elapsed,
)
from reelsclipper.stages import Adapters, AwaitingSelection, atomic_write_json, read_json
from reelsclipper.stages.download import check_probe
from reelsclipper.store import JobNotFound, Store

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
            f"  [{r.stage.order + 1}/6] {LABELS[r.stage]:<15} {r.status.value:<8} "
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
