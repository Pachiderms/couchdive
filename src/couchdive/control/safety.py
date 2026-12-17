"""Garde-fous : filtrage des actions sensibles (l'arrêt d'urgence est dans stop.py)."""

from __future__ import annotations

from enum import Enum

from couchdive.agent.actions import Click, Hotkey, Step, TypeText
from couchdive.perception.uia import UIElement, foreground_process_name

# Le double Échap (KillSwitch) est dans control/stop.py ; ré-exporté ici.
from couchdive.control.stop import KillSwitch  # noqa: E402,F401


class Decision(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    BLOCK = "block"


class SafetyGate:
    def __init__(self, confirm_keywords: list[str], whitelist: list[str], blacklist: list[str]):
        self.keywords = [k.lower() for k in confirm_keywords]
        self.whitelist = [a.lower() for a in whitelist]
        self.blacklist = [a.lower() for a in blacklist]

    def check(self, step: Step, elements: list[UIElement],
              hit: UIElement | None = None) -> tuple[Decision, str]:
        """`hit` : élément UIA sous la cible réelle du clic (même par coordonnées)."""
        app = foreground_process_name()
        if app and app in self.blacklist:
            return Decision.BLOCK, f"application interdite ({app})"
        if self.whitelist and app and app not in self.whitelist:
            return Decision.BLOCK, f"application hors liste blanche ({app})"

        a = step.action
        if isinstance(a, (Click, TypeText, Hotkey)) and step.risky:
            return Decision.CONFIRM, step.thought or "action signalée sensible"

        if isinstance(a, Click) and a.element_id is not None and 0 <= a.element_id < len(elements):
            name = elements[a.element_id].name.lower()
            if any(k in name for k in self.keywords):
                return Decision.CONFIRM, f"clic sur « {elements[a.element_id].name} »"

        # Clic par coordonnées qui tombe sur un bouton sensible (« Envoyer »…) :
        # même confirmation qu'avec element_id.
        if isinstance(a, Click) and hit is not None:
            name = (hit.name or "").lower()
            if any(k in name for k in self.keywords):
                return Decision.CONFIRM, f"clic sur « {hit.name} »"

        if isinstance(a, Hotkey) and {k.lower() for k in a.keys} >= {"shift", "delete"}:
            return Decision.CONFIRM, "suppression définitive (Maj+Suppr)"

        return Decision.ALLOW, ""
