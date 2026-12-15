"""Шаблон публикации: формулы описания и заголовка, проверки (фича 004, R1, R8).

Чистая логика без ввода-вывода. Формула это текст с местами подстановки ``{text}``,
``{hook}``, ``{hashtags}``; ``{{`` и ``}}`` дают буквальные скобки. Ничего, кроме простой
замены, формула не умеет: так её безопасно писать руками в окне.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from reelsclipper.core.caption import fit_text, normalize_hashtags
from reelsclipper.models import (
    CAPTION_MAX_CHARS,
    HASHTAGS_MAX,
    HOOK_MAX_CHARS,
    HOOK_MAX_WORDS,
    MENTIONS_MAX,
    Backdrop,
    CoverStyle,
    TemplateBody,
)

FILM_PLACEHOLDERS = ("film", "year", "genre", "plot")
PLACEHOLDERS = ("text", "hook", "hashtags", *FILM_PLACEHOLDERS)
STANDARD_NAME = "Стандартный"
MIN_CONTRAST = 3.0
_TOKEN = re.compile(r"\{\{|\}\}|\{([^{}]*)\}|[{}]")
_HASHTAG = re.compile(r"(?<!\w)#\w+")
_MENTION = re.compile(r"(?<!\w)@\w+")
_EDGE = " \t\n.,;:!?…-—«»\"'()"


class TemplateError(ValueError):
    """Ошибка формулы или шаблона; ``field`` это поле формы, к которому она относится."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field


@dataclass(frozen=True)
class Issue:
    field: str
    message: str


@dataclass
class Check:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


Part = tuple[str, bool]  # (текст, это место подстановки)

# Спинтакс (A1): группа ``{вариант1|вариант2}``; выбор делает ``SpinChooser``.
SpinChooser = Callable[[str, Sequence[str]], int]


def _match_brace(s: str, i: int) -> int:
    """Индекс ``}``, закрывающей ``{`` в позиции ``i``; -1, если пары нет."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    return -1


def _split_top(inner: str) -> list[str]:
    parts: list[str] = []
    depth = start = 0
    for j, ch in enumerate(inner):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "|" and depth == 0:
            parts.append(inner[start:j])
            start = j + 1
    parts.append(inner[start:])
    return parts


def group_key(inner: str) -> str:
    """Стабильный ключ группы: хэш её текста (меняется вместе с вариантами)."""
    return hashlib.sha1(inner.encode()).hexdigest()[:12]


def expand_spintax(formula: str, choose: SpinChooser, fld: str = "") -> str:
    """Раскрывает группы ``{a|b|{c|d}}``; ``{text}``, ``{{`` и ``}}`` остаются как есть.

    Группа это ``{...}`` с ``|`` на верхнем уровне. Пустой вариант это ошибка.
    """
    out: list[str] = []
    i = 0
    while i < len(formula):
        if formula[i] != "{":
            out.append(formula[i])
            i += 1
            continue
        j = _match_brace(formula, i)
        double = formula.startswith("{{", i)
        if j < 0 and double:  # «{{» это буква «{», дальше ищем группы
            out.append("{{")
            i += 2
            continue
        if j < 0:  # скобка без пары: ошибку выдаст parse_formula
            out.append(formula[i:])
            break
        inner = formula[i + 1 : j]
        alts = _split_top(inner)
        if len(alts) < 2 and double:
            out.append("{{")
            i += 2
            continue
        if len(alts) < 2:
            out.append(formula[i : j + 1])
        else:
            if any(not a.strip() for a in alts):
                raise TemplateError("Пустой вариант в группе {…|…}", fld)
            pick = choose(group_key(inner), alts)
            out.append(expand_spintax(alts[pick], choose, fld))
        i = j + 1
    return "".join(out)


def has_spintax(formula: str) -> bool:
    try:
        return expand_spintax(formula, lambda _k, _o: 0) != formula
    except TemplateError:
        return True


def first_variant(_key: str, _options: Sequence[str]) -> int:
    return 0


def longest_variant(_key: str, options: Sequence[str]) -> int:
    def size(opt: str) -> int:
        try:
            return len(expand_spintax(opt, longest_variant))
        except TemplateError:
            return len(opt)

    return max(range(len(options)), key=lambda n: size(options[n]))


def spin_expansions(formula: str, fld: str = "", limit: int = 200) -> list[str]:
    """Раскрытия, вместе покрывающие каждый вариант каждой группы (для проверки формулы)."""
    forced: dict[str, int] = {}
    todo: list[dict[str, int]] = [{}]
    seen: set[tuple[str, int]] = set()
    out: list[str] = []
    while todo and len(out) < limit:
        forced = todo.pop()
        found: dict[str, int] = {}

        def choose(
            key: str,
            options: Sequence[str],
            forced: dict[str, int] = forced,
            found: dict[str, int] = found,
        ) -> int:
            found[key] = len(options)
            return forced.get(key, 0)

        out.append(expand_spintax(formula, choose, fld))
        for key, n in found.items():
            for idx in range(n):
                if (key, idx) not in seen:
                    seen.add((key, idx))
                    todo.append({**forced, key: idx})
    return out


def parse_formula(formula: str, allowed: Iterable[str] = PLACEHOLDERS, fld: str = "") -> list[Part]:
    """Разбор формулы на куски; неизвестное место подстановки или одинокая скобка → ошибка."""
    allowed = tuple(allowed)
    parts: list[Part] = []
    pos = 0
    for m in _TOKEN.finditer(formula):
        if m.start() > pos:
            parts.append((formula[pos : m.start()], False))
        tok = m.group(0)
        if tok in ("{{", "}}"):
            parts.append((tok[0], False))
        elif tok in ("{", "}"):
            raise TemplateError("Одинокая фигурная скобка: для буквальной пиши {{ или }}", fld)
        else:
            name = (m.group(1) or "").strip()
            if name not in allowed:
                known = ", ".join("{" + a + "}" for a in allowed)
                raise TemplateError(f"Неизвестное место подстановки {tok}, можно: {known}", fld)
            parts.append((name, True))
        pos = m.end()
    if pos < len(formula):
        parts.append((formula[pos:], False))
    return parts


def _literal(parts: list[Part]) -> str:
    return "".join(p for p, is_ph in parts if not is_ph)


def _uses(parts: list[Part], name: str) -> int:
    return sum(1 for p, is_ph in parts if is_ph and p == name)


def _fill(parts: list[Part], values: dict[str, str]) -> str:
    return "".join(values.get(p, "") if is_ph else p for p, is_ph in parts)


_WRAPS = {"(": ")", "[": "]", "«": "»", '"': '"'}


def _drop_empty_wraps(parts: list[Part], values: Mapping[str, str]) -> list[Part]:
    """«({year})» без года не оставляет пустых скобок: убираются скобки вокруг пустого места."""
    out = list(parts)
    for i, (name, is_ph) in enumerate(out):
        if not is_ph or values.get(name) or i == 0 or i + 1 >= len(out):
            continue
        (before, b_ph), (after, a_ph) = out[i - 1], out[i + 1]
        if b_ph or a_ph:
            continue
        opener = before.rstrip()[-1:] if before.rstrip() else ""
        closer = _WRAPS.get(opener)
        if closer and after.lstrip().startswith(closer):
            out[i - 1] = (before.rstrip()[:-1], False)
            out[i + 1] = (after.lstrip()[len(closer) :], False)
    return out


def _tidy(text: str) -> str:
    """Убирает следы пустых подстановок: двойные пробелы, хвосты строк, лишние пустые строки."""
    lines = [re.sub(r"[ \t]{2,}", " ", line).rstrip() for line in text.split("\n")]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return out.strip()


def combine_tags(topic: Iterable[str], fixed: Iterable[str]) -> list[str]:
    """Темы клипа + постоянные хэштеги шаблона; сверх 30 первыми уходят темы с конца."""
    fixed_n = normalize_hashtags(fixed)[:HASHTAGS_MAX]
    tags = normalize_hashtags([*topic, *fixed_n])
    keep = set(fixed_n)
    while len(tags) > HASHTAGS_MAX:
        drop = next(i for i in range(len(tags) - 1, -1, -1) if tags[i] not in keep)
        del tags[drop]
    return tags


def film_values(film: object | None) -> dict[str, str]:
    """Значения {film}, {year}, {genre}, {plot} из фильма задачи; без фильма пусто."""
    if film is None:
        return {}
    year = getattr(film, "year", None)
    return {
        "film": str(getattr(film, "title", "") or ""),
        "year": str(year) if year else "",
        "genre": str(getattr(film, "genre_line", "") or ""),
        "plot": str(getattr(film, "overview", "") or ""),
    }


def _tag(text: str) -> str:
    return re.sub(r"[^\w]", "", text.lower().replace("ё", "е"))


def film_tags(film: object | None) -> list[str]:
    """Хэштеги фильма: название слитно и жанры (#брат2 #боевик #криминал)."""
    if film is None:
        return []
    tags = [_tag(str(getattr(film, "title", "") or ""))]
    tags += [_tag(str(g)) for g in getattr(film, "genres", []) or []]
    return normalize_hashtags(t for t in tags if t)


def uses_film(formula: str) -> bool:
    return re.search(r"\{(" + "|".join(FILM_PLACEHOLDERS) + r")\}", formula) is not None


def render_caption(
    body: TemplateBody,
    text: str,
    hook: str,
    topic_tags: Iterable[str],
    film: Mapping[str, str] | None = None,
    choose: SpinChooser = first_variant,
) -> tuple[str, list[str]]:
    """Описание по формуле в лимитах Instagram. Укорачивается только ``{text}``.

    Группы спинтакса раскрывает ``choose`` (по умолчанию первый вариант).

    ``film`` это значения мест подстановки фильма (:func:`film_values`); пустые места
    убираются вместе с лишними пробелами, скобки вокруг пустого года тоже.
    """
    formula = expand_spintax(body.caption_formula, choose, "caption_formula")
    parts = parse_formula(formula, fld="caption_formula")
    tags = combine_tags(topic_tags, body.hashtags)
    tail = " ".join(f"#{t}" for t in tags)
    values = {name: "" for name in FILM_PLACEHOLDERS}
    values.update(film or {})
    values.update({"hook": hook, "hashtags": tail, "text": "x"})
    parts = _drop_empty_wraps(parts, values)
    uses_text = _uses(parts, "text")
    if uses_text:
        overhead = len(_tidy(_fill(parts, values))) - uses_text
        room = (CAPTION_MAX_CHARS - overhead) // uses_text
        values["text"] = fit_text(text, max(room, 1))
    caption = _tidy(_fill(parts, values))
    if len(caption) > CAPTION_MAX_CHARS:  # постоянные части сами не влезают
        caption = caption[: CAPTION_MAX_CHARS - 1].rstrip() + "…"
    return caption, tags


def _fit_words(text: str, max_words: int, max_chars: int) -> str:
    words: list[str] = []
    for w in text.split():
        candidate = " ".join([*words, w])
        if len(words) >= max_words or len(candidate.strip(_EDGE)) > max_chars:
            break
        words.append(w)
    return " ".join(words).strip(_EDGE)


def render_hook(body: TemplateBody, hook: str, choose: SpinChooser = first_variant) -> str:
    """Заголовок по формуле: постоянный текст + укороченный хук в лимитах 6 слов / 40 символов.

    Пустой хук клипа (владелец стёр) и пустая формула дают пустой заголовок (FR-004a).
    """
    hook = " ".join(hook.split())
    formula = body.hook_formula.strip()
    if not formula or not hook:
        return ""
    parts = parse_formula(
        expand_spintax(formula, choose, "hook_formula"), ("hook",), "hook_formula"
    )
    literal = " ".join(_literal(parts).split())
    if not _uses(parts, "hook"):
        return literal
    budget_words = HOOK_MAX_WORDS - len(literal.split())
    budget_chars = HOOK_MAX_CHARS - len(literal) - (1 if literal else 0)
    short = _fit_words(hook, budget_words, budget_chars) if budget_words > 0 else ""
    return " ".join(_fill(parts, {"hook": short}).split()).strip()


# --- проверки ---------------------------------------------------------------------


def _luminance(color: str) -> float:
    def ch(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def validate_template(body: TemplateBody) -> Check:
    """Ошибки (шаблон не сохраняется) и предупреждения (сохранить можно), FR-005."""
    check = Check()
    try:
        # Проверяется самое длинное раскрытие спинтакса; первое проверено заодно.
        for variant in spin_expansions(body.caption_formula, "caption_formula"):
            parse_formula(variant, fld="caption_formula")
        cparts = parse_formula(
            expand_spintax(body.caption_formula, longest_variant, "caption_formula"),
            fld="caption_formula",
        )
    except TemplateError as exc:
        check.errors.append(Issue("caption_formula", exc.message))
        cparts = []
    try:
        for variant in spin_expansions(body.hook_formula, "hook_formula"):
            parse_formula(variant, ("hook",), "hook_formula")
        hparts = parse_formula(
            expand_spintax(body.hook_formula, longest_variant, "hook_formula"),
            ("hook",),
            "hook_formula",
        )
    except TemplateError as exc:
        check.errors.append(Issue("hook_formula", exc.message))
        hparts = []
    if cparts:
        literal = _literal(cparts)
        tail = " ".join(f"#{t}" for t in body.hashtags) if _uses(cparts, "hashtags") else ""
        if len(_tidy(literal)) + len(tail) > CAPTION_MAX_CHARS:
            check.errors.append(
                Issue(
                    "caption_formula",
                    f"Постоянный текст с хэштегами длиннее {CAPTION_MAX_CHARS} символов",
                )
            )
        if len(_HASHTAG.findall(literal)) + len(body.hashtags) > HASHTAGS_MAX:
            check.errors.append(Issue("hashtags", f"Больше {HASHTAGS_MAX} постоянных хэштегов"))
        if len(_MENTION.findall(literal)) > MENTIONS_MAX:
            check.errors.append(
                Issue("caption_formula", f"Больше {MENTIONS_MAX} упоминаний в постоянном тексте")
            )
        if not _uses(cparts, "text"):
            check.warnings.append(
                Issue("caption_formula", "Нет {text}: описания у всех клипов будут одинаковые")
            )
        repeated = sorted(
            {p for p, is_ph in cparts if is_ph and _uses(cparts, p) > 1 and p != "text"}
        )
        if repeated:
            names = ", ".join("{" + p + "}" for p in repeated)
            check.warnings.append(
                Issue("caption_formula", f"{names} в описании больше одного раза: так задумано?")
            )
        glued = any(a[1] and b[1] for a, b in pairwise(cparts))
        if glued:
            check.warnings.append(
                Issue(
                    "caption_formula",
                    "Места подстановки стоят вплотную, текст склеится: добавь пробел или перенос",
                )
            )
        if any(_uses(cparts, name) for name in FILM_PLACEHOLDERS):
            check.warnings.append(
                Issue(
                    "caption_formula",
                    "{film}, {year}, {genre} и {plot} заполнятся только у задач «Фильм» "
                    "с выбранным фильмом, в остальных будут пустыми",
                )
            )
        if body.hashtags and not _uses(cparts, "hashtags"):
            check.warnings.append(
                Issue("hashtags", "Хэштеги заданы, но в формуле описания нет {hashtags}")
            )
    if hparts:
        if _uses(hparts, "hook") > 1:
            check.errors.append(Issue("hook_formula", "{hook} в заголовке можно один раз"))
        literal = " ".join(_literal(hparts).split())
        if len(literal) > HOOK_MAX_CHARS or len(literal.split()) > HOOK_MAX_WORDS:
            check.errors.append(
                Issue(
                    "hook_formula",
                    f"Постоянная часть заголовка длиннее {HOOK_MAX_WORDS} слов "
                    f"или {HOOK_MAX_CHARS} символов",
                )
            )
    cover = body.cover
    if cover.backdrop != Backdrop.NONE and contrast(cover.text_color, cover.backdrop_color) < (
        MIN_CONTRAST
    ):
        check.warnings.append(Issue("cover", "Текст плохо читается на подложке: мало контраста"))
    return check


def ensure_valid(body: TemplateBody) -> list[Issue]:
    """Бросает ``TemplateError`` по первой ошибке, иначе возвращает предупреждения."""
    check = validate_template(body)
    if check.errors:
        first = check.errors[0]
        raise TemplateError(first.message, first.field)
    return check.warnings


def standard_template(hashtags: Iterable[str] = ()) -> TemplateBody:
    """«Стандартный»: тот же результат, что подготовка фичи 002 (R8)."""
    return TemplateBody(
        caption_formula="{text}\n\n{hashtags}",
        hashtags=normalize_hashtags(hashtags)[:HASHTAGS_MAX],
        hook_formula="{hook}",
        cover=CoverStyle(),
    )
