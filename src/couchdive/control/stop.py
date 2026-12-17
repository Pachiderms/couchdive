"""Arrêt d'urgence : double Échap, Ctrl+C, arrêt dur de secours.

Principes :
- Un seul `threading.Event` (`stop_event`) est vérifié partout (boucle, attentes,
  frappe, déplacement de la souris, appel au modèle).
- Le double Échap est détecté par **scrutation** de `GetAsyncKeyState` dans un
  thread dédié : pas de hook clavier (que Windows peut retirer en silence si le
  processus est lent), pas de droits administrateur, pas besoin d'avoir le focus.
- Toute demande d'arrêt lance un minuteur : si l'arrêt propre n'a pas abouti
  après `grace_s` secondes, le processus est tué (`os._exit`). Une seconde
  demande pendant l'arrêt tue tout de suite.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable

VK_ESCAPE = 0x1B


class DoubleTap:
    """Détecte deux appuis rapprochés (logique pure, testable sans clavier).

    `debounce_s` ignore les rebonds trop rapprochés pour être deux appuis humains.
    """

    def __init__(self, window_s: float = 0.4, debounce_s: float = 0.05):
        self.window_s = window_s
        self.debounce_s = debounce_s
        self._last: float | None = None

    def press(self, now: float) -> bool:
        last = self._last
        if last is not None and now - last < self.debounce_s:
            return False
        self._last = now
        if last is not None and now - last <= self.window_s:
            self._last = None
            return True
        return False


class Shutdown:
    """Arrêt propre puis arrêt dur si besoin. Appelable depuis n'importe quel thread."""

    def __init__(self, stop_event: threading.Event, grace_s: float = 2.0,
                 exit_fn: Callable[[int], None] = os._exit):
        self.stop_event = stop_event
        self.grace_s = grace_s
        self._exit_fn = exit_fn
        self._callbacks: list[Callable[[], None]] = []
        self._lock = threading.Lock()
        self._triggered = False

    def on_stop(self, fn: Callable[[], None]) -> None:
        self._callbacks.append(fn)

    def trigger(self, reason: str) -> None:
        with self._lock:
            second = self._triggered
            self._triggered = True
        if second:
            print(f"[arrêt] {reason} : arrêt immédiat.", flush=True)
            self._exit_fn(1)
            return
        print(f"[arrêt] {reason} : arrêt de l'agent.", flush=True)
        self.stop_event.set()
        timer = threading.Timer(self.grace_s, self._hard_exit)
        timer.daemon = True
        timer.start()
        for fn in self._callbacks:
            try:
                fn()
            except Exception as e:          # un rappel qui plante ne bloque pas l'arrêt
                print(f"[arrêt] erreur pendant l'arrêt : {e}", file=sys.stderr, flush=True)

    def _hard_exit(self) -> None:
        print("[arrêt] l'arrêt propre a pris trop de temps : arrêt forcé.", flush=True)
        self._exit_fn(1)


def _escape_is_down_win32() -> bool:
    import ctypes

    return bool(ctypes.windll.user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)


class KillSwitch(threading.Thread):
    """Double Échap => `on_double_tap()`.

    `ignore()` renvoie True pendant que l'agent tape lui-même au clavier, pour qu'un
    Échap simulé ne déclenche pas l'arrêt.
    """

    def __init__(self, on_double_tap: Callable[[], None],
                 ignore: Callable[[], bool] = lambda: False,
                 is_down: Callable[[], bool] | None = None,
                 window_s: float = 0.4, poll_s: float = 0.01):
        super().__init__(daemon=True, name="KillSwitch")
        self.on_double_tap = on_double_tap
        self.ignore = ignore
        self.is_down = is_down
        self.detector = DoubleTap(window_s)
        self.poll_s = poll_s
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        is_down = self.is_down
        if is_down is None:
            if sys.platform != "win32":
                print("[arrêt] double Échap indisponible hors Windows ; utilise Ctrl+C.",
                      flush=True)
                return
            is_down = _escape_is_down_win32
        was_down = False
        while not self._halt.wait(self.poll_s):
            try:
                down = is_down()
            except Exception:
                down = False
            if down and not was_down and not self.ignore():
                if self.detector.press(time.perf_counter()):
                    self.on_double_tap()
            was_down = down
