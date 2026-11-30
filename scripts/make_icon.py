"""Иконка ReelsClipper: ``uv run --with pillow python scripts/make_icon.py``.

Pillow нужен только здесь, в зависимости проекта не входит. Результат лежит в
``src/reelsclipper/assets/icon.png`` и ``icon.icns`` и коммитится.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
OUT = Path(__file__).resolve().parent.parent / "src" / "reelsclipper" / "assets"


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=True))  # type: ignore[return-value]


def main() -> None:
    top, bottom = (255, 94, 98), (124, 77, 255)
    grad = Image.new("RGB", (S, S))
    px = grad.load()
    for y in range(S):
        for x in range(S):
            px[x, y] = lerp(top, bottom, (x * 0.35 + y * 0.65) / S)
    mask = Image.new("L", (S, S), 0)
    m = 100  # поле, как у иконок macOS
    ImageDraw.Draw(mask).rounded_rectangle((m, m, S - m, S - m), radius=185, fill=255)
    icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (m, m + 14, S - m, S - m + 14), radius=185, fill=(0, 0, 0, 90)
    )
    icon.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    icon.paste(grad, (0, 0), mask)
    # Широкий исходник (16:9) полупрозрачно за вертикальным Reel (9:16)
    back = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bw, bh = 640, 360
    bx, by = (S - bw) // 2, (S - bh) // 2
    ImageDraw.Draw(back).rounded_rectangle(
        (bx, by, bx + bw, by + bh), radius=40, outline=(255, 255, 255, 110), width=26
    )
    icon.alpha_composite(back)
    d = ImageDraw.Draw(icon)
    w, h = 300, 534
    x0, y0 = (S - w) // 2, (S - h) // 2
    inner = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(inner).rounded_rectangle(
        (x0, y0, x0 + w, y0 + h), radius=46, fill=(255, 255, 255, 60)
    )
    icon.alpha_composite(inner)
    d.rounded_rectangle((x0, y0, x0 + w, y0 + h), radius=46, outline="white", width=34)
    cx, cy = S // 2 + 14, S // 2
    d.polygon([(cx - 62, cy - 82), (cx - 62, cy + 82), (cx + 80, cy)], fill="white")
    OUT.mkdir(parents=True, exist_ok=True)
    icon.save(OUT / "icon.png")
    icon.save(
        OUT / "icon.icns",
        sizes=[(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)],
    )


if __name__ == "__main__":
    main()
