"""Иконка ReelsClipper: ``uv run --with pillow python scripts/make_icon.py``.

Вариант «Stripes» (issue «Новая иконка», выбор Кирилла 18.12): тёмный
скруглённый квадрат и play из пяти полос цвета ретро-футуризма с фиолетовым
свечением. Pillow нужен только здесь, в зависимости проекта не входит.
Результат лежит в ``src/reelsclipper/assets/`` (``icon.png``, ``icon.icns`` для
macOS, ``icon.ico`` для Windows) и коммитится.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

S = 1024
M = 100  # поле, как у иконок macOS
RADIUS = 185
OUT = Path(__file__).resolve().parent.parent / "src" / "reelsclipper" / "assets"

RGB = tuple[int, int, int]
STRIPES: tuple[RGB, ...] = (
    (255, 122, 217),
    (255, 143, 107),
    (255, 211, 107),
    (141, 255, 176),
    (107, 230, 255),
)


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
    # Тёмная фиолетово-чёрная плашка
    plate = Image.new("L", (S, S), 0)
    ImageDraw.Draw(plate).rounded_rectangle((M, M, S - M, S - M), radius=RADIUS, fill=255)
    icon.paste(vgrad((21, 10, 51), (5, 3, 14)), (0, 0), plate)

    # Геометрия play и полос заданы в долях плашки (824 px) и переводятся в холст
    k = (S - 2 * M) / 1024

    def pt(x: float, y: float) -> tuple[float, float]:
        return (M + x * k, M + y * k)

    triangle = [pt(340, 230), pt(340, 794), pt(800, 512)]
    # Фиолетовое свечение под play
    glow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(glow).polygon(triangle, fill=255)
    glow = glow.filter(ImageFilter.GaussianBlur(34)).point(lambda v: v * 7 // 10)
    icon.paste(Image.new("RGB", (S, S), (162, 75, 255)), (0, 0), glow)
    # Пять полос (по центру треугольника), обрезанных его краями
    rows = Image.new("L", (S, S), 0)
    rd = ImageDraw.Draw(rows)
    colors = Image.new("RGB", (S, S), (0, 0, 0))
    cd = ImageDraw.Draw(colors)
    for i, color in enumerate(STRIPES):
        y0 = 308 + i * 86
        box = (0, M + y0 * k, S, M + (y0 + 64) * k)
        rd.rectangle(box, fill=255)
        cd.rectangle(box, fill=color)
    tri = Image.new("L", (S * 2, S * 2), 0)  # 2x для сглаживания краёв
    ImageDraw.Draw(tri).polygon([(x * 2, y * 2) for x, y in triangle], fill=255)
    tri = tri.resize((S, S), Image.LANCZOS)
    icon.paste(colors, (0, 0), ImageChops.multiply(rows, tri))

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
