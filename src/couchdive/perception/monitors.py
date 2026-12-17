"""Écrans : liste, choix, disposition dans le bureau virtuel de Windows.

Le bureau virtuel de Windows réunit tous les écrans dans un même repère, en pixels
physiques (le processus est en DPI Per-Monitor V2, voir `main.set_dpi_awareness`).
L'écran principal commence en (0, 0) ; un écran placé à sa gauche ou au-dessus a
des coordonnées négatives. Chaque écran a sa propre échelle (100 %, 125 %, 150 %…).

Les écrans sont numérotés à partir de 1, dans l'ordre de `list_monitors()` : ce
sont les numéros de `tasks.ps1 monitors`, de `perception.monitors` et du champ
`screen` des actions. Ils peuvent différer des numéros des Paramètres de Windows.

Tout est pur ici, sauf `list_monitors()` et `active_monitor()` (Win32, importés
dans les fonctions) : la logique se teste sous Linux avec des écrans simulés.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass


@dataclass(frozen=True)
class Monitor:
    index: int              # numéro CouchDive, à partir de 1
    device: str             # nom GDI, ex. \\.\DISPLAY2 (sert à retrouver dxcam et Qt)
    left: int               # position dans le bureau virtuel, pixels physiques
    top: int
    width: int
    height: int
    scale: float = 1.0      # 1.25 pour 125 %
    primary: bool = False
    handle: int = 0         # HMONITOR (0 pour un écran simulé)

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def label(self) -> str:
        return f"Écran {self.index}"


# --- logique pure -------------------------------------------------------------

def order_monitors(monitors: list[Monitor]) -> list[Monitor]:
    """Principal d'abord, puis de gauche à droite et de haut en bas ; renumérote."""
    ordered = sorted(monitors, key=lambda m: (not m.primary, m.left, m.top))
    return [Monitor(i + 1, m.device, m.left, m.top, m.width, m.height, m.scale,
                    m.primary, m.handle) for i, m in enumerate(ordered)]


def parse_monitor_spec(spec) -> str | list[int]:
    """`perception.monitors` : "active", "primary", "all", un numéro ou une liste."""
    if spec is None:
        return "active"
    if isinstance(spec, bool):
        raise ValueError(f"perception.monitors invalide : {spec!r}")
    if isinstance(spec, int):
        return [spec]
    if isinstance(spec, str):
        s = spec.strip().lower()
        if s in ("active", "primary", "all"):
            return s
        if s.isdigit():
            return [int(s)]
        parts = [p.strip() for p in s.split(",") if p.strip()]
        if parts and all(p.isdigit() for p in parts):
            return [int(p) for p in parts]
        raise ValueError(f"perception.monitors invalide : {spec!r} "
                         "(active, primary, all, ou numéros d'écran)")
    if isinstance(spec, (list, tuple)):
        out = [int(v) for v in spec]
        if not out:
            raise ValueError("perception.monitors : liste vide")
        return out
    raise ValueError(f"perception.monitors invalide : {spec!r}")


def select_monitors(spec, monitors: list[Monitor], active: int | None,
                    max_screens: int = 3) -> list[Monitor]:
    """Écrans à capturer pour une étape. L'écran actif passe toujours en premier
    quand il fait partie de la sélection (il est gardé si `max_screens` coupe)."""
    if not monitors:
        raise RuntimeError("Aucun écran détecté.")
    by_index = {m.index: m for m in monitors}
    primary = next((m for m in monitors if m.primary), monitors[0])
    act = by_index.get(active or -1, primary)
    mode = parse_monitor_spec(spec)
    if mode == "active":
        return [act]
    if mode == "primary":
        return [primary]
    if mode == "all":
        chosen = list(monitors)
    else:
        unknown = [i for i in mode if i not in by_index]
        if unknown:
            raise ValueError(f"Écran(s) inconnu(s) : {unknown}. Écrans présents : "
                             f"{sorted(by_index)} (voir tasks.ps1 monitors)")
        chosen = [by_index[i] for i in dict.fromkeys(mode)]
    if act in chosen:
        chosen.remove(act)
        chosen.insert(0, act)
    return chosen[:max(1, max_screens)]


def monitor_at(x: float, y: float, monitors: list[Monitor]) -> Monitor | None:
    for m in monitors:
        if m.contains(x, y):
            return m
    return None


def nearest_monitor(x: float, y: float, monitors: list[Monitor]) -> Monitor:
    """Écran qui contient le point, sinon le plus proche (comme MONITOR_DEFAULTTONEAREST)."""
    m = monitor_at(x, y, monitors)
    if m is not None:
        return m

    def dist2(m: Monitor) -> float:
        dx = max(m.left - x, 0, x - (m.right - 1))
        dy = max(m.top - y, 0, y - (m.bottom - 1))
        return dx * dx + dy * dy

    return min(monitors, key=dist2)


def virtual_bounds(monitors: list[Monitor]) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) du bureau virtuel."""
    return (min(m.left for m in monitors), min(m.top for m in monitors),
            max(m.right for m in monitors), max(m.bottom for m in monitors))


def relative_position(m: Monitor, ref: Monitor) -> str:
    """Position de `m` par rapport à `ref`, en français (« à gauche de l'écran 1 »)."""
    if m.index == ref.index:
        return ""
    cx, cy = m.left + m.width / 2, m.top + m.height / 2
    rx, ry = ref.left + ref.width / 2, ref.top + ref.height / 2
    horiz = "à droite" if m.left >= ref.right else "à gauche" if m.right <= ref.left else ""
    vert = "en dessous" if m.top >= ref.bottom else "au-dessus" if m.bottom <= ref.top else ""
    if not horiz and not vert:     # chevauchement (écrans dupliqués ou décalés)
        if abs(cx - rx) >= abs(cy - ry):
            horiz = "à droite" if cx > rx else "à gauche"
        else:
            vert = "en dessous" if cy > ry else "au-dessus"
    where = " et ".join(p for p in (horiz, vert) if p)
    return f"{where} de l'écran {ref.index}"


def describe_layout(shown: list[Monitor], active: Monitor | None) -> str:
    """Une ligne par écran envoyé au modèle, avec sa position relative."""
    ref = next((m for m in shown if m.primary), shown[0])
    lines = []
    for m in shown:
        tags = []
        if active is not None and m.index == active.index:
            tags.append("actif")
        if m.primary:
            tags.append("principal")
        rel = relative_position(m, ref)
        if rel:
            tags.append(rel)
        tail = f" ({', '.join(tags)})" if tags else ""
        lines.append(f"- {m.label()}{tail}")
    return "\n".join(lines)


def to_local_logical(x: float, y: float, origin_x: float, origin_y: float,
                     dpr: float) -> tuple[float, float]:
    """Point du bureau virtuel (pixels physiques) -> point local d'une fenêtre Qt
    posée sur un écran d'origine physique (origin_x, origin_y) et d'échelle `dpr`."""
    return (x - origin_x) / dpr, (y - origin_y) / dpr


def format_monitor(m: Monitor) -> str:
    flags = " principal" if m.primary else ""
    return (f"{m.index}. {m.device:<14} {m.width}x{m.height} en ({m.left}, {m.top})  "
            f"échelle {round(m.scale * 100)} %{flags}")


# --- Windows ------------------------------------------------------------------

def list_monitors() -> list[Monitor]:
    """Écrans du bureau (Win32 EnumDisplayMonitors), en pixels physiques.

    Le processus doit être en DPI Per-Monitor V2 avant l'appel, sinon Windows
    renvoie des tailles et positions mises à l'échelle.
    """
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    shcore = getattr(ctypes.windll, "shcore", None)

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    found: list[Monitor] = []
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                                   ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def callback(hmon, _hdc, _rect, _data):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return 1
        r = info.rcMonitor
        scale = 1.0
        if shcore is not None:
            dx, dy = wintypes.UINT(), wintypes.UINT()
            if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                scale = dx.value / 96.0
        found.append(Monitor(0, info.szDevice, r.left, r.top, r.right - r.left,
                             r.bottom - r.top, scale, bool(info.dwFlags & 1),
                             int(hmon or 0)))
        return 1

    user32.EnumDisplayMonitors(None, None, proc_type(callback), 0)
    return order_monitors(found)


def active_monitor(monitors: list[Monitor]) -> Monitor:
    """Écran de la fenêtre au premier plan, sinon celui du curseur, sinon le principal."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    by_handle = {m.handle: m for m in monitors if m.handle}
    try:
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            h = user32.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST
            if h and int(h) in by_handle:
                return by_handle[int(h)]
    except Exception:
        pass
    try:
        pt = wintypes.POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            return nearest_monitor(pt.x, pt.y, monitors)
    except Exception:
        pass
    return next((m for m in monitors if m.primary), monitors[0])


def main() -> int:
    """`python -m couchdive.perception.monitors` : liste les écrans (tasks.ps1 monitors)."""
    from couchdive.main import set_dpi_awareness

    set_dpi_awareness()
    try:
        monitors = list_monitors()
    except Exception as e:
        print(f"Impossible de lister les écrans (Windows uniquement) : {e}")
        return 1
    print("Écrans (pixels physiques, repère du bureau virtuel) :")
    for m in monitors:
        print("  " + format_monitor(m))
    left, top, right, bottom = virtual_bounds(monitors)
    print(f"Bureau virtuel : ({left}, {top}) → ({right}, {bottom})")
    try:
        print(f"Écran actif maintenant : {active_monitor(monitors).index}")
    except Exception:
        pass
    print("\nDans config.yaml, perception.monitors : active (défaut), primary, all, "
          "ou une liste de numéros, ex. [1, 2].")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
