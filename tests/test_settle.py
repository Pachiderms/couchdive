"""Attente de stabilité après une action (perception/settle.py), sans écran."""

import numpy as np
from PIL import Image

from couchdive.perception.settle import (
    SettleParams,
    SettleResult,
    describe,
    dilate,
    gray_thumb,
    region_name,
    wait_for_settle,
)

S = 32
P = SettleParams(min_s=0.3, max_s=2.5, change_wait_s=0.6, poll_s=0.1, stable_polls=2, size=S)


class Clock:
    """Horloge simulée : `wait` avance le temps au lieu de dormir."""

    def __init__(self, stop_at: float | None = None):
        self.t = 0.0
        self.stop_at = stop_at

    def __call__(self) -> float:
        return self.t

    def wait(self, s: float) -> bool:
        self.t += s
        return self.stop_at is not None and self.t >= self.stop_at


def screen(fill=0):
    return np.full((1, S, S), fill, dtype=np.uint8)


def with_box(base, y0, y1, x0, x1, value):
    out = base.copy()
    out[0, y0:y1, x0:x1] = value
    return out


def run(frames_at, perceived, ref, clock=None, p=P):
    """`frames_at(t)` : miniatures visibles à l'instant t."""
    clock = clock or Clock()
    return wait_for_settle(lambda: frames_at(clock.t), perceived, ref, p, clock.wait, clock), clock


def test_ecran_inchange_attend_une_reaction_puis_s_arrete():
    still = screen()
    res, clock = run(lambda t: still, still, still)
    assert res.settled and not res.changed and res.code == "inchange"
    assert 0.6 <= res.seconds <= 0.9                     # change_wait_s, pas le plafond
    assert describe(res).startswith("aucun changement visible")


def test_changement_tardif_est_attendu():
    """L'appli réagit à 0,5 s (après min_s) : l'attente ne s'arrête pas avant."""
    before = screen()
    after = with_box(before, 10, 22, 10, 22, 200)       # zone au centre
    res, _ = run(lambda t: after if t >= 0.5 else before, before, before)
    assert res.settled and res.changed
    assert res.region == "au centre" and res.code == "partiel"
    assert 0.5 <= res.seconds < 1.0
    assert "changement partiel au centre" in describe(res)


def test_animation_en_cours_est_ignoree():
    """Vidéo en lecture avant l'action (zone en haut à gauche) : elle continue,
    l'écran est quand même déclaré stable, sans changement."""
    base = screen()
    perceived = with_box(base, 0, 8, 0, 8, 50)
    ref = with_box(base, 0, 8, 0, 8, 120)

    def frames(t):
        return with_box(base, 0, 8, 0, 8, int(t * 1000) % 250)   # bouge à chaque image

    res, _ = run(frames, perceived, ref)
    assert res.settled and res.changed_frac == 0 and not res.animation_stopped
    assert res.animated_frac > 0


def test_video_mise_en_pause_est_vue():
    """L'action met la vidéo en pause : la zone animée s'arrête."""
    base = screen()
    perceived = with_box(base, 4, 20, 4, 28, 40)
    ref = with_box(base, 4, 20, 4, 28, 140)
    paused = with_box(base, 4, 20, 4, 28, 90)
    res, _ = run(lambda t: paused, perceived, ref)
    assert res.settled and res.animation_stopped and res.changed
    assert res.code == "anim_arretee"
    assert "pause" in describe(res)


def test_video_lancee_bouge_jusqu_au_plafond():
    base = screen()

    def frames(t):
        return with_box(base, 22, 32, 22, 32, (int(t * 10) * 37) % 255)

    res, _ = run(frames, base, base)
    assert not res.settled and res.code == "bouge"
    assert res.seconds >= P.max_s
    assert res.moving_region == "en bas à droite"
    assert "bouge encore" in describe(res)


def test_arret_demande_pendant_l_attente():
    still = screen()
    res, _ = run(lambda t: still, still, still, clock=Clock(stop_at=0.2))
    assert res.stopped and res.code == "arret"


def test_grand_changement_nouvelle_fenetre():
    before, after = screen(0), screen(255)
    res, _ = run(lambda t: after, before, before)
    assert res.code == "grand" and "nouvelle fenêtre" in describe(res)


def test_plusieurs_ecrans_zone_sur_le_second():
    before = np.zeros((2, S, S), dtype=np.uint8)
    after = before.copy()
    after[1, 0:6, 26:32] = 255                          # écran 2, en haut à droite
    res, _ = run(lambda t: after, before, before)
    assert res.region_frame == 1 and res.region == "en haut à droite"
    assert "(écran 2)" in describe(res, "écran 2")


def test_outils():
    m = np.zeros((5, 5), dtype=bool)
    m[2, 2] = True
    assert dilate(m).sum() == 9
    assert region_name(np.zeros((1, 9, 9), dtype=bool)) == (0, "")
    g = gray_thumb(Image.new("RGB", (2560, 1440), (255, 255, 255)), 24)
    assert g.shape == (24, 24) and g.dtype == np.uint8 and g.min() == 255
    assert SettleResult().code == "inchange"
