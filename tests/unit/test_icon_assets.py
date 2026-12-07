"""Иконка приложения в трёх форматах лежит в пакете (issue #112)."""

from __future__ import annotations

from reelsclipper.assets import ICON_ICNS, ICON_ICO, ICON_PNG


def test_icon_files_have_valid_signatures() -> None:
    assert ICON_PNG.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert ICON_ICNS.read_bytes()[:4] == b"icns"
    assert ICON_ICO.read_bytes()[:4] == b"\x00\x00\x01\x00"
