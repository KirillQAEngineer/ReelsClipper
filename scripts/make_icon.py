"""Иконка ReelsClipper: ``uv run --with pillow python scripts/make_icon.py``.

Серо-чёрный вариант E (issue #112): графитовый скруглённый квадрат, металлическое
кольцо и play. Pillow нужен только здесь, в зависимости проекта не входит.
Результат лежит в ``src/reelsclipper/assets/`` (``icon.png``, ``icon.icns`` для
macOS, ``icon.ico`` для Windows) и коммитится.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
M = 100  # поле, как у иконок macOS
RADIUS = 185
OUT = Path(__file__).resolve().parent.parent / "src" / "reelsclipper" / "assets"

RGB = tuple[int, int, int]


def vgrad(top: RGB, bottom: RGB) -> Image.Image:
    """Вертикальный градиент на весь холст."""
    img = Image.new("RGB", (S, S))
    d = ImageDraw.Draw(img)
    for y in range(S):
        t = y / S
        color = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True))
        d.line([(0, y), (S, y)], fill=color)
    return img


def main() -> None:
    icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # Тень под плашкой
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (M, M + 16, S - M, S - M + 16), radius=RADIUS, fill=(0, 0, 0, 110)
    )
    icon.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(20)))
    # Графитовая плашка с тонкой светлой кромкой
    plate = Image.new("L", (S, S), 0)
    ImageDraw.Draw(plate).rounded_rectangle((M, M, S - M, S - M), radius=RADIUS, fill=255)
    icon.paste(vgrad((50, 50, 54), (8, 8, 10)), (0, 0), plate)
    rim = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        (M, M, S - M, S - M), radius=RADIUS, outline=(255, 255, 255, 40), width=4
    )
    icon.alpha_composite(rim)
    # Металлическое кольцо
    ring = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(ring)
    d.ellipse((250, 250, 774, 774), fill=255)
    d.ellipse((300, 300, 724, 724), fill=0)
    icon.paste(vgrad((250, 250, 252), (110, 110, 118)), (0, 0), ring)
    # Play
    play = Image.new("L", (S, S), 0)
    ImageDraw.Draw(play).polygon([(450, 400), (450, 624), (640, 512)], fill=255)
    icon.paste(vgrad((235, 235, 238), (150, 150, 156)), (0, 0), play)

    OUT.mkdir(parents=True, exist_ok=True)
    icon.save(OUT / "icon.png")
    icon.save(
        OUT / "icon.icns",
        sizes=[(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)],
    )
    icon.save(
        OUT / "icon.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


if __name__ == "__main__":
    main()
