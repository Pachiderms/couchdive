"""Extraction des éléments cliquables de la fenêtre active via UI Automation.

Donner au petit modèle une liste « [12] Button 'Envoyer' » améliore fortement
la précision des clics par rapport aux coordonnées seules.
"""

from __future__ import annotations

import ctypes
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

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


# Programmes dont le texte affiché est lu par UIA (TextPattern) et donné au modèle :
# leur texte est trop petit pour être lu sur la capture réduite (constaté le 17/12 :
# « ls n'affiche rien » alors que la sortie était à l'écran).
TEXT_PROCS = {"windowsterminal.exe", "conhost.exe", "openconsole.exe", "cmd.exe",
              "powershell.exe", "pwsh.exe", "notepad.exe"}
# Terminaux sans accessibilité : leur texte ne peut pas être lu par Windows.
NO_TEXT_PROCS = {"mintty.exe", "alacritty.exe", "wezterm-gui.exe"}


def tail_text(text: str, max_lines: int = 30, max_chars: int = 2500) -> str:
    """Dernières lignes non vides d'un texte de terminal (sans les blancs de fin)."""
    lines = [ln.rstrip() for ln in (text or "").replace("\r\n", "\n").replace("\r", "\n")
             .split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    out = "\n".join(lines[-max_lines:]).strip("\n")
    if len(out) > max_chars:
        out = "…" + out[-max_chars:]
    return out


def foreground_process_name() -> str:
    try:
        import psutil

        hwnd = ctypes.windll.user32.GetForegroundWindow()
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


@dataclass
class Node:
    """Ce que `collect` lit d'un élément UIA (testable sans Windows)."""
    name: str
    control_type: str
    visible: bool
    enabled: bool
    rect: tuple[int, int, int, int]      # left, top, right, bottom


def collect(root, read: Callable[[object], Node], children: Callable[[object], list],
            max_elements: int, budget_s: float, clock: Callable[[], float],
            process: str = "") -> tuple[list[UIElement], str]:
    """Parcours de l'arbre UIA niveau par niveau, avec un budget de temps.

    Ce qui est trouvé avant la fin du budget est gardé (statut « partiel »).
    Avant, `descendants()` construisait d'abord la liste complète de l'arbre
    (plusieurs secondes pour Chrome ou l'Explorateur) ; le budget était alors
    dépassé dès le premier élément et la liste revenait VIDE : le modèle citait
    des element_id qui n'existaient pas et ne pouvait pas être aimanté.
    Les sous-arbres invisibles (hors écran) ne sont pas parcourus.
    """
    t0 = clock()
    out: list[UIElement] = []
    queue = deque(children(root))
    status = "complet"
    while queue:
        if clock() - t0 > budget_s:
            status = "partiel"
            break
        if len(out) >= max_elements:
            status = "plafond"
            break
        el = queue.popleft()
        try:
            n = read(el)
        except Exception:
            continue
        if not n.visible:
            continue
        l, t, r, b = n.rect
        if (n.control_type in CLICKABLE and n.enabled and r - l > 2 and b - t > 2):
            out.append(UIElement(id=len(out), name=(n.name or "").strip(),
                                 control_type=n.control_type, cx=(l + r) // 2,
                                 cy=(t + b) // 2, left=l, top=t, right=r, bottom=b,
                                 hint=open_hint(process, n.control_type)))
        try:
            queue.extend(children(el))
        except Exception:
            pass
    return out, status


class UIAReader:
    def __init__(self, max_elements: int = 80, time_budget_s: float = 0.5):
        # pywinauto est importé au premier `snapshot()`, donc dans le thread de l'agent :
        # COM y est initialisé en mode MTA, sans conflit avec Qt (STA dans le thread
        # principal), ce qui évite l'avertissement « Revert to STA COM threading mode ».
        self._info_cls = None
        self.max_elements = max_elements
        self.time_budget_s = time_budget_s   # l'arbre UIA peut être lent : on coupe
        self.last_status = ""                # complet, partiel, plafond, erreur…

    @staticmethod
    def _read(info) -> Node:
        r = info.rectangle
        return Node(info.name or "", info.control_type or "", bool(info.visible),
                    bool(info.enabled), (r.left, r.top, r.right, r.bottom))

    def read_text(self, hwnd: int, budget_s: float = 0.3, max_nodes: int = 200) -> str:
        """Texte visible de la fenêtre (TextPattern UIA : Terminal Windows, console,
        Bloc-notes). Cherche le premier élément qui le fournit ; "" sinon."""
        try:
            from pywinauto.uia_element_info import UIAElementInfo  # Windows uniquement
            from pywinauto.uia_defines import get_elem_interface
        except Exception:
            return ""
        t0 = time.perf_counter()
        queue = deque([UIAElementInfo(hwnd)])
        seen = 0
        while queue and seen < max_nodes and time.perf_counter() - t0 < budget_s:
            info = queue.popleft()
            seen += 1
            try:
                iface = get_elem_interface(info.element, "Text")
            except Exception:
                iface = None
            if iface is not None:
                try:
                    ranges = iface.GetVisibleRanges()
                    parts = [ranges.GetElement(k).GetText(-1) for k in range(ranges.Length)]
                    text = "\n".join(parts)
                except Exception:
                    text = iface.DocumentRange.GetText(20000)
                if text and text.strip():
                    return text
            try:
                queue.extend(info.children())
            except Exception:
                pass
        return ""

    def snapshot(self, hwnd: int | None = None) -> list[UIElement]:
        """Éléments de la fenêtre `hwnd` (par défaut : celle du premier plan)."""
        try:
            if self._info_cls is None:
                from pywinauto.uia_element_info import UIAElementInfo  # Windows uniquement

                self._info_cls = UIAElementInfo
        except Exception as e:
            self.last_status = f"erreur: pywinauto ({type(e).__name__})"
            return []
        try:
            hwnd = hwnd or ctypes.windll.user32.GetForegroundWindow()
            if not hwnd:
                self.last_status = "pas de fenêtre active"
                return []
            root = self._info_cls(hwnd)
            out, self.last_status = collect(root, self._read, lambda i: i.children(),
                                            self.max_elements, self.time_budget_s,
                                            time.perf_counter, foreground_process_name())
            if not out and self.last_status == "complet":
                self.last_status = "vide (appli sans accessibilité ?)"
            return out
        except Exception as e:
            # appli sans accessibilité : le modèle se rabat sur les coordonnées
            self.last_status = f"erreur: {type(e).__name__}: {e}"[:120]
            return []
