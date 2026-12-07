"""Ресурсы пакета: шрифт субтитров и хука (research.md R4 фичи 002)."""

from __future__ import annotations

from pathlib import Path

FONTS_DIR = Path(__file__).parent / "fonts"
FONT_FILE = FONTS_DIR / "Montserrat-ExtraBold.ttf"
# Имя семейства для ASS (libass ищет шрифт в FONTS_DIR по этому имени).
FONT_FAMILY = "Montserrat ExtraBold"
FONT_SHA256 = "d3ac6a843d3ba6d5cafd44cf39e437055c8aed7e261010f595f57d3c7b3e2c1b"

# Иконка приложения (фича 003, лого E из issue #112): окно, Dock, ReelsClipper.app.
# Все три файла рисует scripts/make_icon.py.
ICON_PNG = Path(__file__).parent / "icon.png"
ICON_ICNS = Path(__file__).parent / "icon.icns"
ICON_ICO = Path(__file__).parent / "icon.ico"  # Windows (ярлык, установщик)
