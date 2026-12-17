"""Calibrage des clics : le modèle vise-t-il juste, et d'où vient l'erreur ?

Usage :
  uv run python -m couchdive.calibrate                 # mire générée (n'importe où)
  uv run python -m couchdive.calibrate --screen        # vrai écran + arbre UIA (Windows)
  options : --size 2560x1440  --targets 9  --no-zoom  --delay 5  --config config.yaml
            --out logs/calibration

Mire : une image de la taille de ton écran avec des boutons étiquetés à des
positions connues. On demande au modèle le centre de chacun, avec la même chaîne
que l'agent (réduction, arrondi au multiple de `align`, `coord_mode`), puis on
mesure l'écart en pixels de l'écran. Pas besoin de Windows : seul llama-server
est nécessaire.

--screen : capture l'écran actif et prend comme vérité les boutons de la fenêtre
au premier plan (centre donné par l'arbre d'accessibilité).

Lecture des résultats :
- un **biais** (dx, dy moyens nettement non nuls, toujours dans le même sens)
  trahit une erreur de chaîne : mauvais `coord_mode`, image rembourrée, mauvais
  écran ou mise à l'échelle DPI ;
- une erreur **dispersée** sans biais vient de la précision du modèle : le zoom
  et l'aimantation UIA servent à ça, ou un modèle spécialisé.
L'erreur est aussi recalculée avec l'autre `coord_mode` : si elle y est bien plus
faible, change `model.coord_mode`.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from couchdive.agent.grounding import locate, refine_with_zoom, screen_to_image
from couchdive.control.coords import model_to_screen
from couchdive.perception.screen import Frame, resize_for_model

LABELS = ["Valider", "Annuler", "Fichier", "Options", "Aide", "Imprimer", "Copier",
          "Coller", "Fermer", "Rechercher", "Envoyer", "Profil", "Réglages", "Suivant",
          "Précédent", "Télécharger"]
OTHER_MODE = {"norm1000": "pixel", "pixel": "norm1000"}


@dataclass
class Target:
    name: str
    description: str
    cx: int                     # vérité, pixels physiques locaux de l'écran
    cy: int
    box: tuple[int, int, int, int]   # left, top, right, bottom


@dataclass
class Result:
    target: Target
    raw_point: tuple[float, float] | None     # réponse du modèle (repère coord_mode)
    pred: tuple[int, int] | None              # point du modèle, pixels de l'écran
    pred_other: tuple[int, int] | None        # même réponse lue avec l'autre coord_mode
    zoom: tuple[int, int] | None              # après le passage zoom
    seconds: float
    zoom_seconds: float = 0.0


# --- mire -----------------------------------------------------------------------

def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                         # Pillow ancien : police fixe
        return ImageFont.load_default()


def make_test_pattern(width: int, height: int, n: int = 9,
                      seed: int = 7) -> tuple[Image.Image, list[Target]]:
    """Fausse interface : barre de titre, panneau latéral et boutons étiquetés."""
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height), (243, 243, 243))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, width, 48), fill=(32, 32, 40))
    d.text((16, 12), "CouchDive - mire de calibrage", fill=(255, 255, 255), font=_font(22))
    d.rectangle((0, 48, width // 7, height), fill=(225, 228, 235))
    targets: list[Target] = []
    names = LABELS[:]
    rng.shuffle(names)
    cols = 4
    rows = max(1, (n + cols - 1) // cols)
    cell_w = (width - width // 7) // cols
    cell_h = (height - 48) // rows
    for k in range(min(n, len(names))):
        r, c = divmod(k, cols)
        scale = rng.choice([0.6, 0.8, 1.0, 1.3])
        bw, bh = int(150 * scale), int(44 * scale)
        x0 = width // 7 + c * cell_w + rng.randint(10, max(11, cell_w - bw - 10))
        y0 = 48 + r * cell_h + rng.randint(10, max(11, cell_h - bh - 10))
        color = rng.choice([(0, 103, 192), (16, 124, 16), (196, 43, 28), (90, 90, 90)])
        d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=6, fill=color)
        font = _font(max(12, int(20 * scale)))
        tw = d.textlength(names[k], font=font)
        d.text((x0 + (bw - tw) / 2, y0 + bh / 2 - 11 * scale), names[k], fill=(255, 255, 255),
               font=font)
        targets.append(Target(names[k], f"le bouton « {names[k]} »", x0 + bw // 2,
                              y0 + bh // 2, (x0, y0, x0 + bw, y0 + bh)))
    return img, targets


# --- mesures (pur) ----------------------------------------------------------------

def error_px(p: tuple[int, int] | None, t: Target) -> float | None:
    if p is None:
        return None
    return ((p[0] - t.cx) ** 2 + (p[1] - t.cy) ** 2) ** 0.5


def inside(p: tuple[int, int] | None, t: Target) -> bool:
    return p is not None and t.box[0] <= p[0] < t.box[2] and t.box[1] <= p[1] < t.box[3]


def summarize(results: list[Result], attr: str = "pred") -> dict:
    """Erreur moyenne / médiane / max, biais (dx, dy) et taux de clics dans la cible."""
    pts = [(getattr(r, attr), r.target) for r in results]
    errs = [e for e in (error_px(p, t) for p, t in pts) if e is not None]
    found = [(p, t) for p, t in pts if p is not None]
    out = {
        "n": len(pts),
        "trouves": len(found),
        "dans_la_cible": sum(inside(p, t) for p, t in pts),
        "moyenne": round(statistics.fmean(errs), 1) if errs else None,
        "mediane": round(statistics.median(errs), 1) if errs else None,
        "max": round(max(errs), 1) if errs else None,
        "biais_dx": round(statistics.fmean(p[0] - t.cx for p, t in found), 1) if found else None,
        "biais_dy": round(statistics.fmean(p[1] - t.cy for p, t in found), 1) if found else None,
    }
    return out


def verdict(main: dict, other: dict, coord_mode: str) -> list[str]:
    """Conseils lisibles à partir des mesures."""
    tips = []
    if main["moyenne"] is None:
        return ["Le modèle n'a trouvé aucune cible : vérifie le mmproj et le prompt."]
    if other["moyenne"] is not None and other["moyenne"] < 0.5 * main["moyenne"]:
        tips.append(f"L'erreur est bien plus faible en lisant les réponses en "
                    f"« {OTHER_MODE[coord_mode]} » : mets model.coord_mode: "
                    f"{OTHER_MODE[coord_mode]}.")
    bx, by = main["biais_dx"] or 0, main["biais_dy"] or 0
    if abs(bx) > 0.5 * main["moyenne"] or abs(by) > 0.5 * main["moyenne"]:
        tips.append(f"Biais systématique ({bx:+.0f}, {by:+.0f}) px : erreur de chaîne "
                    "(coord_mode, image rembourrée, écran ou DPI) plutôt que de précision.")
    rate = main["dans_la_cible"] / max(1, main["n"])
    if rate >= 0.9:
        tips.append("Précision bonne sur cette mire.")
    elif not tips:
        tips.append("Erreur dispersée sans biais net : limite de précision du modèle. "
                    "Garde agent.zoom et agent.snap_to_uia, ou essaie un modèle spécialisé.")
    return tips


# --- exécution ----------------------------------------------------------------------

def run(model, image: Image.Image, targets: list[Target], cfg, zoom: bool,
        log=print) -> list[Result]:
    p, mode = cfg.perception, cfg.model.coord_mode
    sent = resize_for_model(image, p.max_width, p.align)
    frame = Frame(sent, image.width, image.height, time.perf_counter(), None, image)
    log(f"Image {image.width}x{image.height} envoyée en {sent.width}x{sent.height} "
        f"(align {p.align}), coord_mode {mode}, zoom {'oui' if zoom else 'non'}.")
    results = []
    for t in targets:
        raw_pt, raw, secs = locate(model.complete, sent, t.description, mode, p.jpeg_quality)
        pred = other = z = None
        zsecs = 0.0
        if raw_pt is not None:
            pred = model_to_screen(raw_pt[0], raw_pt[1], mode, sent.width, sent.height,
                                   image.width, image.height)
            other = model_to_screen(raw_pt[0], raw_pt[1], OTHER_MODE[mode], sent.width,
                                    sent.height, image.width, image.height)
            if zoom:
                zr = refine_with_zoom(model.complete, frame, pred, t.description, mode,
                                      cfg.agent.zoom_crop_px, p.align, p.jpeg_quality)
                z, zsecs = zr.local, zr.seconds
        r = Result(t, raw_pt, pred, other, z, secs, zsecs)
        e = error_px(pred, t)
        ez = error_px(z, t)
        log(f"  {t.name:<12} vérité ({t.cx}, {t.cy})  modèle {_fmt(raw_pt)} -> {pred}  "
            f"erreur {'—' if e is None else f'{e:.0f} px'}"
            + (f"  | zoom {z} erreur {ez:.0f} px" if ez is not None else "")
            + f"  [{secs:.2f} s]")
        results.append(r)
    return results


def _fmt(p) -> str:
    return "—" if p is None else f"({p[0]:.0f}, {p[1]:.0f})"


def draw_results(image: Image.Image, results: list[Result]) -> Image.Image:
    from couchdive.utils.debug import annotate

    marks, boxes, lines = [], [], []
    for r in results:
        t = r.target
        boxes.append(t.box)
        marks.append((t.cx, t.cy, "verite"))
        if r.pred:
            marks.append((*r.pred, "modele"))
            lines.append((t.cx, t.cy, *r.pred))
        if r.zoom and r.zoom != r.pred:
            marks.append((*r.zoom, "zoom"))
    return annotate(image, marks, boxes, lines)


def _parse_size(s: str) -> tuple[int, int]:
    w, h = s.lower().split("x")
    return int(w), int(h)


def screen_targets(n: int):
    """Vrai écran (Windows) : capture de l'écran actif + boutons UIA comme vérité."""
    from couchdive.agent.grounding import SNAP_MAX_H, SNAP_MAX_W, SNAP_TYPES
    from couchdive.main import set_dpi_awareness
    from couchdive.perception.uia import UIAReader

    set_dpi_awareness()
    from couchdive.perception.screen import ScreenCapture

    frame = ScreenCapture("active").grab().frames[0]
    m, image = frame.monitor, frame.full
    reader = UIAReader(max_elements=200, time_budget_s=1.0)
    els = [e for e in reader.snapshot()
           if e.control_type in SNAP_TYPES and e.name and e.has_rect
           and e.right - e.left <= SNAP_MAX_W and e.bottom - e.top <= SNAP_MAX_H
           and m.contains(e.cx, e.cy)]
    random.Random(3).shuffle(els)
    targets = [Target(e.name[:30], f"l'élément « {e.name[:60]} » ({e.control_type})",
                      e.cx - m.left, e.cy - m.top,
                      (e.left - m.left, e.top - m.top, e.right - m.left, e.bottom - m.top))
               for e in els[:n]]
    return image, targets


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Calibrage des clics de CouchDive")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--screen", action="store_true", help="vrai écran + UIA (Windows)")
    ap.add_argument("--size", default="2560x1440", help="taille de la mire (écran)")
    ap.add_argument("--targets", type=int, default=9)
    ap.add_argument("--no-zoom", action="store_true")
    ap.add_argument("--delay", type=float, default=5.0,
                    help="--screen : secondes pour mettre la fenêtre à tester au premier plan")
    ap.add_argument("--out", default="logs/calibration")
    args = ap.parse_args(argv)

    from couchdive.config import load_config
    from couchdive.model.client import ModelClient

    cfg = load_config(args.config)
    m = cfg.model
    model = ModelClient(m.base_url, m.name, 0.0, 64, m.timeout_s)
    if not model.healthcheck():
        print(f"Serveur de modèle injoignable sur {m.base_url}.")
        return 2
    if args.screen:
        print(f"Mets la fenêtre à tester au premier plan : capture dans {args.delay:.0f} s…")
        time.sleep(max(0.0, args.delay))
        image, targets = screen_targets(args.targets)
        if not targets:
            print("Aucun bouton nommé dans la fenêtre au premier plan (arbre UIA vide).")
            return 2
    else:
        image, targets = make_test_pattern(*_parse_size(args.size), n=args.targets)

    results = run(model, image, targets, cfg, zoom=not args.no_zoom)
    s_main = summarize(results, "pred")
    s_other = summarize(results, "pred_other")
    print(f"\nModèle seul ({m.coord_mode}) : {s_main}")
    print(f"Lu en {OTHER_MODE[m.coord_mode]}       : {s_other}")
    if not args.no_zoom:
        print(f"Avec zoom             : {summarize(results, 'zoom')}")
    secs = [r.seconds for r in results]
    print(f"Latence d'une localisation : {statistics.fmean(secs):.2f} s en moyenne"
          + (f", zoom +{statistics.fmean(r.zoom_seconds for r in results):.2f} s"
             if not args.no_zoom else ""))
    for tip in verdict(s_main, s_other, m.coord_mode):
        print(f"→ {tip}")
    from couchdive.utils.debug import save_image

    path = save_image(draw_results(image, results), args.out,
                      "ecran" if args.screen else "mire")
    print(f"\nImage annotée : {path}  (vert = vérité, rouge = modèle, orange = zoom)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
