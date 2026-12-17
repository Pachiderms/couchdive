"""Schéma des actions que le modèle peut demander, et parseur de sa sortie.

Le modèle doit répondre par UN objet JSON :
    {"thought": "...", "risky": false, "action": {"type": "click", "element_id": 12}}

Note : GUI-Owl et UI-TARS ont aussi leur format d'action natif. Si tu préfères
l'utiliser, écris un adaptateur qui le convertit vers `Step` dans `parse_step`.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, Field, ValidationError


class Click(BaseModel):
    type: Literal["click"]
    element_id: Optional[int] = None      # prioritaire si fourni (arbre UIA)
    x: Optional[float] = None             # sinon coordonnées dans le repère du modèle
    y: Optional[float] = None
    button: Literal["left", "right"] = "left"
    double: bool = False
    screen: Optional[int] = None          # écran des coordonnées (plusieurs captures)
    target: str = ""                      # description courte de la cible (passage zoom)


class DoubleClick(Click):
    """Double-clic : ouvre un fichier, un dossier ou une icône du bureau.

    Sous-classe de `Click` : même résolution de cible (zoom, aimantation UIA) et
    mêmes garde-fous (`isinstance(a, Click)` reste vrai).
    """
    type: Literal["double_click"]


class WindowAction(BaseModel):
    """Fermer, réduire, agrandir, restaurer ou mettre au premier plan une fenêtre.

    Passe par l'API Windows (`control/windows.py`), sans viser les boutons de la
    barre de titre au pixel. La fenêtre est désignée par son numéro dans la liste
    des fenêtres ouvertes (`window`), sinon par une partie de son titre (`title`),
    sinon c'est la fenêtre active.
    """
    type: Literal["window"]
    op: Literal["close", "minimize", "maximize", "restore", "focus"]
    window: Optional[int] = None
    title: str = ""


class MediaAction(BaseModel):
    """Lecture audio/vidéo par Windows (`perception/media.py`) : pause, lecture,
    suivant, précédent. `pause` ne relance jamais une lecture, contrairement à la
    touche lecture/pause ou au bouton du lecteur. `app` : nom du lecteur (Spotify,
    Chrome…), sinon celui qui joue."""
    type: Literal["media"]
    op: Literal["pause", "play", "next", "previous"]
    app: str = ""


class OpenFolder(BaseModel):
    """Ouvre un dossier dans l'Explorateur (`control/folders.py`) : dossier connu
    (Téléchargements, Documents, Bureau…, « explorateur » = Accueil) ou chemin complet.
    Réutilise une fenêtre de l'Explorateur déjà ouverte. N'ouvre jamais un fichier."""
    type: Literal["open_folder"]
    folder: str


class TypeText(BaseModel):
    type: Literal["type"]
    text: str
    submit: bool = False                  # appuie sur Entrée après


class Hotkey(BaseModel):
    type: Literal["hotkey"]
    keys: list[str]                       # ex: ["ctrl", "s"]


class Scroll(BaseModel):
    type: Literal["scroll"]
    dy: int                               # négatif = vers le bas
    x: Optional[float] = None
    y: Optional[float] = None
    screen: Optional[int] = None


class Point(BaseModel):
    """Montre un endroit à l'utilisateur sans agir (mode guide)."""
    type: Literal["point"]
    x: float
    y: float
    label: str = ""
    screen: Optional[int] = None


class Wait(BaseModel):
    type: Literal["wait"]
    seconds: float = 1.0


class Say(BaseModel):
    type: Literal["say"]
    text: str


class Done(BaseModel):
    type: Literal["done"]
    summary: str = ""


Action = Annotated[
    Union[Click, DoubleClick, WindowAction, MediaAction, OpenFolder, TypeText, Hotkey, Scroll, Point, Wait, Say, Done],
    Field(discriminator="type"),
]


class Step(BaseModel):
    intent: Optional[Literal["repondre", "agir"]] = None   # décision prise en premier
    thought: str = ""
    risky: bool = False                   # le modèle signale lui-même une action sensible
    action: Action


class ParseError(ValueError):
    pass


_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json(raw: str) -> str:
    m = _JSON_FENCE.search(raw)
    if m:
        return m.group(1)
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ParseError(f"Aucun JSON trouvé dans : {raw[:200]!r}")
    return raw[start : end + 1]


_TRUNC_SAY = re.compile(r'"type"\s*:\s*"say"\s*,\s*"text"\s*:\s*"((?:[^"\\]|\\.)*)\\?$', re.DOTALL)
_INTENT = re.compile(r'"intent"\s*:\s*"(repondre|agir)"')


def recover_truncated_say(raw: str) -> Step | None:
    """Réponse `say` coupée par max_tokens (JSON non fermé) : garde le texte reçu.

    Sans danger : say ne touche pas à la machine. Toute autre action coupée reste
    une erreur (on n'exécute jamais une action incomplète)."""
    m = _TRUNC_SAY.search(raw.rstrip())
    if not m:
        return None
    try:                                  # (une barre oblique finale coupée est ignorée)
        text = json.loads(f'"{m.group(1)}"').strip()
    except json.JSONDecodeError:
        return None
    if not text:
        return None
    im = _INTENT.search(raw)
    return Step(intent=im.group(1) if im else None, thought="(réponse coupée)",
                action=Say(type="say", text=text + " …"))


def parse_step(raw: str) -> Step:
    try:
        data = json.loads(_extract_json(raw))
    except (json.JSONDecodeError, ParseError) as e:
        step = recover_truncated_say(raw)
        if step is not None:
            return step
        if isinstance(e, ParseError):
            raise
        raise ParseError(f"JSON invalide : {e}") from e
    try:
        return Step.model_validate(data)
    except ValidationError as e:
        raise ParseError(f"Action invalide : {e.errors()[:2]}") from e
