"""Attente de stabilité après une action, et résultat observé (logique pure).

Problème corrigé : l'agent recapturait l'écran avant qu'il ait réagi (lecture ou
pause d'une vidéo, ouverture d'une fenêtre…). Il voyait encore l'ancien état et
refaisait l'action, ce qui l'annulait.

Principe, sur des miniatures en niveaux de gris (`gray_thumb`) :

1. Avant d'agir, on compare la capture vue par le modèle (`perceived`) à une
   miniature prise juste avant l'exécution (`ref`). Les pixels qui ont bougé
   entre-temps, sans action de l'agent, forment le « masque animé » (vidéo,
   horloge, curseur clignotant). Ils ne comptent pas dans la stabilité : une
   vidéo en lecture ne bloque pas l'attente.
2. Après l'action : délai minimal (`min_s`), puis une miniature toutes les
   `poll_s`. L'écran est stable quand `stable_polls` comparaisons d'affilée ne
   montrent plus de changement hors du masque. Si rien n'a encore changé, on
   attend jusqu'à `change_wait_s` que l'application réagisse. Plafond : `max_s`.
3. Le résultat (`SettleResult`) dit ce qui a changé : part de l'écran, zone,
   animation arrêtée (vidéo mise en pause ?) ou démarrée. `describe()` le met en
   une phrase pour l'historique envoyé au modèle.

`wait_for_settle()` reçoit l'horloge, l'attente et la capture en paramètres :
elle se teste sans écran (tests/test_settle.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
from PIL import Image


@dataclass
class SettleParams:
    min_s: float = 0.3            # délai minimal après l'action
    max_s: float = 2.5            # plafond (écran qui bouge sans arrêt)
    change_wait_s: float = 0.6    # écran encore identique : attente d'une réaction
    poll_s: float = 0.1           # intervalle entre deux miniatures
    stable_polls: int = 2         # comparaisons calmes d'affilée = écran stable
    pixel_delta: float = 10.0     # écart de gris (0-255) compté comme un changement
    stable_frac: float = 0.002    # part de pixels qui bougent tolérée (bruit)
    size: int = 96                # côté des miniatures


@dataclass
class SettleResult:
    seconds: float = 0.0
    settled: bool = True          # stable avant le plafond
    changed_frac: float = 0.0     # part de l'écran (hors masque animé) modifiée
    region: str = ""              # zone du changement (« au centre », « en haut à droite »…)
    region_frame: int = 0         # capture où se trouve ce changement
    animated_frac: float = 0.0    # part de l'écran animée avant l'action
    animation_stopped: bool = False
    moving_frac: float = 0.0      # part qui bouge encore à la fin (hors masque)
    moving_region: str = ""
    stopped: bool = False         # arrêt demandé pendant l'attente

    @property
    def changed(self) -> bool:
        """Changement visible : l'écran a changé ou une animation s'est arrêtée."""
        return self.changed_frac > 0 or self.animation_stopped or self.moving_frac > 0

    @property
    def substantial(self) -> bool:
        """Changement net (au moins 2 % de l'écran, ou animation arrêtée) : pas un
        simple survol ni une vidéo qui continue."""
        return self.changed_frac >= 0.02 or self.animation_stopped

    @property
    def code(self) -> str:
        """Résumé court pour logs/steps.csv."""
        if self.stopped:
            return "arret"
        if not self.settled:
            return "bouge"
        if self.animation_stopped:
            return "anim_arretee"
        if self.changed_frac >= 0.30:
            return "grand"
        if self.changed_frac > 0:
            return "partiel" if self.changed_frac >= 0.02 else "petit"
        return "inchange"


# --- miniatures -----------------------------------------------------------------

def gray_thumb(img: Image.Image, size: int = 96) -> np.ndarray:
    """Miniature carrée en niveaux de gris (uint8). Même calcul pour toutes les
    captures comparées : sinon le rééchantillonnage seul créerait des écarts."""
    return np.asarray(img.convert("L").resize((size, size), Image.Resampling.BOX),
                      dtype=np.uint8)


def diff_mask(a: np.ndarray, b: np.ndarray, delta: float) -> np.ndarray:
    return np.abs(a.astype(np.int16) - b.astype(np.int16)) > delta


def dilate(mask: np.ndarray) -> np.ndarray:
    """Élargit un masque d'un pixel (3x3) sur les deux derniers axes."""
    out = mask.copy()
    out[..., 1:, :] |= mask[..., :-1, :]
    out[..., :-1, :] |= mask[..., 1:, :]
    m = out.copy()
    out[..., :, 1:] |= m[..., :, :-1]
    out[..., :, :-1] |= m[..., :, 1:]
    return out


def region_name(mask: np.ndarray) -> tuple[int, str]:
    """(capture, zone 3x3 du centre du changement) ; (0, "") si aucun pixel."""
    if not mask.any():
        return 0, ""
    if mask.ndim == 2:
        mask = mask[None]
    counts = mask.reshape(mask.shape[0], -1).sum(axis=1)
    k = int(counts.argmax())
    ys, xs = np.nonzero(mask[k])
    h, w = mask.shape[1:]
    cy, cx = ys.mean() / h, xs.mean() / w
    row = "en haut" if cy < 1 / 3 else ("en bas" if cy > 2 / 3 else "")
    col = "à gauche" if cx < 1 / 3 else ("à droite" if cx > 2 / 3 else "")
    if not row and not col:
        return k, "au centre"
    return k, " ".join(p for p in (row, col) if p)


# --- attente ----------------------------------------------------------------------

def wait_for_settle(grab: Callable[[], np.ndarray], perceived: np.ndarray | None,
                    ref: np.ndarray, p: SettleParams,
                    wait: Callable[[float], bool], clock: Callable[[], float]
                    ) -> SettleResult:
    """Attend la stabilité de l'écran après une action.

    `grab()` : miniatures actuelles (n, size, size). `perceived` : miniatures de la
    capture vue par le modèle ; `ref` : juste avant l'action. `wait(s)` attend `s`
    secondes et renvoie True si l'arrêt est demandé (ex. `stop_event.wait`).
    """
    t0 = clock()
    if perceived is not None and perceived.shape == ref.shape:
        animated = dilate(diff_mask(perceived, ref, p.pixel_delta))
    else:
        animated = np.zeros(ref.shape, dtype=bool)
    static = ~animated
    n_static = max(int(static.sum()), 1)
    n_anim = int(animated.sum())
    res = SettleResult(animated_frac=round(n_anim / animated.size, 4))

    if p.min_s > 0 and wait(p.min_s):
        res.stopped, res.seconds = True, round(clock() - t0, 3)
        return res

    prev, cur = ref, ref
    stable, changed_seen = 0, False
    anim_motion: list[float] = []        # part du masque animé qui bouge, par comparaison
    last_move = np.zeros(ref.shape, dtype=bool)
    while True:
        cur = grab()
        elapsed = clock() - t0
        if cur.shape != ref.shape:       # écran ajouté ou retiré : grand changement
            res.changed_frac, res.region = 1.0, ""
            res.seconds = round(elapsed, 3)
            return res
        if not changed_seen:
            changed_seen = (diff_mask(ref, cur, p.pixel_delta) & static).sum() / n_static \
                > p.stable_frac
        d = diff_mask(prev, cur, p.pixel_delta)
        last_move = d & static
        moving = last_move.sum() / n_static
        if n_anim:
            anim_motion.append(float((d & animated).sum() / n_anim))
        stable = stable + 1 if moving <= p.stable_frac else 0
        prev = cur
        if stable >= p.stable_polls and (changed_seen or elapsed >= p.change_wait_s):
            break
        if elapsed >= p.max_s:
            res.settled = False
            break
        if wait(p.poll_s):
            res.stopped = True
            break

    res.seconds = round(clock() - t0, 3)
    final = diff_mask(ref, cur, p.pixel_delta) & static
    frac = final.sum() / n_static
    if frac > p.stable_frac:
        res.changed_frac = round(float(frac), 4)
        res.region_frame, res.region = region_name(final)
    # Animation arrêtée : le masque bougeait avant l'action et ne bouge plus.
    if n_anim / animated.size >= 0.003 and len(anim_motion) >= p.stable_polls:
        res.animation_stopped = max(anim_motion[-p.stable_polls:]) < 0.03
    if not res.settled:
        res.moving_frac = round(float(last_move.sum() / n_static), 4)
        _, res.moving_region = region_name(last_move)
    return res


# --- description pour le modèle -----------------------------------------------------

def describe(r: SettleResult, screen_label: str = "") -> str:
    """Résultat observé, en une phrase (historique envoyé au modèle)."""
    where = f" {r.region}" if r.region else ""
    if screen_label and r.region:
        where += f" ({screen_label})"
    parts: list[str] = []
    if r.stopped:
        return "arrêt demandé pendant l'attente"
    if r.changed_frac >= 0.30:
        parts.append(f"grand changement de l'écran ({r.changed_frac:.0%}, nouvelle fenêtre "
                     "ou page ?)")
    elif r.changed_frac >= 0.02:
        parts.append(f"changement partiel{where} ({r.changed_frac:.0%} de l'écran)")
    elif r.changed_frac > 0:
        parts.append(f"petit changement{where}")
    if r.animation_stopped:
        parts.append("une zone animée s'est arrêtée (vidéo mise en pause ?)")
    if not r.settled:
        zone = f" {r.moving_region}" if r.moving_region else ""
        parts.append(f"une zone{zone} bouge encore après {r.seconds:.1f} s "
                     "(vidéo en lecture, animation ou chargement ?)")
    if not parts:
        return f"aucun changement visible après {r.seconds:.1f} s"
    return " ; ".join(parts)
