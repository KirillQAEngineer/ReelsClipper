# ruff: noqa: E501
"""Язык окна RU/EN (A8): словарь покрывает русский текст окна, перевод по границам слов."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[2] / "src" / "reelsclipper" / "gui" / "static"
CYR = "[А-Яа-яЁё]"


def _fragments() -> set[str]:
    """Русские фрагменты текста из app.js и index.html (без комментариев и кода)."""
    lines = []
    for line in (STATIC / "app.js").read_text(encoding="utf-8").split("\n"):
        s = line.strip()
        if s.startswith(("//", "/*", "*")):
            continue
        lines.append(re.sub(r"\s//\s.*$", "", line))
    text = "\n".join(lines) + "\n" + (STATIC / "index.html").read_text(encoding="utf-8")
    parts = re.split(r"\$\{(?:[^{}]|\{[^{}]*\})*\}|[`\"'<>\n\\]|&[a-z]+;", text)
    out = set()
    for p in parts:
        p = p.strip()
        if re.search(CYR, p) and not re.search(r"/\*|\}|\(\?|а-яё", p):
            out.add(p)
    return out


def _dictionary() -> dict[str, str]:
    src = (STATIC / "i18n_en.js").read_text(encoding="utf-8")
    body = src[src.index("window.RC_EN = ") + len("window.RC_EN = ") :].rstrip().rstrip(";")
    return json.loads(body)  # type: ignore[no-any-return]


def test_dictionary_covers_every_russian_fragment() -> None:
    missing = sorted(_fragments() - set(_dictionary()))
    assert not missing, f"нет перевода для {len(missing)} фрагментов, например: {missing[:5]}"


def test_translations_have_no_cyrillic_except_language_name() -> None:
    bad = [
        (k, v)
        for k, v in _dictionary().items()
        if (re.search(CYR, v) and k != "Русский") or not v.strip()
    ]
    assert not bad, bad[:5]


def _run(snippet: str) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("нужен node")
    script = f"""
const vm = require('vm'), fs = require('fs');
const ctx = {{ window: {{}}, navigator: {{ language: 'en-US' }}, localStorage: {{ getItem: () => 'en' }},
  document: {{ documentElement: {{}}, addEventListener() {{}}, title: '' }}, location: {{ reload() {{}} }},
  MutationObserver: class {{ observe() {{}} disconnect() {{}} }}, confirm() {{}}, alert() {{}} }};
ctx.window = ctx; vm.createContext(ctx);
for (const f of ['i18n_en.js', 'i18n.js']) vm.runInContext(fs.readFileSync({json.dumps(str(STATIC))} + '/' + f, 'utf8'), ctx);
{snippet}
"""
    done = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_translation_respects_word_boundaries() -> None:
    out = _run(
        """
const dict = {"Отмена": "Cancel", "мин": "min", "с": "s", "Задачи": "Jobs"};
const re = ctx.RC_buildRe(dict);
const t = (s) => ctx.RC_tr(s, dict, re);
console.log(JSON.stringify([t("Отмена"), t("Отменаx"), t("5 мин"), t("минимум"), t("5 с"), t("и с тобой"), t("Мои Задачи")]));
"""
    )
    assert json.loads(out) == [
        "Cancel",
        "Отменаx",
        "5 min",
        "минимум",
        "5 s",
        "и с тобой",
        "Мои Jobs",
    ]


def test_real_dictionary_translates_ui_and_keeps_unknown_text() -> None:
    out = _run(
        """
const re = ctx.RC_buildRe(ctx.RC_EN);
const t = (s) => ctx.RC_tr(s, ctx.RC_EN, re);
console.log(JSON.stringify([t("Новая задача"), t("Задача удалена"), t("≈ 5 мин"), t("Совсем неизвестная фраза"), t("Ты")]));
"""
    )
    got = json.loads(out)
    assert got[0] == "New job"
    assert got[1] == "Job deleted"
    assert got[2] == "≈ 5 min"
    assert got[3] == "Совсем неизвестная фраза"
    assert got[4] == "You"
