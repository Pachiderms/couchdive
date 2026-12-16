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
    cx: int                 # centre en pixels écran physiques
    cy: int


def format_elements(elements: list[UIElement]) -> str:
    return "\n".join(f"[{e.id}] {e.control_type} '{e.name[:60]}'" for e in elements)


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
        from pywinauto import Desktop  # Windows uniquement

        self.desktop = Desktop(backend="uia")
        self.max_elements = max_elements
        self.time_budget_s = time_budget_s   # l'arbre UIA peut être lent : on coupe

    def snapshot(self) -> list[UIElement]:
        t0 = time.perf_counter()
        try:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            win = self.desktop.window(handle=hwnd)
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
                ))
            return out
        except Exception:
            return []   # appli sans accessibilité : le modèle se rabat sur les coordonnées
