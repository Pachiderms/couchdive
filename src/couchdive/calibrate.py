"""Calibrage des clics : le modèle vise-t-il juste, et d'où vient l'erreur ?

Usage :
  uv run python -m couchdive.calibrate                 # mire générée (n'importe où)
  uv run python -m couchdive.calibrate --screen        # vrai écran + arbre UIA (Windows)
  options : --size 2560x1440  --targets 15  --zoom  --delay 5  --config config.yaml
            --out logs/calibration
  comparer des modèles, l'un après l'autre, sur la même mire :
  uv run python -m couchdive.calibrate --models http://127.0.0.1:8080/v1,norm1000 \
                                                http://127.0.0.1:8080/v1,pixel,28
  (URL[,coord_mode[,align]] ; si le serveur ne répond pas, la commande attend que
  tu lances le modèle suivant puis que tu appuies sur Entrée).

Mire : une image de la taille de ton écran avec des boutons à des positions
connues : boutons à texte, petits boutons, icônes sans texte et petites icônes.
On demande au modèle le centre de chacun, avec la même chaîne que l'agent
(réduction, arrondi au multiple de `align`, `coord_mode`), puis on mesure l'écart
en pixels de l'écran. Pas besoin de Windows : seul llama-server est nécessaire.

--screen : capture l'écran actif et prend comme vérité les boutons de la fenêtre
au premier plan (centre donné par l'arbre d'accessibilité).

Lecture des résultats (médianes, robustes aux échecs isolés) :
- **biais médian** net, toujours dans le même sens : erreur de chaîne (mauvais
  `coord_mode`, image rembourrée, mauvais écran, DPI) ;
- erreur médiane faible avec quelques **aberrations** (> 100 px) : chaîne juste,
  échecs ponctuels du modèle (cible confondue avec une autre) ;
- erreur dispersée sans biais : limite de précision du modèle.
L'erreur est aussi recalculée avec l'autre `coord_mode` : si elle y est bien plus
faible, change `model.coord_mode`.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from couchdive.agent.grounding import locate, refine_with_zoom
from couchdive.control.coords import model_to_screen
from couchdive.perception.screen import Frame, resize_for_model

LABELS = ["Valider", "Annuler", "Fichier", "Options", "Aide", "Imprimer", "Copier",
          "Coller", "Fermer", "Rechercher", "Envoyer", "Profil", "Réglages", "Suivant",
          "Précédent", "Télécharger", "Édition", "Affichage"]
ICONS = {
    "croix": "l'icône en forme de croix (fermer)",
    "plus": "l'icône « + » (ajouter)",
    "loupe": "l'icône en forme de loupe (rechercher)",
    "maison": "l'icône en forme de maison (accueil)",
    "engrenage": "l'icône en forme d'engrenage (réglages)",
    "corbeille": "l'icône en forme de corbeille (supprimer)",
    "coche": "l'icône en forme de coche (valider)",
    "fleche": "l'icône en forme de flèche vers la droite (suivant)",
}
KINDS = ("texte", "petit texte", "icône", "petite icône")
OTHER_MODE = {"norm1000": "pixel", "pixel": "norm1000"}
OUTLIER_PX = 100          # au-delà : le modèle a visé autre chose (échec ponctuel)

FONT_CANDIDATES = ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                   "/System/Library/Fonts/Supplemental/Arial.ttf"]


@dataclass
class Target:
    name: str
    description: str
    cx: int                     # vérité, pixels physiques locaux de l'écran
    cy: int
    box: tuple[int, int, int, int]   # left, top, right, bottom
    kind: str = "texte"


@dataclass
class Result:
    target: Target
    raw_point: tuple[float, float] | None     # réponse du modèle (repère coord_mode)
    pred: tuple[int, int] | None              # point du modèle, pixels de l'écran
    pred_other: tuple[int, int] | None        # même réponse lue avec l'autre coord_mode
    zoom: tuple[int, int] | None              # après le passage zoom
    seconds: float
    zoom_seconds: float = 0.0
    retried: bool = False                     # réponse dupliquée, redemandée


# --- mire -----------------------------------------------------------------------

def _font(size: int) -> tuple[ImageFont.ImageFont, bool]:
    """(police, gère les accents). La police intégrée de Pillow n'a pas les accents :
    « é » y sort en carré, et le modèle ne peut pas lire l'étiquette."""
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size), True
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size), False
    except TypeError:                         # Pillow ancien : police fixe
        return ImageFont.load_default(), False


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text)
                   if unicodedata.category(c) != "Mn")


def draw_icon(d: ImageDraw.ImageDraw, kind: str, x0: int, y0: int, s: int,
              color=(40, 40, 40)) -> None:
    """Icône simple dessinée dans le carré (x0, y0, s)."""
    w = max(2, s // 9)
    m = s * 0.22
    a, b, c, e = x0 + m, y0 + m, x0 + s - m, y0 + s - m
    cx, cy = x0 + s / 2, y0 + s / 2
    if kind == "croix":
        d.line((a, b, c, e), fill=color, width=w)
        d.line((a, e, c, b), fill=color, width=w)
    elif kind == "plus":
        d.line((cx, b, cx, e), fill=color, width=w)
        d.line((a, cy, c, cy), fill=color, width=w)
    elif kind == "loupe":
        r = s * 0.2
        d.ellipse((cx - r - s * 0.08, cy - r - s * 0.08, cx + r - s * 0.08, cy + r - s * 0.08),
                  outline=color, width=w)
        d.line((cx + r * 0.6, cy + r * 0.6, c, e), fill=color, width=w)
    elif kind == "maison":
        d.polygon([(cx, b), (c, cy), (a, cy)], outline=color, width=w)
        d.rectangle((a + s * 0.08, cy, c - s * 0.08, e), outline=color, width=w)
    elif kind == "engrenage":
        r1, r2 = s * 0.18, s * 0.3
        for k in range(8):
            ang = k * math.pi / 4
            d.line((cx + r1 * math.cos(ang), cy + r1 * math.sin(ang),
                    cx + r2 * math.cos(ang), cy + r2 * math.sin(ang)), fill=color, width=w + 1)
        d.ellipse((cx - r1, cy - r1, cx + r1, cy + r1), outline=color, width=w)
    elif kind == "corbeille":
        d.line((a, b + s * 0.08, c, b + s * 0.08), fill=color, width=w)
        d.polygon([(a + s * 0.06, b + s * 0.12), (c - s * 0.06, b + s * 0.12),
                   (c - s * 0.12, e), (a + s * 0.12, e)], outline=color, width=w)
    elif kind == "coche":
        d.line((a, cy, cx - s * 0.05, e - s * 0.05, c, b), fill=color, width=w, joint="curve")
    elif kind == "fleche":
        d.line((a, cy, c, cy), fill=color, width=w)
        d.line((cx + s * 0.05, b, c, cy, cx + s * 0.05, e), fill=color, width=w)


def make_test_pattern(width: int, height: int, n: int = 15,
                      seed: int = 7) -> tuple[Image.Image, list[Target]]:
    """Fausse interface : barre de titre, panneau latéral, boutons à texte (normaux et
    petits) et icônes sans texte (normales et petites), à des positions connues."""
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height), (243, 243, 243))
    d = ImageDraw.Draw(img)
    title_font, accents = _font(22)
    d.rectangle((0, 0, width, 48), fill=(32, 32, 40))
    d.text((16, 12), "CouchDive - mire de calibrage", fill=(255, 255, 255), font=title_font)
    d.rectangle((0, 48, width // 7, height), fill=(225, 228, 235))

    names = LABELS[:]
    icons = list(ICONS)
    rng.shuffle(names)
    rng.shuffle(icons)
    # Répartition : 40 % texte, 20 % petit texte, 20 % icône, 20 % petite icône
    plan: list[str] = []
    for k in range(n):
        r = k % 5
        plan.append("texte" if r in (0, 3) else "petit texte" if r == 1
                    else "icône" if r == 2 else "petite icône")
    rng.shuffle(plan)

    cols = 5
    rows = max(1, (n + cols - 1) // cols)
    left0 = width // 7
    cell_w = (width - left0) // cols
    cell_h = (height - 48) // rows
    targets: list[Target] = []
    for k, kind in enumerate(plan):
        r, c = divmod(k, cols)
        if kind in ("icône", "petite icône"):
            if not icons:
                kind = "texte"
            else:
                s = 36 if kind == "icône" else 22
                x0 = left0 + c * cell_w + rng.randint(10, max(11, cell_w - s - 10))
                y0 = 48 + r * cell_h + rng.randint(10, max(11, cell_h - s - 10))
                icon = icons.pop()
                d.rounded_rectangle((x0, y0, x0 + s, y0 + s), radius=4, fill=(230, 230, 230),
                                    outline=(200, 200, 200))
                draw_icon(d, icon, x0, y0, s)
                targets.append(Target(icon, ICONS[icon], x0 + s // 2, y0 + s // 2,
                                      (x0, y0, x0 + s, y0 + s), kind))
                continue
        if not names:
            break
        label = names.pop()
        if not accents:
            label = strip_accents(label)
        small = kind == "petit texte"
        scale = 0.5 if small else rng.choice([0.8, 1.0, 1.3])
        bw, bh = int(150 * scale), max(20, int(44 * scale))
        x0 = left0 + c * cell_w + rng.randint(10, max(11, cell_w - bw - 10))
        y0 = 48 + r * cell_h + rng.randint(10, max(11, cell_h - bh - 10))
        color = rng.choice([(0, 103, 192), (16, 124, 16), (196, 43, 28), (90, 90, 90)])
        d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=6 if not small else 3,
                            fill=color)
        font, _ = _font(max(11, int(20 * scale)))
        tw = d.textlength(label, font=font)
        tb = d.textbbox((0, 0), label, font=font)
        d.text((x0 + (bw - tw) / 2, y0 + (bh - (tb[3] - tb[1])) / 2 - tb[1]), label,
               fill=(255, 255, 255), font=font)
        targets.append(Target(label, f"le bouton « {label} »", x0 + bw // 2, y0 + bh // 2,
                              (x0, y0, x0 + bw, y0 + bh), kind))
    return img, targets


# --- mesures (pur) ----------------------------------------------------------------

def error_px(p: tuple[int, int] | None, t: Target) -> float | None:
    if p is None:
        return None
    return ((p[0] - t.cx) ** 2 + (p[1] - t.cy) ** 2) ** 0.5


def inside(p: tuple[int, int] | None, t: Target) -> bool:
    return p is not None and t.box[0] <= p[0] < t.box[2] and t.box[1] <= p[1] < t.box[3]


def duplicates(results: list[Result]) -> list[tuple[str, str]]:
    """Paires de cibles différentes auxquelles le modèle a donné le même point."""
    seen: dict[tuple[float, float], str] = {}
    out = []
    for r in results:
        if r.raw_point is None:
            continue
        key = (round(r.raw_point[0]), round(r.raw_point[1]))
        if key in seen and seen[key] != r.target.name:
            out.append((seen[key], r.target.name))
        else:
            seen.setdefault(key, r.target.name)
    return out


def summarize(results: list[Result], attr: str = "pred") -> dict:
    """Erreurs (médiane d'abord), biais médian, aberrations, taux dans la cible."""
    pts = [(getattr(r, attr), r.target) for r in results]
    errs = [e for e in (error_px(p, t) for p, t in pts) if e is not None]
    found = [(p, t) for p, t in pts if p is not None]
    normal = [e for e in errs if e <= OUTLIER_PX]
    return {
        "n": len(pts),
        "trouves": len(found),
        "dans_la_cible": sum(inside(p, t) for p, t in pts),
        "mediane": round(statistics.median(errs), 1) if errs else None,
        "moyenne_sans_aberrations": round(statistics.fmean(normal), 1) if normal else None,
        "aberrations": len(errs) - len(normal),
        "max": round(max(errs), 1) if errs else None,
        "biais_dx": round(statistics.median(p[0] - t.cx for p, t in found), 1) if found else None,
        "biais_dy": round(statistics.median(p[1] - t.cy for p, t in found), 1) if found else None,
    }


def by_kind(results: list[Result], attr: str = "pred") -> dict[str, dict]:
    out = {}
    for kind in KINDS:
        sub = [r for r in results if r.target.kind == kind]
        if sub:
            out[kind] = summarize(sub, attr)
    return out


def verdict(main: dict, other: dict, coord_mode: str,
            dups: list[tuple[str, str]] = ()) -> list[str]:
    """Conseils lisibles, à partir des médianes (une aberration ne fausse pas tout)."""
    if main["mediane"] is None:
        return ["Le modèle n'a trouvé aucune cible : vérifie le mmproj et le prompt."]
    tips = []
    med = main["mediane"]
    if other["mediane"] is not None and other["mediane"] < 0.5 * med:
        tips.append(f"L'erreur est bien plus faible en lisant les réponses en "
                    f"« {OTHER_MODE[coord_mode]} » : mets model.coord_mode: "
                    f"{OTHER_MODE[coord_mode]}.")
    bx, by = main["biais_dx"] or 0, main["biais_dy"] or 0
    chain_bias = max(abs(bx), abs(by)) > max(8.0, 0.6 * med)
    if chain_bias:
        tips.append(f"Biais médian ({bx:+.0f}, {by:+.0f}) px : erreur de chaîne "
                    "(coord_mode, image rembourrée, écran ou DPI) plutôt que de précision.")
    elif med <= 15:
        tips.append(f"Chaîne de coordonnées juste : erreur médiane {med:.0f} px, "
                    f"biais médian ({bx:+.0f}, {by:+.0f}) px.")
    else:
        tips.append(f"Erreur dispersée (médiane {med:.0f} px) sans biais net : limite de "
                    "précision du modèle. Essaie un modèle spécialisé (--models).")
    misses = main["aberrations"] + (main["n"] - main["trouves"])
    if misses:
        tips.append(f"{misses} échec(s) ponctuel(s) du modèle (cible non trouvée ou "
                    "confondue avec une autre), pas de la chaîne.")
    for a, b in dups:
        tips.append(f"Même point pour « {a} » et « {b} » : réponse dupliquée.")
    return tips


# --- exécution ----------------------------------------------------------------------

def _to_screen(pt, mode, sent, image):
    return model_to_screen(pt[0], pt[1], mode, sent.width, sent.height,
                           image.width, image.height)


def run(model, image: Image.Image, targets: list[Target], cfg, zoom: bool,
        log=print, coord_mode: str | None = None, align: int | None = None) -> list[Result]:
    p = cfg.perception
    mode = coord_mode or cfg.model.coord_mode
    align = align or p.align
    sent = resize_for_model(image, p.max_width, align)
    frame = Frame(sent, image.width, image.height, time.perf_counter(), None, image)
    log(f"Image {image.width}x{image.height} envoyée en {sent.width}x{sent.height} "
        f"(align {align}), coord_mode {mode}, zoom {'oui' if zoom else 'non'}.")
    results: list[Result] = []
    given: dict[tuple[int, int], str] = {}     # point rendu -> cible qui l'a reçu
    for t in targets:
        raw_pt, raw, secs = locate(model.complete, sent, t.description, mode, p.jpeg_quality)
        retried = False
        key = (round(raw_pt[0]), round(raw_pt[1])) if raw_pt else None
        if key is not None and key in given and given[key] != t.name:
            # Même point qu'une autre cible : on redemande en le signalant.
            hint = (f"Attention : l'élément situé en ({key[0]}, {key[1]}) est "
                    f"{_desc(targets, given[key])}, ce n'est PAS celui-là.")
            raw2, _, secs2 = locate(model.complete, sent, t.description, mode,
                                    p.jpeg_quality, context=hint)
            secs += secs2
            retried = True
            if raw2 is not None:
                raw_pt = raw2
        if raw_pt is not None:
            given.setdefault((round(raw_pt[0]), round(raw_pt[1])), t.name)
        pred = other = z = None
        zsecs = 0.0
        if raw_pt is not None:
            pred = _to_screen(raw_pt, mode, sent, image)
            other = _to_screen(raw_pt, OTHER_MODE[mode], sent, image)
            if zoom:
                zr = refine_with_zoom(model.complete, frame, pred, t.description, mode,
                                      cfg.agent.zoom_crop_px, align, p.jpeg_quality)
                z, zsecs = zr.local, zr.seconds
        r = Result(t, raw_pt, pred, other, z, secs, zsecs, retried)
        e = error_px(pred, t)
        ez = error_px(z, t)
        log(f"  {t.name:<12} {t.kind:<12} vérité ({t.cx}, {t.cy})  modèle {_fmt(raw_pt)} "
            f"-> {pred}  erreur {'—' if e is None else f'{e:.0f} px'}"
            + (" (redemandé)" if retried else "")
            + (f"  | zoom {z} erreur {ez:.0f} px" if ez is not None else "")
            + f"  [{secs:.2f} s]")
        results.append(r)
    return results


def _desc(targets: list[Target], name: str) -> str:
    return next((t.description for t in targets if t.name == name), f"« {name} »")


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


# --- comparaison de modèles ----------------------------------------------------------

@dataclass
class ModelSpec:
    url: str
    coord_mode: str = "norm1000"
    align: int = 32
    label: str = ""
    results: list[Result] = field(default_factory=list)


def parse_model_spec(text: str) -> ModelSpec:
    """« URL[,coord_mode[,align]] » ; align par défaut : 28 en pixel, 32 en norm1000."""
    parts = [p.strip() for p in text.split(",")]
    url = parts[0]
    mode = parts[1] if len(parts) > 1 and parts[1] else "norm1000"
    if mode not in OTHER_MODE:
        raise ValueError(f"coord_mode inconnu dans {text!r} (norm1000 ou pixel)")
    align = int(parts[2]) if len(parts) > 2 and parts[2] else (28 if mode == "pixel" else 32)
    return ModelSpec(url, mode, align)


def comparison_table(specs: list[ModelSpec]) -> str:
    head = (f"{'modèle':<34} {'mode':<8} {'médiane':>8} {'cible':>7} {'aberr.':>6} "
            f"{'icônes':>7} {'petits':>7} {'s/loc.':>7}")
    lines = [head, "-" * len(head)]
    for sp in specs:
        if not sp.results:
            lines.append(f"{sp.label[:34]:<34} {sp.coord_mode:<8} (non mesuré)")
            continue
        s = summarize(sp.results)
        kinds = by_kind(sp.results)
        ico = [kinds[k] for k in ("icône", "petite icône") if k in kinds]
        small = [kinds[k] for k in ("petit texte", "petite icône") if k in kinds]

        def rate(group):
            n = sum(g["n"] for g in group)
            return f"{sum(g['dans_la_cible'] for g in group)}/{n}" if n else "—"

        med = "—" if s["mediane"] is None else f"{s['mediane']:.0f} px"
        secs = statistics.fmean(r.seconds for r in sp.results)
        lines.append(f"{sp.label[:34]:<34} {sp.coord_mode:<8} {med:>8} "
                     f"{s['dans_la_cible']}/{s['n']:<5} {s['aberrations']:>6} "
                     f"{rate(ico):>7} {rate(small):>7} {secs:>7.2f}")
    return "\n".join(lines)


def _model_label(client) -> str:
    try:
        data = client.client.models.list().data
        return data[0].id if data else ""
    except Exception:
        return ""


def _wait_for_server(client, url: str, interactive: bool) -> bool:
    if client.healthcheck():
        return True
    if not interactive:
        print(f"Serveur injoignable sur {url} : modèle ignoré.")
        return False
    while True:
        try:
            ans = input(f"Serveur injoignable sur {url}. Lance-le puis appuie sur Entrée "
                        "(ou tape « passer ») : ").strip().lower()
        except EOFError:
            return False
        if ans.startswith("pass"):
            return False
        if client.healthcheck():
            return True


def print_report(results: list[Result], coord_mode: str, zoom: bool) -> None:
    s_main = summarize(results, "pred")
    s_other = summarize(results, "pred_other")
    print(f"\nModèle seul ({coord_mode}) : {s_main}")
    print(f"Lu en {OTHER_MODE[coord_mode]}       : {s_other}")
    if zoom:
        print(f"Avec zoom             : {summarize(results, 'zoom')}")
    for kind, s in by_kind(results).items():
        print(f"  {kind:<13} dans la cible {s['dans_la_cible']}/{s['n']}, "
              f"médiane {s['mediane']} px")
    secs = [r.seconds for r in results]
    print(f"Latence d'une localisation : {statistics.fmean(secs):.2f} s en moyenne"
          + (f", zoom +{statistics.fmean(r.zoom_seconds for r in results):.2f} s"
             if zoom else ""))
    for tip in verdict(s_main, s_other, coord_mode, duplicates(results)):
        print(f"→ {tip}")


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
    ap.add_argument("--targets", type=int, default=15)
    ap.add_argument("--zoom", action="store_true", help="mesure aussi le passage zoom")
    ap.add_argument("--models", nargs="+", metavar="URL[,MODE[,ALIGN]]",
                    help="compare plusieurs modèles, l'un après l'autre")
    ap.add_argument("--delay", type=float, default=5.0,
                    help="--screen : secondes pour mettre la fenêtre à tester au premier plan")
    ap.add_argument("--out", default="logs/calibration")
    args = ap.parse_args(argv)

    from couchdive.config import load_config
    from couchdive.model.client import ModelClient
    from couchdive.utils.debug import save_image

    cfg = load_config(args.config)
    m = cfg.model
    specs = ([parse_model_spec(t) for t in args.models] if args.models
             else [ModelSpec(m.base_url, m.coord_mode, cfg.perception.align)])
    first = ModelClient(specs[0].url, m.name, 0.0, 64, m.timeout_s)
    if not _wait_for_server(first, specs[0].url, interactive=bool(args.models)):
        print(f"Serveur de modèle injoignable sur {specs[0].url}.")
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

    for k, sp in enumerate(specs):
        sp.label = sp.url
        client = first if k == 0 else ModelClient(sp.url, m.name, 0.0, 64, m.timeout_s)
        if k > 0 and not _wait_for_server(client, sp.url, interactive=True):
            continue
        sp.label = _model_label(client) or sp.url
        print(f"\n=== {sp.label} ({sp.url}, {sp.coord_mode}, align {sp.align}) ===")
        sp.results = run(client, image, targets, cfg, zoom=args.zoom,
                         coord_mode=sp.coord_mode, align=sp.align)
        print_report(sp.results, sp.coord_mode, args.zoom)
        path = save_image(draw_results(image, sp.results), args.out,
                          "ecran" if args.screen else "mire")
        print(f"Image annotée : {path}  (vert = vérité, rouge = modèle, orange = zoom)")
    if len(specs) > 1:
        print("\nComparaison (même image, mêmes cibles) :")
        print(comparison_table(specs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
