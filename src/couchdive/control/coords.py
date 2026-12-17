"""Conversion des coordonnées du modèle vers les pixels physiques (fonctions pures)."""

from __future__ import annotations


def model_to_screen(
    x: float, y: float,
    coord_mode: str,
    img_w: int, img_h: int,
    screen_w: int, screen_h: int,
) -> tuple[int, int]:
    if coord_mode == "norm1000":
        fx, fy = x / 1000.0, y / 1000.0
    elif coord_mode == "pixel":
        fx, fy = x / img_w, y / img_h
    else:
        raise ValueError(f"coord_mode inconnu : {coord_mode}")
    fx, fy = min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0)
    return round(fx * (screen_w - 1)), round(fy * (screen_h - 1))


def model_to_desktop(
    x: float, y: float,
    coord_mode: str,
    img_w: int, img_h: int,
    screen_w: int, screen_h: int,
    left: int = 0, top: int = 0,
) -> tuple[int, int]:
    """Comme `model_to_screen`, puis décalage vers le bureau virtuel de Windows.

    `left`, `top` : origine de l'écran capturé dans le bureau virtuel (négative pour
    un écran à gauche ou au-dessus de l'écran principal).
    """
    lx, ly = model_to_screen(x, y, coord_mode, img_w, img_h, screen_w, screen_h)
    return left + lx, top + ly
