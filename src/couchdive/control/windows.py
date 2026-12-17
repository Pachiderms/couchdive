"""Fenêtres : liste, choix par numéro ou par titre, fermer / réduire / agrandir.

Problème corrigé : pour fermer ou surtout réduire une fenêtre, le modèle visait
au pixel les petits boutons de la barre de titre et se trompait souvent (bouton
voisin, autre fenêtre). Ici, l'action `window` agit directement sur la fenêtre
par l'API Win32 :

- fermer      : WM_CLOSE (comme le bouton ×, l'application peut demander
                d'enregistrer ; rien n'est tué) ;
- réduire     : ShowWindow(SW_MINIMIZE) ;
- agrandir    : ShowWindow(SW_MAXIMIZE) ;
- restaurer   : ShowWindow(SW_RESTORE) ;
- premier plan: restauration si réduite, puis SetForegroundWindow.

Le modèle reçoit à chaque étape la liste numérotée des fenêtres ouvertes
(`format_windows`) et désigne la fenêtre par son numéro. Avec un titre seul et
plusieurs fenêtres qui correspondent, le garde-fou demande confirmation
(`WindowChoice.ambiguous`).

La logique de choix (`match_windows`, `resolve_window`, `check_outcome`) est pure
et testée sous Linux ; `WindowManager` (ctypes, user32) ne tourne que sous Windows.
"""

from __future__ import annotations

import ctypes
import re
import unicodedata
from dataclasses import dataclass, field

OPS_FR = {"close": "fermer", "minimize": "réduire", "maximize": "agrandir",
          "restore": "restaurer", "focus": "mettre au premier plan"}

# Fenêtres jamais proposées : bureau, barre des tâches, calque de l'agent.
IGNORED_TITLES = {"program manager", "couchdive", "barre des taches", "taskbar"}


@dataclass
class WinInfo:
    hwnd: int
    title: str
    process: str = ""             # ex. chrome.exe
    minimized: bool = False
    maximized: bool = False
    active: bool = False
    id: int = 0                   # numéro montré au modèle (1, 2, …)


@dataclass
class WindowChoice:
    win: WinInfo | None
    candidates: list[WinInfo] = field(default_factory=list)
    error: str = ""

    @property
    def ambiguous(self) -> bool:
        return self.win is not None and len(self.candidates) > 1


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFD", (text or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[«»\"'’]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _state(w: WinInfo) -> str:
    bits = [w.process] if w.process else []
    if w.active:
        bits.append("active")
    if w.minimized:
        bits.append("réduite")
    elif w.maximized:
        bits.append("agrandie")
    return f" ({', '.join(bits)})" if bits else ""


def format_windows(wins: list[WinInfo], max_title: int = 70) -> str:
    return "\n".join(f"[{w.id}] « {w.title[:max_title]} »{_state(w)}" for w in wins)


def number(wins: list[WinInfo]) -> list[WinInfo]:
    for i, w in enumerate(wins, start=1):
        w.id = i
    return wins


def match_windows(wins: list[WinInfo], query: str) -> list[WinInfo]:
    """Fenêtres dont le titre correspond à `query`, de la plus sûre à la moins sûre :
    titre exact, puis titre qui contient la requête, puis nom du programme, puis
    tous les mots de la requête dans le titre. Insensible à la casse et aux accents."""
    q = _norm(query)
    if not q:
        return []
    exact = [w for w in wins if _norm(w.title) == q]
    if exact:
        return exact
    inside = [w for w in wins if q in _norm(w.title)]
    if inside:
        return inside
    proc = [w for w in wins if w.process and _norm(w.process.removesuffix(".exe")) == q]
    if proc:
        return proc
    words = q.split()
    return [w for w in wins if all(x in _norm(w.title) for x in words)]


def resolve_window(window: int | None, title: str, wins: list[WinInfo]) -> WindowChoice:
    """Fenêtre visée par une action `window`.

    Priorité : numéro de la liste, puis titre, puis fenêtre active. Plusieurs
    titres possibles : la fenêtre active si elle en fait partie, sinon la plus
    haute dans l'ordre d'empilement ; `ambiguous` est alors vrai (confirmation).
    """
    if window is not None:
        for w in wins:
            if w.id == window:
                return WindowChoice(w, [w])
        return WindowChoice(None, error=f"aucune fenêtre n° {window} dans la liste")
    if title.strip():
        found = match_windows(wins, title)
        if not found:
            return WindowChoice(None, error=f"aucune fenêtre ne correspond à « {title} »")
        best = next((w for w in found if w.active), found[0])
        return WindowChoice(best, found)
    active = next((w for w in wins if w.active), None)
    if active is None:
        return WindowChoice(None, error="aucune fenêtre active ; précise laquelle")
    return WindowChoice(active, [active])


def check_outcome(op: str, exists: bool, minimized: bool, maximized: bool,
                  foreground: bool) -> tuple[bool, str]:
    """L'état de la fenêtre après l'action correspond-il à ce qui était demandé ?"""
    if op == "close":
        return (not exists, "fenêtre fermée" if not exists else
                "fenêtre encore ouverte (une boîte de dialogue demande peut-être "
                "d'enregistrer)")
    if not exists:
        return False, "la fenêtre n'existe plus"
    if op == "minimize":
        return minimized, "fenêtre réduite" if minimized else "fenêtre PAS réduite"
    if op == "maximize":
        return maximized, "fenêtre agrandie" if maximized else "fenêtre PAS agrandie"
    if op == "restore":
        ok = not minimized and not maximized
        return ok, "fenêtre restaurée" if ok else "fenêtre PAS restaurée"
    if op == "focus":
        ok = foreground and not minimized
        return ok, "fenêtre au premier plan" if ok else "fenêtre PAS au premier plan"
    return False, f"opération inconnue : {op}"


def describe_target(choice: WindowChoice, title_query: str = "") -> str:
    w = choice.win
    text = f"« {w.title[:70]} »" if w else "?"
    if choice.ambiguous:
        others = ", ".join(f"[{c.id}] « {c.title[:40]} »" for c in choice.candidates[:5])
        text += (f" ({len(choice.candidates)} fenêtres correspondent à « {title_query} » : "
                 f"{others})")
    return text


# --- Windows (ctypes) -----------------------------------------------------------------

SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE = 3, 6, 9
WM_CLOSE = 0x0010
GWL_EXSTYLE, WS_EX_TOOLWINDOW, GW_OWNER = -20, 0x00000080, 4
DWMWA_CLOAKED = 14
VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x0002


class WindowManager:
    """Fenêtres de premier niveau du bureau, via user32 (Windows uniquement)."""

    def __init__(self, max_windows: int = 15):
        self.max_windows = max_windows

    def list(self) -> list[WinInfo]:
        try:
            return number(self._enum()[: self.max_windows])
        except Exception:
            return []      # hors Windows ou API indisponible : pas de liste

    def _enum(self) -> list[WinInfo]:
        import os

        import psutil
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        fg = user32.GetForegroundWindow()
        me = os.getpid()
        out: list[WinInfo] = []
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
                return True
            if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                return True
            cloaked = wintypes.DWORD()
            if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked),
                                            ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                return True        # fenêtre d'un autre bureau virtuel ou appli suspendue
            n = user32.GetWindowTextLengthW(hwnd)
            if n == 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if not title or _norm(title) in IGNORED_TITLES:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == me:
                return True        # calque et console de l'agent
            try:
                proc = psutil.Process(pid.value).name().lower()
            except Exception:
                proc = ""
            out.append(WinInfo(hwnd=int(hwnd), title=title, process=proc,
                               minimized=bool(user32.IsIconic(hwnd)),
                               maximized=bool(user32.IsZoomed(hwnd)),
                               active=int(hwnd) == int(fg or 0)))
            return True

        user32.EnumWindows(proto(visit), 0)      # ordre d'empilement, du haut vers le bas
        return out

    def state(self, hwnd: int) -> tuple[bool, bool, bool, bool]:
        """(existe, réduite, agrandie, au premier plan)."""
        user32 = ctypes.windll.user32
        exists = bool(user32.IsWindow(hwnd)) and bool(user32.IsWindowVisible(hwnd))
        return (exists, bool(user32.IsIconic(hwnd)), bool(user32.IsZoomed(hwnd)),
                int(user32.GetForegroundWindow() or 0) == hwnd)

    def apply(self, op: str, win: WinInfo) -> None:
        user32 = ctypes.windll.user32
        h = win.hwnd
        if not user32.IsWindow(h):
            raise RuntimeError(f"la fenêtre « {win.title} » n'existe plus")
        if op == "close":
            if not user32.PostMessageW(h, WM_CLOSE, 0, 0):
                raise RuntimeError("WM_CLOSE refusé")
        elif op == "minimize":
            user32.ShowWindow(h, SW_MINIMIZE)
        elif op == "maximize":
            user32.ShowWindow(h, SW_MAXIMIZE)
        elif op == "restore":
            user32.ShowWindow(h, SW_RESTORE)
        elif op == "focus":
            if user32.IsIconic(h):
                user32.ShowWindow(h, SW_RESTORE)
            if not user32.SetForegroundWindow(h):
                # Windows refuse souvent de changer le premier plan depuis un autre
                # processus : une pression d'Alt (sans effet visible) le débloque.
                user32.keybd_event(VK_MENU, 0, 0, 0)
                try:
                    user32.SetForegroundWindow(h)
                finally:
                    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        else:
            raise ValueError(f"opération inconnue : {op}")
