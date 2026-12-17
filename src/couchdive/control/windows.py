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
    title_match: bool = False     # le titre donné désigne cette seule fenêtre
    prior_closes: int = 0         # fenêtres déjà fermées dans la tâche (rempli par la boucle)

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


class IdBook:
    """Numéros stables : une fenêtre garde son numéro tant que l'agent tourne.

    Avant, les fenêtres étaient renumérotées à chaque étape (1, 2, 3… dans l'ordre
    d'empilement). Après une fermeture, tous les numéros glissaient : le modèle,
    qui relisait l'ancien numéro dans l'historique, fermait la fenêtre suivante.
    Un numéro n'est jamais réutilisé."""

    def __init__(self):
        self.ids: dict[int, int] = {}
        self.next = 1

    def assign(self, wins: list[WinInfo]) -> list[WinInfo]:
        for w in wins:
            if w.hwnd not in self.ids:
                self.ids[w.hwnd] = self.next
                self.next += 1
            w.id = self.ids[w.hwnd]
        return wins


def diff_windows(before: list[WinInfo], after: list[WinInfo]) -> str:
    """Fenêtres apparues, disparues, et changement de fenêtre active, en une phrase.

    C'est le signe le plus sûr qu'un fichier s'est ouvert ou qu'une fenêtre s'est
    fermée : plus fiable que la comparaison d'images."""
    old = {w.hwnd: w for w in before}
    new = {w.hwnd: w for w in after}
    parts = [f"nouvelle fenêtre : [{w.id}] « {w.title[:60]} »"
             for h, w in new.items() if h not in old]
    parts += [f"fenêtre fermée : « {w.title[:60]} »" for h, w in old.items() if h not in new]
    act_old = next((w.hwnd for w in before if w.active), None)
    act_new = next((w for w in after if w.active), None)
    if act_new is not None and act_new.hwnd != act_old and act_new.hwnd in old:
        parts.append(f"fenêtre active : [{act_new.id}] « {act_new.title[:60]} »")
    return " ; ".join(parts)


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
        w = next((w for w in wins if w.id == window), None)
        if w is None:
            return WindowChoice(None, error=f"aucune fenêtre n° {window} dans la liste")
        if not title.strip():
            return WindowChoice(w, [w])
        found = match_windows(wins, title)
        if w in found:
            return WindowChoice(w, [w], title_match=len(found) == 1)
        if len(found) == 1:
            # Numéro faux mais titre sans ambiguïté : le titre l'emporte (le modèle se
            # trompe plus souvent de numéro que de nom). Pour fermer, on confirmera.
            return WindowChoice(found[0], found, title_match=False)
        # Numéro et titre se contredisent : on n'agit pas au hasard.
        return WindowChoice(None, error=f"la fenêtre n° {window} est « {w.title[:60]} », "
                                        f"pas « {title} »")
    if title.strip():
        found = match_windows(wins, title)
        if not found:
            return WindowChoice(None, error=f"aucune fenêtre ne correspond à « {title} »")
        best = next((w for w in found if w.active), found[0])
        return WindowChoice(best, found, title_match=len(found) == 1)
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


# --- fenêtre de l'agent (pur) ---------------------------------------------------------

# Titre donné à la console de l'agent au démarrage : le Terminal Windows l'affiche comme
# titre de sa fenêtre, ce qui permet de la reconnaître même quand il n'est pas un
# processus parent de l'agent.
AGENT_TITLE = "CouchDive (agent)"
TERMINAL_PROCS = {"windowsterminal.exe", "conhost.exe", "openconsole.exe", "cmd.exe",
                  "powershell.exe", "pwsh.exe", "wezterm-gui.exe", "alacritty.exe",
                  "mintty.exe", "code.exe"}


def is_agent_window(hwnd: int, pid: int, title: str, own_pids: set[int],
                    own_hwnds: set[int]) -> bool:
    """Fenêtre de l'agent : son processus ou un parent, la fenêtre du terminal relevée
    au démarrage, ou une fenêtre qui porte le titre de la console de l'agent.

    Constaté le 17/12 : PowerShell ouvert depuis le menu Démarrer est confié au Terminal
    Windows (« terminal par défaut ») ; le Terminal n'est alors PAS un parent de
    l'agent. Sa fenêtre passait pour une fenêtre ordinaire, au premier plan : l'agent y
    lisait UIA et y tapait (ctrl+l, shell:downloads)."""
    return (pid in own_pids or int(hwnd) in own_hwnds
            or (AGENT_TITLE in (title or "")))


def is_terminal_process(name: str) -> bool:
    return (name or "").lower() in TERMINAL_PROCS


# Parents de l'agent dont les fenêtres sont les siennes : lanceurs et consoles.
LAUNCHER_PROCS = TERMINAL_PROCS | {"uv.exe", "uvx.exe", "python.exe", "pythonw.exe",
                                   "py.exe", "bash.exe", "sh.exe", "wsl.exe"}


def agent_ancestors(parents: list[tuple[int, str]]) -> set[int]:
    """Parents (du plus proche au plus lointain) retenus comme « l'agent » : on
    remonte tant que ce sont des lanceurs ou des consoles, et on s'arrête au premier
    autre processus.

    Constaté le 17/12 : PowerShell lancé du menu Démarrer a pour parent explorer.exe.
    Tous les parents étaient retenus : TOUTES les fenêtres de l'Explorateur étaient
    prises pour celles de l'agent et retirées de la liste. Le modèle ne voyait donc
    jamais l'Explorateur ouvert, et cherchait « Téléchargements » dans Firefox."""
    out: set[int] = set()
    for pid, name in parents:
        if (name or "").lower() not in LAUNCHER_PROCS:
            break
        out.add(pid)
    return out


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
        self.book = IdBook()
        self._own_pids: set[int] | None = None
        self._own_hwnds: set[int] = set()

    def mark_own_console(self) -> list[int]:
        """À appeler au démarrage, avant toute action : titre la console de l'agent et
        relève la fenêtre du terminal (celle du premier plan quand on lance l'agent,
        si c'est un terminal). Renvoie les fenêtres retenues."""
        import psutil
        from ctypes import wintypes

        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        try:
            kernel32.SetConsoleTitleW(AGENT_TITLE)
        except Exception:
            pass
        console = kernel32.GetConsoleWindow()
        if console:
            self._own_hwnds.add(int(console))
        fg = user32.GetForegroundWindow()
        if fg:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            try:
                name = psutil.Process(pid.value).name()
            except Exception:
                name = ""
            if pid.value in self.own_pids() or is_terminal_process(name):
                self._own_hwnds.add(int(fg))
        return sorted(self._own_hwnds)

    def _title(self, hwnd) -> str:
        user32 = ctypes.windll.user32
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def is_own(self, hwnd) -> bool:
        from ctypes import wintypes

        if not hwnd:
            return False
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return is_agent_window(int(hwnd), pid.value, self._title(hwnd), self.own_pids(),
                               self._own_hwnds)

    def own_window_at(self, x: int, y: int) -> bool:
        """Le point (bureau virtuel) tombe-t-il sur une fenêtre de l'agent ?"""
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        root = user32.GetAncestor(hwnd, 2) if hwnd else 0      # GA_ROOT
        return self.is_own(root or hwnd)

    def list(self) -> list[WinInfo]:
        try:
            return self.book.assign(self._enum()[: self.max_windows])
        except Exception:
            return []      # hors Windows ou API indisponible : pas de liste

    def own_pids(self) -> set[int]:
        """Processus de l'agent et ses parents (uv, PowerShell, Terminal Windows) :
        leurs fenêtres, dont la console où l'on tape les commandes, ne sont jamais
        proposées au modèle, donc jamais fermées par erreur."""
        if self._own_pids is None:
            import os

            pids = {os.getpid()}
            try:
                import psutil

                chain = []
                for p in psutil.Process().parents():
                    try:
                        chain.append((p.pid, p.name()))
                    except Exception:
                        break
                pids |= agent_ancestors(chain)
            except Exception:
                pass
            self._own_pids = pids
        return self._own_pids

    def _enum(self) -> list[WinInfo]:
        import psutil
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        fg = user32.GetForegroundWindow()
        own = self.own_pids()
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
            if is_agent_window(int(hwnd), pid.value, title, own, self._own_hwnds):
                return True        # calque, console et terminal de l'agent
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

    def foreground_is_own(self) -> bool:
        """Le premier plan est-il une fenêtre de l'agent (terminal où l'on tape) ?"""
        from ctypes import wintypes

        return self.is_own(ctypes.windll.user32.GetForegroundWindow())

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
            if int(user32.GetForegroundWindow() or 0) != h:
                # Dernier recours : rattacher l'entrée du fil de la fenêtre au premier plan
                # (souvent le terminal de l'agent) à celui de la cible, le temps du changement.
                kernel32 = ctypes.windll.kernel32
                fg = user32.GetForegroundWindow()
                fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                me = kernel32.GetCurrentThreadId()
                target = user32.GetWindowThreadProcessId(h, None)
                attached = [t for t in {fg_thread, target} if t and t != me
                            and user32.AttachThreadInput(me, t, True)]
                try:
                    user32.BringWindowToTop(h)
                    user32.SetForegroundWindow(h)
                    user32.SetFocus(h)
                finally:
                    for t in attached:
                        user32.AttachThreadInput(me, t, False)
        else:
            raise ValueError(f"opération inconnue : {op}")
