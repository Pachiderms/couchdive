"""Précision des clics : localisation d'un élément, passage « zoom », aimantation UIA.

Chaîne d'un clic par coordonnées :
  1. le modèle donne (x, y) sur la capture réduite (repère `coord_mode`) ;
  2. zoom (facultatif) : on recadre la capture en pleine résolution autour de ce
     point et on redemande la position dans le recadrage, où la cible est 2 à 4 fois
     plus grande ;
  3. aimantation UIA (facultative) : si le point tombe sur un bouton, un onglet, un
     élément de menu… connu de l'arbre d'accessibilité, on clique en son centre.

Tout est pur ici sauf `locate()` et `refine_with_zoom()`, qui appellent le modèle
via une fonction `complete(messages) -> (texte, secondes) | None` fournie.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from PIL import Image

from couchdive.control.coords import model_to_screen
from couchdive.perception.screen import Frame, resize_for_model
from couchdive.perception.uia import UIElement

# Types sur lesquels on peut aimanter le clic : petits éléments qu'on vise au centre.
# Pas Edit ni Document : cliquer au centre d'un champ de texte déplacerait le curseur.
SNAP_TYPES = {"Button", "MenuItem", "Hyperlink", "ListItem", "TabItem", "CheckBox",
              "RadioButton", "ComboBox", "TreeItem", "SplitButton"}
SNAP_MAX_W, SNAP_MAX_H = 700, 160   # au-delà, l'élément est trop grand pour viser son centre

COORD_HINTS = {
    "norm1000": "x et y entre 0 et 1000, relatifs à la largeur et à la hauteur de l'image",
    "pixel": "x et y en pixels de l'image fournie",
}


# --- géométrie pure -----------------------------------------------------------

def screen_to_image(lx: float, ly: float, frame: Frame) -> tuple[float, float]:
    """Pixels physiques locaux de l'écran -> pixels de l'image envoyée (pour dessiner)."""
    return lx * frame.img_w / frame.screen_w, ly * frame.img_h / frame.screen_h


def zoom_box(cx: int, cy: int, screen_w: int, screen_h: int,
             box_w: int) -> tuple[int, int, int, int]:
    """Rectangle (left, top, w, h) de largeur `box_w`, au rapport de l'écran, centré
    sur (cx, cy) et décalé pour rester dans l'écran."""
    box_w = min(box_w, screen_w)
    box_h = min(screen_h, max(1, round(box_w * screen_h / screen_w)))
    left = min(max(cx - box_w // 2, 0), screen_w - box_w)
    top = min(max(cy - box_h // 2, 0), screen_h - box_h)
    return left, top, box_w, box_h


def zoom_to_local(x: float, y: float, coord_mode: str, box: tuple[int, int, int, int],
                  img_w: int, img_h: int) -> tuple[int, int]:
    """Réponse du modèle sur le recadrage -> pixels physiques locaux de l'écran."""
    left, top, w, h = box
    zx, zy = model_to_screen(x, y, coord_mode, img_w, img_h, w, h)
    return left + zx, top + zy


def element_under(x: float, y: float, elements: list[UIElement]) -> UIElement | None:
    """Plus petit élément dont le rectangle contient le point."""
    hits = [e for e in elements if e.contains(x, y)]
    return min(hits, key=lambda e: e.area) if hits else None


def snap_to_element(x: float, y: float, elements: list[UIElement],
                    radius: int = 12) -> UIElement | None:
    """Élément « visable » (bouton, onglet…) sous le point, ou à moins de `radius` px."""
    def snappable(e: UIElement) -> bool:
        return (e.control_type in SNAP_TYPES and e.has_rect
                and e.right - e.left <= SNAP_MAX_W and e.bottom - e.top <= SNAP_MAX_H)

    cands = [e for e in elements if snappable(e)]
    inside = [e for e in cands if e.contains(x, y)]
    if inside:
        return min(inside, key=lambda e: e.area)
    best, best_d = None, float(radius) + 0.5
    for e in cands:
        dx = max(e.left - x, 0, x - (e.right - 1))
        dy = max(e.top - y, 0, y - (e.bottom - 1))
        d = (dx * dx + dy * dy) ** 0.5
        if d < best_d:
            best, best_d = e, d
    return best


_NUM = r"-?\d+(?:\.\d+)?"


def parse_point(raw: str) -> tuple[float, float] | None:
    """Point dans une réponse : {"x":..,"y":..}, {"point_2d":[x,y]}, [x, y], (x, y)…

    Renvoie None si le modèle dit que la cible est absente ({"none": true}) ou si
    rien n'est lisible.
    """
    text = (raw or "").strip()
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            if data.get("none") or data.get("absent"):
                return None
            for key in ("point_2d", "point", "coordinate", "click"):
                v = data.get(key)
                if isinstance(v, (list, tuple)) and len(v) >= 2:
                    return float(v[0]), float(v[1])
            v = data.get("bbox_2d")
            if isinstance(v, (list, tuple)) and len(v) == 4:
                return (float(v[0]) + float(v[2])) / 2, (float(v[1]) + float(v[3])) / 2
            if "x" in data and "y" in data:
                try:
                    return float(data["x"]), float(data["y"])
                except (TypeError, ValueError):
                    return None
            action = data.get("action")
            if isinstance(action, dict) and "x" in action and "y" in action:
                return float(action["x"]), float(action["y"])
    m = re.search(rf"[\[(]\s*({_NUM})\s*,\s*({_NUM})\s*[\])]", text)
    if m:
        return float(m.group(1)), float(m.group(2))
    return None


# --- appels au modèle -----------------------------------------------------------

LOCATE_PROMPT = """Tu localises un élément d'interface sur une image.
Réponds UNIQUEMENT par un objet JSON, sans texte autour :
{{"x": X, "y": Y}}   avec {hint} : le CENTRE de l'élément.
Si l'élément n'est pas visible sur l'image : {{"none": true}}"""


def build_locate_messages(image_url: str, img_w: int, img_h: int, description: str,
                          coord_mode: str, context: str = "") -> list[dict]:
    text = f"Image : {img_w}x{img_h} px.\n"
    if context:
        text += f"{context}\n"
    text += f"Élément à trouver : {description}"
    return [
        {"role": "system", "content": LOCATE_PROMPT.format(hint=COORD_HINTS[coord_mode])},
        {"role": "user", "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]},
    ]


def image_data_url(img: Image.Image, quality: int = 85) -> str:
    import base64
    import io

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def locate(complete, image: Image.Image, description: str, coord_mode: str,
           jpeg_quality: int = 85, context: str = "") -> tuple[tuple[float, float] | None, str, float]:
    """Demande au modèle le centre de `description` sur `image`.

    Renvoie (point dans le repère du modèle ou None, réponse brute, secondes).
    """
    msgs = build_locate_messages(image_data_url(image, jpeg_quality), image.width,
                                 image.height, description, coord_mode, context)
    out = complete(msgs)
    if out is None:
        return None, "", 0.0
    raw, secs = out
    return parse_point(raw), raw, secs


@dataclass
class ZoomResult:
    local: tuple[int, int]               # point retenu, pixels physiques locaux
    moved: bool                          # le zoom a déplacé le point
    box: tuple[int, int, int, int] | None
    seconds: float = 0.0
    raw: str = ""


def refine_with_zoom(complete, frame: Frame, local: tuple[int, int], description: str,
                     coord_mode: str, crop_px: int = 768, align: int = 32,
                     jpeg_quality: int = 85, max_shift: float = 0.45) -> ZoomResult:
    """Recadre la pleine résolution autour de `local` et redemande la cible.

    Garde le point d'origine si le zoom échoue, si la cible n'est pas trouvée, ou si
    le nouveau point s'éloigne de plus de `max_shift` × la taille du recadrage (le
    modèle a sans doute trouvé un autre élément).
    """
    if frame.full is None:
        return ZoomResult(local, False, None)
    box = zoom_box(local[0], local[1], frame.screen_w, frame.screen_h, crop_px)
    left, top, w, h = box
    crop = frame.full.crop((left, top, left + w, top + h))
    img = resize_for_model(crop, max(crop_px, align), align)
    point, raw, secs = locate(complete, img, description, coord_mode, jpeg_quality,
                              context="C'est un agrandissement d'une partie de l'écran.")
    if point is None:
        return ZoomResult(local, False, box, secs, raw)
    new = zoom_to_local(point[0], point[1], coord_mode, box, img.width, img.height)
    if abs(new[0] - local[0]) > max_shift * w or abs(new[1] - local[1]) > max_shift * h:
        return ZoomResult(local, False, box, secs, raw)
    return ZoomResult(new, new != local, box, secs, raw)
