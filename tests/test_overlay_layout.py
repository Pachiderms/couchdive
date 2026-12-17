"""Panneau de statut de l'overlay : taille ajustée au texte, défilement, « … » (sans Qt)."""

import math

from couchdive.config import load_config
from couchdive.ui.layout import PanelStyle, elide_to_fit, fit_panel, scroll_offset

CHAR_W, LINE_H = 8.0, 18.0


def mono(text: str):
    """Fausse police à chasse fixe : coupe le texte en lignes de `largeur` pixels."""
    def measure(width: float) -> tuple[float, float]:
        per_line = max(int(width // CHAR_W), 1)
        lines = max(math.ceil(len(text) / per_line), 1) if text else 1
        w = min(len(text), per_line) * CHAR_W
        return w, lines * LINE_H
    return measure


STYLE = PanelStyle(min_width=420, min_height=34, max_width_ratio=0.6,
                   max_height_ratio=0.4, padding=8, bottom_margin=36)


def test_texte_court_taille_minimale():
    p = fit_panel(2560, 1440, mono("Prêt"), STYLE)
    assert (p.width, p.height) == (420, 34)
    assert p.overflow == 0
    assert p.x == (2560 - 420) / 2                 # centré
    assert p.y == 1440 - 36 - 34                   # en bas, avec la marge


def test_texte_moyen_elargit_sur_une_ligne():
    text = "x" * 100                               # 800 px < max 1536 - 16
    p = fit_panel(2560, 1440, mono(text), STYLE)
    assert p.width == 800 + 16 and p.height == 34
    assert p.overflow == 0


def test_texte_long_plusieurs_lignes_jusqu_au_maximum():
    text = "x" * 1000
    p = fit_panel(2560, 1440, mono(text), STYLE)
    assert 2560 * 0.6 - CHAR_W <= p.width <= 2560 * 0.6   # largeur plafonnée
    assert p.height > 34 and p.height <= 1440 * 0.4
    assert p.overflow == 0                         # 1000 car. tiennent en 6 lignes


def test_maximum_relatif_a_l_ecran_et_debordement():
    text = "x" * 9000
    grand = fit_panel(2560, 1440, mono(text), STYLE)
    petit = fit_panel(1920, 1080, mono(text), STYLE)
    assert 1920 * 0.6 - CHAR_W <= petit.width <= 1920 * 0.6
    assert petit.height == 1080 * 0.4 and grand.height == 1440 * 0.4
    assert grand.width > petit.width
    assert petit.overflow > grand.overflow > 0
    assert petit.text_height == petit.height - 16


def test_retour_au_minimum_quand_le_texte_raccourcit():
    long = fit_panel(1920, 1080, mono("x" * 3000), STYLE)
    court = fit_panel(1920, 1080, mono("ok"), STYLE)
    assert long.height > court.height == 34 and court.width == 420


def test_ecran_minuscule_minimum_ne_depasse_pas_le_maximum():
    p = fit_panel(400, 60, mono("bonjour"), STYLE)
    assert p.width <= 400 * 0.6 and p.height <= 60 * 0.4
    assert p.y >= 0


def test_defilement_pause_descente_pause_retour():
    kw = dict(overflow=100, speed=50, pause_s=1.0)  # descente de 2 s, cycle de 4 s
    assert scroll_offset(0.5, **kw) == 0
    assert scroll_offset(2.0, **kw) == 50
    assert scroll_offset(3.5, **kw) == 100
    assert scroll_offset(4.2, **kw) == 0           # retour en haut
    assert scroll_offset(10, overflow=0) == 0       # rien ne déborde


def test_elide_coupe_sur_un_espace_avec_points():
    text = "un deux trois quatre cinq six sept huit"
    out = elide_to_fit(text, lambda s: len(s) <= 20)
    assert out.endswith("…") and len(out) <= 20
    assert text.startswith(out[:-1])
    assert not out[:-1].endswith(" ")
    assert elide_to_fit("court", lambda s: len(s) <= 20) == "court"


def test_reglages_config_yaml():
    o = load_config("config.yaml").overlay
    assert o.status_overflow in ("scroll", "ellipsis")
    assert 0 < o.status_max_width_ratio <= 1 and 0 < o.status_max_height_ratio <= 1
