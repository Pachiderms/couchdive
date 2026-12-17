"""Images de débogage : la capture envoyée au modèle, avec la cible dessinée.

Active avec `debug.save_clicks: true` (config.yaml). Un fichier PNG par clic dans
`debug.dir` (logs/debug par défaut) : croix rouge = point du modèle, orange =
après le zoom, vert = point cliqué (après aimantation UIA), cadre bleu = zone du zoom.
"""

from __future__ import annotations

import time
from pathlib import Path

from PIL import Image, ImageDraw

COLORS = {"modele": (230, 40, 40), "zoom": (255, 150, 0), "clic": (20, 190, 60),
          "verite": (20, 190, 60), "cadre": (40, 120, 255)}


def draw_cross(draw: ImageDraw.ImageDraw, x: float, y: float, color, size: int = 9,
               width: int = 2) -> None:
    draw.line((x - size, y, x + size, y), fill=color, width=width)
    draw.line((x, y - size, x, y + size), fill=color, width=width)
    draw.ellipse((x - size, y - size, x + size, y + size), outline=color, width=1)


def annotate(img: Image.Image, marks: list[tuple[float, float, str]],
             boxes: list[tuple[float, float, float, float]] = (),
             lines: list[tuple[float, float, float, float]] = ()) -> Image.Image:
    """Copie de `img` avec des croix (x, y, sorte), des cadres et des segments."""
    out = img.convert("RGB").copy()
    d = ImageDraw.Draw(out)
    for x0, y0, x1, y1 in boxes:
        d.rectangle((x0, y0, x1, y1), outline=COLORS["cadre"], width=2)
    for x0, y0, x1, y1 in lines:
        d.line((x0, y0, x1, y1), fill=(255, 255, 0), width=1)
    for x, y, kind in marks:
        draw_cross(d, x, y, COLORS.get(kind, (255, 0, 255)))
    return out


def save_image(img: Image.Image, directory: str | Path, stem: str) -> Path:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}.png"
    img.save(path)
    return path
