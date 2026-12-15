"""Сервис шаблонов публикаций для CLI и окна (фича 004, research.md R4, R6, R7).

Хранение в ``store.py``, чистая логика в ``core/template.py``. Здесь сценарии: «Стандартный»
по требованию, проверка и сохранение, снимок шаблона в задаче и его применение.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from reelsclipper.config import Settings
from reelsclipper.core.template import (
    STANDARD_NAME,
    Issue,
    TemplateError,
    ensure_valid,
    standard_template,
    validate_template,
)
from reelsclipper.models import (
    Job,
    PublicationStatus,
    PublicationTemplate,
    TemplateBody,
    TemplateSnapshot,
)
from reelsclipper.spintax import clip_chooser
from reelsclipper.stages import atomic_write_json, read_json
from reelsclipper.store import (
    INFLIGHT,
    BrokenTemplate,
    Store,
    TemplateConflict,
    TemplateNotFound,
)

EXIT_ARGS = 2


class TemplatesError(Exception):
    """Ошибка для человека: одна фраза и поле формы, если оно есть."""

    def __init__(self, message: str, field: str | None = None, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.field = field
        self.status = status
        self.code = EXIT_ARGS


def snapshot_path(job: Job) -> Path:
    return job.job_dir / "publish" / "template.json"


def legacy_snapshot(settings: Settings) -> TemplateSnapshot:
    """Задачи до фичи 004 собираются по «Стандартному» с хэштегами из настроек (FR-021)."""
    body = standard_template(settings.hashtags)
    return TemplateSnapshot.model_validate(body.model_dump() | {"name": STANDARD_NAME})


def load_snapshot(job: Job, settings: Settings) -> TemplateSnapshot:
    path = snapshot_path(job)
    if path.exists():
        return TemplateSnapshot.model_validate(read_json(path))
    return legacy_snapshot(settings)


# --- шаблоны --------------------------------------------------------------------------


def ensure_templates(store: Store, settings: Settings, account_key: str | None = None) -> str:
    """У аккаунта всегда есть хотя бы «Стандартный» (основной). Возвращает ключ аккаунта."""
    key = account_key or store.current_account_key()
    if not store.list_template_rows(key):
        body = standard_template(settings.hashtags)
        store.save_template(
            PublicationTemplate.model_validate(
                body.model_dump() | {"name": STANDARD_NAME, "account_key": key, "is_default": True}
            )
        )
    return key


def issues(items: list[Issue]) -> list[dict[str, str]]:
    return [{"field": i.field, "message": i.message} for i in items]


def view(tpl: PublicationTemplate, jobs: int = 0) -> dict[str, Any]:
    data = tpl.model_dump(mode="json")
    data["jobs"] = jobs
    data["warnings"] = issues(validate_template(tpl.body()).warnings)
    data["broken"] = False
    return data


def list_views(store: Store, settings: Settings) -> dict[str, Any]:
    """Шаблоны по аккаунтам: текущий первым, остальные группой «Другие аккаунты» (US5)."""
    current = ensure_templates(store, settings)
    counts = store.template_job_counts()
    keys = [current, *[k for k in store.account_keys() if k != current]]
    accounts = []
    for key in keys:
        items: list[dict[str, Any]] = []
        for row in store.list_template_rows(key):
            try:
                items.append(view(store._template(row), counts.get(row["id"], 0)))
            except BrokenTemplate as exc:
                items.append(
                    {
                        "id": row["id"],
                        "account_key": key,
                        "name": row["name"],
                        "is_default": bool(row["is_default"]),
                        "broken": True,
                        "error": str(exc),
                    }
                )
        accounts.append({"key": key, "current": key == current, "templates": items})
    return {"account_key": current, "accounts": accounts}


def get(store: Store, ref: int | str, account_key: str | None = None) -> PublicationTemplate:
    """Шаблон по id или имени (в аккаунте ``account_key`` или текущем)."""
    try:
        if isinstance(ref, int) or str(ref).isdigit():
            return store.get_template(int(ref))
        found = store.find_template(account_key or store.current_account_key(), str(ref))
    except TemplateNotFound as exc:
        raise TemplatesError(str(exc), status=404) from None
    except BrokenTemplate as exc:
        raise TemplatesError(str(exc), status=409) from None
    if found is None:
        raise TemplatesError(f"Шаблон не найден: {ref}", status=404)
    return found


def parse_body(data: dict[str, Any], base: TemplateBody | None = None) -> TemplateBody:
    """Тело шаблона из словаря (поля поверх ``base``) с понятной ошибкой валидации."""
    merged = (base or TemplateBody()).model_dump()
    for key in ("caption_formula", "hashtags", "hook_formula"):
        if key in data and data[key] is not None:
            merged[key] = data[key]
    if isinstance(data.get("cover"), dict):
        merged["cover"] = merged["cover"] | data["cover"]
    if isinstance(data.get("subs"), dict):
        merged["subs"] = merged["subs"] | data["subs"]
    if isinstance(data.get("banners"), list):
        merged["banners"] = data["banners"]
    if isinstance(merged.get("hashtags"), str):
        merged["hashtags"] = merged["hashtags"].replace(",", " ").split()
    if isinstance(merged.get("hashtags"), list):
        from reelsclipper.core.caption import normalize_hashtags

        merged["hashtags"] = normalize_hashtags(str(t) for t in merged["hashtags"])
    try:
        return TemplateBody.model_validate(merged)
    except ValidationError as exc:
        first = exc.errors()[0]
        fld = ".".join(str(x) for x in first["loc"]) or None
        msg = first["msg"]
        raise TemplatesError(f"Неверное значение: {msg}", fld) from None


def save(
    store: Store,
    settings: Settings,
    data: dict[str, Any],
    template_id: int | None = None,
) -> tuple[PublicationTemplate, list[Issue]]:
    """Создаёт или обновляет шаблон с проверкой (FR-005); возвращает и предупреждения."""
    current = get(store, template_id) if template_id is not None else None
    base: TemplateBody | None = current.body() if current else None
    if current is None and data.get("from") is not None:
        base = get(store, data["from"]).body()
    body = parse_body(data, base)
    try:
        warnings = ensure_valid(body)
    except TemplateError as exc:
        raise TemplatesError(exc.message, exc.field) from None
    name = data.get("name") if data.get("name") is not None else (current.name if current else "")
    if not str(name).strip():
        raise TemplatesError("Назови шаблон", "name")
    meta: dict[str, Any] = {"name": name}
    if current is not None:
        meta |= {
            "id": current.id,
            "account_key": current.account_key,
            "is_default": current.is_default,
            "version": current.version,
            "created_at": current.created_at,
        }
    else:
        meta["account_key"] = ensure_templates(store, settings, data.get("account_key"))
    try:
        tpl = store.save_template(PublicationTemplate.model_validate(body.model_dump() | meta))
    except TemplateConflict as exc:
        raise TemplatesError(str(exc), exc.field, 409) from None
    except ValueError as exc:
        raise TemplatesError(str(exc), "name") from None
    return tpl, warnings


def copy(store: Store, settings: Settings, ref: int | str, name: str) -> PublicationTemplate:
    src = get(store, ref)
    tpl, _ = save(store, settings, {"name": name, "from": src.id, "account_key": src.account_key})
    return tpl


def rename(store: Store, settings: Settings, ref: int | str, name: str) -> PublicationTemplate:
    tpl, _ = save(store, settings, {"name": name}, get(store, ref).id)
    return tpl


def delete(store: Store, ref: int | str) -> None:
    tpl = get(store, ref)
    try:
        store.delete_template(tpl.id or 0)
    except TemplateConflict as exc:
        raise TemplatesError(str(exc), status=409) from None


def set_default(store: Store, ref: int | str) -> PublicationTemplate:
    return store.set_default_template(get(store, ref).id or 0)


# --- шаблон задачи (US3) --------------------------------------------------------------


def resolve_for_job(store: Store, settings: Settings, job: Job) -> PublicationTemplate:
    """Выбранный шаблон задачи; удалённый или не выбранный → основной аккаунта (FR-018)."""
    if job.template_id is not None:
        try:
            tpl = store.get_template(job.template_id)
            if tpl.account_key == job.account_key:
                return tpl
        except TemplateNotFound:
            pass
    key = ensure_templates(store, settings, job.account_key)
    default = store.default_template(key)
    assert default is not None
    return default


def make_snapshot(tpl: PublicationTemplate) -> TemplateSnapshot:
    return TemplateSnapshot.model_validate(
        tpl.body().model_dump()
        | {
            "template_id": tpl.id,
            "version": tpl.version,
            "account_key": tpl.account_key,
            "name": tpl.name,
        }
    )


def rebind_orphan(store: Store, job: Job) -> Job:
    """Аккаунт задачи удалили, пока она обрабатывалась: задача переходит к основному.

    До снимка шаблона: ключ аккаунта задачи становится ключом основного, выбранный шаблон
    сбрасывается (возьмётся основной шаблон основного аккаунта), у своего ролика из
    ``upload.json`` убирается удалённый аккаунт. Иначе Reel ушёл бы в основной аккаунт,
    а описание собралось бы по шаблону удалённого. После снимка задача не трогается:
    её Reels уже в плане или ждут решения владельца (``accounts.remove``).
    """
    from reelsclipper import uploads

    if snapshot_path(job).exists():
        return job
    options = uploads.load_options(job)
    if (
        options is not None
        and options.account_id is not None
        and store.get_account(options.account_id) is None
    ):
        options = options.model_copy(update={"account_id": None})
        atomic_write_json(job.job_dir / uploads.OPTIONS_FILE, options)
    live = {a.account_key for a in store.list_accounts()}
    if job.account_key.startswith("ig:") and job.account_key not in live:
        job = store.update_job(job.id, account_key=store.current_account_key(), template_id=None)
    return job


def ensure_snapshot(store: Store, settings: Settings, job: Job) -> TemplateSnapshot:
    """Снимок перед подготовкой: есть → он; задача до фичи 004 → «Стандартный» (R4, FR-021)."""
    path = snapshot_path(job)
    if path.exists():
        return TemplateSnapshot.model_validate(read_json(path))
    if (job.job_dir / "publish" / "captions.json").exists():
        snap = legacy_snapshot(settings)
    else:
        snap = make_snapshot(resolve_for_job(store, settings, job))
    atomic_write_json(path, snap)
    return snap


@dataclass
class JobTemplateState:
    template_id: int | None
    name: str
    version: int
    current_version: int | None
    outdated: bool
    deleted: bool
    choices: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.template_id,
            "name": self.name,
            "version": self.version,
            "current_version": self.current_version,
            "outdated": self.outdated,
            "deleted": self.deleted,
            "choices": self.choices,
        }


def job_state(store: Store, settings: Settings, job: Job) -> JobTemplateState:
    """Чем собрана задача и устарел ли снимок (JobView.template)."""
    choices = [
        {"id": t.id, "name": t.name, "is_default": t.is_default}
        for t in _safe_list(store, job.account_key)
    ]
    path = snapshot_path(job)
    if path.exists():
        snap = TemplateSnapshot.model_validate(read_json(path))
        tid, name, version = snap.template_id, snap.name, snap.version
    else:
        tpl = resolve_for_job(store, settings, job)
        tid, name, version = tpl.id, tpl.name, tpl.version
        return JobTemplateState(tid, name, version, version, False, False, choices)
    current: int | None = None
    deleted = tid is None and job.template_id is not None
    if tid is not None:
        try:
            current = store.get_template(tid).version
        except (TemplateNotFound, BrokenTemplate):
            deleted = True
    outdated = (current is not None and current != version) or (
        job.template_id is not None and job.template_id != tid
    )
    return JobTemplateState(tid, name, version, current, outdated, deleted, choices)


def _safe_list(store: Store, key: str) -> list[PublicationTemplate]:
    out = []
    for row in store.list_template_rows(key):
        try:
            out.append(store._template(row))
        except BrokenTemplate:
            continue
    return out


def locked_clips(store: Store, job: Job) -> frozenset[int]:
    """Клипы, которые выложены или выкладываются: их подготовка не трогает (FR-019)."""
    locked = {*INFLIGHT, PublicationStatus.PUBLISHED}
    return frozenset(p.clip_index for p in store.job_publications(job.id) if p.status in locked)


def apply_to_job(
    store: Store, settings: Settings, job: Job, template_ref: int | str | None = None
) -> Job:
    """Выбирает шаблон задачи и пишет новый снимок. Пересборку делает ``prepare`` (R4)."""
    if template_ref is not None:
        tpl = get(store, template_ref, job.account_key)
        if tpl.account_key != job.account_key:
            raise TemplatesError("Шаблон другого аккаунта нельзя применить к этой задаче")
        job = store.update_job(job.id, template_id=tpl.id)
    else:
        tpl = resolve_for_job(store, settings, job)
    atomic_write_json(snapshot_path(job), make_snapshot(tpl))
    return job


# --- предпросмотр (US2, research.md R5) -----------------------------------------------

SAMPLE_TEXT = (
    "Главная ошибка новичков в бизнесе: они боятся просить деньги за свою работу. "
    "А клиенты ценят тех, кто знает себе цену."
)
SAMPLE_HOOK = "Главная ошибка новичков"
SAMPLE_TAGS = ["бизнес", "деньги"]
# Пример фильма для предпросмотра {film}, {year}, {genre}, {plot}, пока фильм не выбран.
SAMPLE_FILM = {
    "film": "Однажды в Голливуде",
    "year": "2019",
    "genre": "Комедия, драма",
    "plot": "Актёр и его дублёр пытаются удержаться в Голливуде конца 60-х.",
}
PREVIEW_KEEP = 200
SAMPLES_MAX = 30


def preview_dir(settings: Settings) -> Path:
    work = settings.data_dir / "preview"
    fonts = work / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    from reelsclipper.assets import FONT_FILE

    target = fonts / FONT_FILE.name
    if not target.exists():
        import shutil

        shutil.copyfile(FONT_FILE, target)
    return work


def sample_frame(settings: Settings) -> Path:
    """Встроенный образец кадра 1080×1920: градиент и силуэт, без чужих прав (T001)."""
    path = preview_dir(settings) / "sample.jpg"
    if path.exists():
        return path
    import cv2
    import numpy as np

    h, w = 1920, 1080
    t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top, bottom = np.array([120, 70, 40]), np.array([60, 30, 90])  # BGR
    img = (top * (1 - t)[..., None] + bottom * t[..., None]).repeat(w, axis=1)
    img = np.ascontiguousarray(img.astype(np.uint8))
    cv2.circle(img, (w // 2, 820), 190, (200, 185, 170), -1, lineType=cv2.LINE_AA)
    cv2.ellipse(img, (w // 2, 1500), (380, 420), 0, 180, 360, (200, 185, 170), -1, cv2.LINE_AA)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return path


def samples(store: Store, settings: Settings) -> list[dict[str, Any]]:
    """Клипы готовых задач для примера предпросмотра и встроенный образец (FR-010)."""
    from reelsclipper.stages.prepare import load_captions

    out: list[dict[str, Any]] = []
    for job in store.list_jobs(limit=20):
        if not (job.job_dir / "publish" / "captions.json").exists():
            continue
        for entry in load_captions(job).clips:
            out.append({"job_id": job.id, "clip": entry.index, "hook": entry.hook})
            if len(out) >= SAMPLES_MAX:
                return [*out, {"sample": True}]
    return [*out, {"sample": True}]


def clip_tags(job: Job, own: list[str] | None) -> list[str]:
    """Хэштеги клипа для ``{hashtags}``: свои хэштеги владельца и теги фильма задачи.

    Темы, которые модель придумала по речи, не используются (решение владельца 2026-12-01):
    на фильмах они часто мимо. Постоянные хэштеги шаблона добавляет :func:`render_caption`.
    """
    from reelsclipper import films
    from reelsclipper.core.caption import normalize_hashtags
    from reelsclipper.core.template import film_tags
    from reelsclipper.models import ContentType

    tags = list(own or [])
    if job.content_type == ContentType.FILM:
        tags += film_tags(films.load_film(job))
    return normalize_hashtags(tags)


def job_film_values(job: Job) -> dict[str, str]:
    """Значения мест подстановки фильма для задачи «Фильм» с подтверждённым фильмом."""
    from reelsclipper import films
    from reelsclipper.core.template import film_values
    from reelsclipper.models import ContentType

    if job.content_type != ContentType.FILM:
        return {}
    return film_values(films.load_film(job))


def _clip_source(store: Store, job_id: str, clip: int) -> tuple[Path, str, str, list[str]]:
    from reelsclipper.stages.metadata import load_meta
    from reelsclipper.stages.prepare import load_captions

    try:
        job = store.get_job(job_id)
    except Exception:
        raise TemplatesError("Задача для примера не найдена", status=404) from None
    entry = load_captions(job).get(clip)
    if entry is None:
        raise TemplatesError(f"Клипа {clip} нет в подготовленной задаче", status=404)
    src = job.job_dir / load_meta(job, clip)["file"]
    if not src.exists():
        raise TemplatesError("Файл клипа не найден", status=404)
    return src, entry.text, entry.hook, clip_tags(job, entry.hashtags if entry.own_tags else [])


def _trim_cache(work: Path) -> None:
    files = sorted(work.glob("cover_*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[PREVIEW_KEEP:]:
        old.unlink(missing_ok=True)


def render_cover_image(
    settings: Settings, ffmpeg: Any, src: Path, at_s: float, hook: str, body: TemplateBody
) -> Path:
    """JPEG обложки с заголовком в кэше ``data_dir/preview`` (ключ: входы, R5)."""
    import hashlib

    from reelsclipper.assets import FONT_FAMILY, FONT_SHA256
    from reelsclipper.core.subtitles import build_ass

    work = preview_dir(settings)
    ass = build_ass([], hook, FONT_FAMILY, body.cover)
    st = src.stat()
    key = hashlib.sha256(
        "\0".join(
            [str(src.resolve()), str(st.st_mtime_ns), f"{at_s:.2f}", ass, FONT_SHA256]
        ).encode("utf-8")
    ).hexdigest()[:32]
    dest = work / f"cover_{key}.jpg"
    if dest.exists():
        return dest
    ass_name = f"preview_{key}.ass"
    (work / ass_name).write_text(ass, encoding="utf-8")
    try:
        ffmpeg.render_cover(src, at_s, ass_name, work, dest)
    finally:
        (work / ass_name).unlink(missing_ok=True)
    if not dest.exists():
        raise TemplatesError("Не удалось снять кадр обложки: момент за концом клипа?", status=422)
    _trim_cache(work)
    return dest


def preview(store: Store, settings: Settings, ffmpeg: Any, data: dict[str, Any]) -> dict[str, Any]:
    """Полная публикация по черновику шаблона: описание, заголовок, счётчики, обложка."""
    from reelsclipper.core.caption import caption_problems
    from reelsclipper.core.template import has_spintax, render_caption, render_hook
    from reelsclipper.spintax import sample_choosers

    raw = data.get("template")
    body = parse_body(raw if isinstance(raw, dict) else {})
    check = validate_template(body)
    still = not (data.get("job_id") and data.get("clip") is not None)
    if not still:
        src, text, hook_raw, topic = _clip_source(store, str(data["job_id"]), int(data["clip"]))
        film = job_film_values(store.get_job(str(data["job_id"]))) or SAMPLE_FILM
    else:
        src, text, hook_raw, topic = sample_frame(settings), SAMPLE_TEXT, SAMPLE_HOOK, SAMPLE_TAGS
        film = SAMPLE_FILM
    if check.errors:
        return {
            "caption": "",
            "hook": "",
            "counts": {"chars": 0, "hashtags": 0, "mentions": 0},
            "problems": issues(check.errors),
            "warnings": issues(check.warnings),
            "cover": None,
        }
    # Спинтакс (#132): основной образец и ещё два других раскрытия формулы.
    samples = sample_choosers(3)
    hook = render_hook(body, hook_raw, samples[0])
    caption, tags = render_caption(body, text, hook, topic, film, samples[0])
    variants = []
    if has_spintax(body.caption_formula) or has_spintax(body.hook_formula):
        for choose in samples[1:]:
            h = render_hook(body, hook_raw, choose)
            variants.append(
                {"hook": h, "caption": render_caption(body, text, h, topic, film, choose)[0]}
            )
    at_s = (
        0.0  # образец это одна картинка
        if still
        else float(data["cover_at_s"])
        if data.get("cover_at_s") is not None
        else body.cover.thumb_offset_ms / 1000
    )
    cover = render_cover_image(settings, ffmpeg, src, at_s, hook, body)
    return {
        "caption": caption,
        "hook": hook,
        "hashtags": tags,
        "variants": variants,
        "counts": {
            "chars": len(caption),
            "hashtags": len(re.findall(r"(?<!\w)#\w+", caption)),
            "mentions": len(re.findall(r"(?<!\w)@\w+", caption)),
        },
        "problems": [{"field": "caption", "message": p} for p in caption_problems(caption)],
        "warnings": issues(check.warnings),
        "cover": cover.name,
    }


def job_cover_preview(
    store: Store, settings: Settings, ffmpeg: Any, job: Job, clip: int, at_s: float
) -> Path:
    """Кадр обложки Reel в момент ``at_s`` с заголовком по снимку задачи (US7, ручной момент)."""
    from reelsclipper.core.template import render_hook

    src, _text, hook_raw, _tags = _clip_source(store, job.id, clip)
    snap = load_snapshot(job, settings)
    return render_cover_image(settings, ffmpeg, src, at_s, render_hook(snap, hook_raw), snap)


def job_caption_preview(
    store: Store,
    settings: Settings,
    job: Job,
    clip: int,
    hook: str,
    text: str,
    tags: list[str],
) -> dict[str, Any]:
    """Итоговые заголовок и описание Reel по снимку шаблона задачи (редактор Reel)."""
    from reelsclipper.core.caption import caption_problems, normalize_hashtags
    from reelsclipper.core.template import render_caption, render_hook

    _clip_source(store, job.id, clip)  # 404, если клипа нет
    snap = load_snapshot(job, settings)
    chooser_h = clip_chooser(store, job.account_key, job.id, clip, "hook", readonly=True)
    chooser_c = clip_chooser(store, job.account_key, job.id, clip, "caption", readonly=True)
    final_hook = render_hook(snap, hook, chooser_h)
    caption, out_tags = render_caption(
        snap,
        text,
        final_hook,
        clip_tags(job, normalize_hashtags(tags)),
        job_film_values(job),
        chooser_c,
    )
    return {
        "hook": final_hook,
        "caption": caption,
        "hashtags": out_tags,
        "counts": {
            "chars": len(caption),
            "hashtags": len(re.findall(r"(?<!\w)#\w+", caption)),
        },
        "problems": [{"field": "caption", "message": p} for p in caption_problems(caption)],
    }
