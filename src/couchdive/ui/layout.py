"""Taille et défilement du panneau de statut de l'overlay (logique pure, sans Qt).

Le panneau grandit avec le texte (réponse de l'agent, confirmation…) jusqu'à un
maximum relatif à l'écran qui l'affiche ; au-delà, le texte défile tout seul ou
est coupé avec « … ». L'overlay est transparent aux clics : on ne peut pas faire
défiler à la souris, d'où le défilement automatique.

La mesure du texte est injectée (`measure(largeur) -> (largeur, hauteur)` du texte
coupé en lignes à cette largeur) : Qt la fournit dans `ui/overlay.py`, les tests
une fausse police à chasse fixe.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

Measure = Callable[[float], tuple[float, float]]


@dataclass(frozen=True)
class PanelStyle:
    """Réglages du panneau, en pixels logiques Qt (voir `overlay` dans config.yaml)."""

    min_width: float = 420
    min_height: float = 34
    max_width_ratio: float = 0.6     # part de la largeur de l'écran
    max_height_ratio: float = 0.4    # part de la hauteur de l'écran
    padding: float = 8
    bottom_margin: float = 36


@dataclass(frozen=True)
class Panel:
    x: float
    y: float
    width: float
    height: float
    text_width: float     # zone de texte (sans les marges)
    text_height: float    # hauteur visible du texte
    content_height: float  # hauteur totale du texte coupé en lignes
    overflow: float       # pixels de texte qui ne tiennent pas (0 : tout tient)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(v, hi))


def fit_panel(screen_w: float, screen_h: float, measure: Measure,
              style: PanelStyle = PanelStyle()) -> Panel:
    """Panneau centré en bas de l'écran, ajusté au texte entre le minimum et le maximum."""
    pad = style.padding
    max_w = max(screen_w * style.max_width_ratio, 2 * pad + 1)
    max_h = max(screen_h * style.max_height_ratio, 2 * pad + 1)
    min_w = min(style.min_width, max_w)
    min_h = min(style.min_height, max_h)

    text_w, text_h = measure(max_w - 2 * pad)
    width = _clamp(text_w + 2 * pad, min_w, max_w)
    height = _clamp(text_h + 2 * pad, min_h, max_h)
    visible_h = height - 2 * pad
    x = (screen_w - width) / 2
    y = max(screen_h - style.bottom_margin - height, 0.0)
    return Panel(x=x, y=y, width=width, height=height,
                 text_width=width - 2 * pad, text_height=visible_h,
                 content_height=text_h, overflow=max(text_h - visible_h, 0.0))


def scroll_offset(elapsed_s: float, overflow: float, speed: float = 40,
                  pause_s: float = 1.5) -> float:
    """Décalage vertical du texte qui déborde : pause en haut, descente lente,
    pause en bas, puis retour en haut et on recommence."""
    if overflow <= 0 or speed <= 0:
        return 0.0
    travel = overflow / speed
    cycle = 2 * pause_s + travel
    t = elapsed_s % cycle if cycle > 0 else 0.0
    if t < pause_s:
        return 0.0
    if t < pause_s + travel:
        return (t - pause_s) * speed
    return overflow


def elide_to_fit(text: str, fits: Callable[[str], bool], ellipsis: str = "…") -> str:
    """Plus long début de `text` (coupé sur un espace si possible) qui tient, suivi de « … »."""
    if fits(text):
        return text
    lo, hi = 0, len(text)
    while lo < hi:                      # plus grand n tel que text[:n] + … tienne
        mid = (lo + hi + 1) // 2
        if fits(text[:mid].rstrip() + ellipsis):
            lo = mid
        else:
            hi = mid - 1
    head = text[:lo]
    cut = head.rfind(" ")
    if cut > lo * 0.6:                  # évite de couper un mot si ça coûte peu
        head = head[:cut]
    return head.rstrip() + ellipsis
