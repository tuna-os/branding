#!/usr/bin/env python3
"""Build app-icon/ from the Noto Emoji fish (U+1F41F).

Inputs (not stored here):
  --svg   googlefonts/noto-emoji 2D/svg/emoji_u1f41f.svg   (Apache-2.0)
  --font  Noto Emoji variable font, NotoEmoji[wght].ttf    (SIL OFL 1.1)
Needs fontTools, Pillow and rsvg-convert. Outputs, under app-icon/:
  fish.svg            the colour emoji, byte for byte
  fish-symbolic.svg   one-colour outline of the glyph for panels (16x16)
  png/fish-N.png      N in SIZES
  fish.ico, fish.icns
and app-icon/SHA256SUMS.
"""

import argparse
import hashlib
import shutil
import subprocess
from pathlib import Path

SIZES = (16, 22, 24, 32, 48, 64, 96, 128, 192, 256, 512)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
FISH = 0x1F41F
OUT = Path(__file__).resolve().parents[1] / "app-icon"


def symbolic(font_path):
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib import TTFont

    font = TTFont(font_path)
    glyphs = font.getGlyphSet()
    name = font.getBestCmap()[FISH]
    bounds = BoundsPen(glyphs)
    glyphs[name].draw(bounds)
    x0, y0, x1, y1 = bounds.bounds
    scale = 14 / max(x1 - x0, y1 - y0)
    # Font y points up, SVG y points down; centre the outline in 16x16.
    dx = (16 - (x1 - x0) * scale) / 2 - x0 * scale
    dy = (16 + (y1 - y0) * scale) / 2 + y0 * scale
    path = SVGPathPen(glyphs, ntos=lambda v: f"{v:.3f}".rstrip("0").rstrip("."))
    glyphs[name].draw(TransformPen(path, (scale, 0, 0, -scale, dx, dy)))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!-- U+1F41F FISH, one-colour outline of the glyph in Noto Emoji (SIL OFL 1.1), "
        "scaled to 16x16. Recolour with fill. -->\n"
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">\n'
        f'  <path fill="#2e3436" fill-rule="nonzero" d="{path.getCommands()}"/>\n'
        "</svg>\n"
    )


def write_sums(out):
    """Write out/SHA256SUMS listing every other file under out, recursively."""
    sums = [
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out).as_posix()}"
        for p in sorted(out.rglob("*"))
        if p.is_file() and p.name != "SHA256SUMS"
    ]
    (out / "SHA256SUMS").write_text("\n".join(sums) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--svg", required=True, type=Path)
    ap.add_argument("--font", required=True, type=Path)
    args = ap.parse_args()
    from PIL import Image

    (OUT / "png").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(args.svg, OUT / "fish.svg")
    (OUT / "fish-symbolic.svg").write_text(symbolic(args.font))
    for size in SIZES:
        subprocess.run(
            [
                "rsvg-convert",
                "-w",
                str(size),
                "-h",
                str(size),
                "-o",
                str(OUT / f"png/fish-{size}.png"),
                str(OUT / "fish.svg"),
            ],
            check=True,
        )
    big = Image.open(OUT / "png/fish-512.png").convert("RGBA")
    big.save(OUT / "fish.ico", sizes=[(s, s) for s in ICO_SIZES])
    big.save(
        OUT / "fish.icns", sizes=[(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512)]
    )
    write_sums(OUT)


if __name__ == "__main__":
    main()
