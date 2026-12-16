"""Conversion des coordonnées du modèle vers les pixels physiques de l'écran (fonctions pures)."""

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
