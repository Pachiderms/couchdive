"""Extraction des éléments cliquables de la fenêtre active via UI Automation.

Donner au petit modèle une liste « [12] Button 'Envoyer' » améliore fortement
la précision des clics par rapport aux coordonnées seules.
"""

from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass

CLICKABLE = {
    "Button", "MenuItem", "Hyperlink", "ListItem", "TabItem", "CheckBox",
    "RadioButton", "ComboBox", "Edit", "TreeItem", "SplitButton", "Document",
}


@dataclass
class UIElement:
    id: int
    name: str
    control_type: str
    cx: int                 # centre en pixels physiques du bureau virtuel
    cy: int
    left: int | None = None  # rectangle (pixels physiques du bureau virtuel)
    top: int | None = None
    right: int | None = None
    bottom: int | None = None
    hint: str = ""           # indice pour le modèle (ex. « double-clic pour ouvrir »)

    @property
    def has_rect(self) -> bool:
        return None not in (self.left, self.top, self.right, self.bottom)

    def contains(self, x: float, y: float) -> bool:
        return self.has_rect and self.left <= x < self.right and self.top <= y < self.bottom

    @property
    def area(self) -> int:
        return (self.right - self.left) * (self.bottom - self.top) if self.has_rect else 0


OPEN_HINT = "double-clic pour ouvrir"

# Programmes où un élément de liste (fichier, dossier, icône du bureau) s'ouvre par
# un double-clic ; un simple clic ne fait que le sélectionner.
DOUBLE_CLICK_APPS = {"explorer.exe"}


def open_hint(process: str, control_type: str) -> str:
    """Indice ajouté à un élément : fichiers et icônes de l'Explorateur et du bureau."""
    if (process or "").lower() in DOUBLE_CLICK_APPS and control_type == "ListItem":
        return OPEN_HINT
    return ""


def format_elements(elements: list[UIElement]) -> str:
    return "\n".join(f"[{e.id}] {e.control_type} '{e.name[:60]}'"
                     + (f" ({e.hint})" if e.hint else "") for e in elements)


def foreground_process_name() -> str:
    try:
        import psutil

        hwnd = ctypes.windll.user32.GetForegroundWindow()
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


class UIAReader:
    def __init__(self, max_elements: int = 80, time_budget_s: float = 0.25):
        # pywinauto est importé au premier `snapshot()`, donc dans le thread de l'agent :
        # COM y est initialisé en mode MTA, sans conflit avec Qt (STA dans le thread
        # principal), ce qui évite l'avertissement « Revert to STA COM threading mode ».
        self.desktop = None
        self.max_elements = max_elements
        self.time_budget_s = time_budget_s   # l'arbre UIA peut être lent : on coupe

    def snapshot(self) -> list[UIElement]:
        try:
            if self.desktop is None:
                from pywinauto import Desktop  # Windows uniquement

                self.desktop = Desktop(backend="uia")
        except Exception:
            return []
        t0 = time.perf_counter()
        try:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            win = self.desktop.window(handle=hwnd)
            process = foreground_process_name()
            out: list[UIElement] = []
            for el in win.descendants():
                if time.perf_counter() - t0 > self.time_budget_s or len(out) >= self.max_elements:
                    break
                info = el.element_info
                ctype = info.control_type or ""
                if ctype not in CLICKABLE or not info.visible or not info.enabled:
                    continue
                r = info.rectangle
                if r.width() <= 2 or r.height() <= 2:
                    continue
                out.append(UIElement(
                    id=len(out),
                    name=(info.name or "").strip(),
                    control_type=ctype,
                    cx=(r.left + r.right) // 2,
                    cy=(r.top + r.bottom) // 2,
                    left=r.left, top=r.top, right=r.right, bottom=r.bottom,
                    hint=open_hint(process, ctype),
                ))
            return out
        except Exception:
            return []   # appli sans accessibilité : le modèle se rabat sur les coordonnées
