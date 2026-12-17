"""Exécution des actions : souris et clavier via pynput."""

from __future__ import annotations

import threading
import time

from couchdive.agent.actions import (
    Action, Click, DoubleClick, Hotkey, Point, Scroll, TypeText, Wait,
)
from couchdive.perception.screen import Snapshot
from couchdive.perception.uia import UIElement


class Executor:
    def __init__(self, coord_mode: str, move_duration_s: float = 0.12,
                 stop_event: threading.Event | None = None):
        from pynput.keyboard import Controller as KController, Key
        from pynput.mouse import Button, Controller as MController

        self.mouse, self.kb = MController(), KController()
        self.Key, self.Button = Key, Button
        self.coord_mode = coord_mode
        self.move_duration_s = move_duration_s
        self.stop_event = stop_event or threading.Event()
        self._injecting = 0                 # > 0 pendant que l'agent tape au clavier
        self._inject_end = 0.0
        self._lock = threading.Lock()

    # --- arrêt d'urgence ----------------------------------------------------------
    def is_injecting(self, margin_s: float = 0.15) -> bool:
        """Vrai pendant (et juste après) une frappe de l'agent : le double Échap l'ignore."""
        with self._lock:
            return self._injecting > 0 or time.perf_counter() - self._inject_end < margin_s

    def _begin_inject(self) -> None:
        with self._lock:
            self._injecting += 1

    def _end_inject(self) -> None:
        with self._lock:
            self._injecting -= 1
            self._inject_end = time.perf_counter()

    def release_all(self) -> None:
        """Relâche modificateurs et boutons (appelé à l'arrêt pour ne rien laisser enfoncé)."""
        for name in ("ctrl", "ctrl_l", "ctrl_r", "shift", "shift_l", "shift_r",
                     "alt", "alt_l", "alt_r", "alt_gr", "cmd", "cmd_l", "cmd_r"):
            k = getattr(self.Key, name, None)
            if k is not None:
                try:
                    self.kb.release(k)
                except Exception:
                    pass
        for b in (self.Button.left, self.Button.right):
            try:
                self.mouse.release(b)
            except Exception:
                pass

    def _stopped(self) -> bool:
        return self.stop_event.is_set()

    # --- résolution de la cible -------------------------------------------------
    def target(self, action, snap: Snapshot, elements: list[UIElement]) -> tuple[int, int] | None:
        """Cible en pixels du bureau virtuel (négatifs possibles à gauche / au-dessus)."""
        eid = getattr(action, "element_id", None)
        if eid is not None and 0 <= eid < len(elements):
            e = elements[eid]              # UIA donne déjà des coordonnées du bureau virtuel
            return e.cx, e.cy
        x, y = getattr(action, "x", None), getattr(action, "y", None)
        if x is None or y is None:
            return None
        frame = snap.frame_for(getattr(action, "screen", None))
        return frame.to_desktop(x, y, self.coord_mode)

    # --- primitives -------------------------------------------------------------
    def _move(self, x: int, y: int) -> None:
        """Mouvement court et visible (l'utilisateur voit où va le curseur)."""
        sx, sy = self.mouse.position
        n = max(1, int(self.move_duration_s / 0.01))
        for i in range(1, n + 1):
            if self._stopped():
                return
            t = i / n
            self.mouse.position = (sx + (x - sx) * t, sy + (y - sy) * t)
            time.sleep(0.01)

    def _key(self, name: str):
        name = name.lower()
        aliases = {"control": "ctrl", "win": "cmd", "windows": "cmd", "return": "enter",
                   "escape": "esc", "del": "delete"}
        name = aliases.get(name, name)
        if hasattr(self.Key, name):
            return getattr(self.Key, name)
        if len(name) == 1:
            return name
        raise ValueError(f"Touche inconnue : {name}")

    # --- exécution --------------------------------------------------------------
    def execute(self, action: Action, snap: Snapshot, elements: list[UIElement],
                pos: tuple[int, int] | None = None) -> None:
        """`pos` : cible déjà résolue (zoom, aimantation UIA) ; sinon calculée ici."""
        if self._stopped():
            return
        if isinstance(action, Click):
            pos = pos or self.target(action, snap, elements)
            if pos is None:
                raise ValueError("Click sans cible")
            self._move(*pos)
            if self._stopped():
                return
            btn = self.Button.right if action.button == "right" else self.Button.left
            double = action.double or isinstance(action, DoubleClick)
            self.mouse.click(btn, 2 if double else 1)

        elif isinstance(action, TypeText):
            self._begin_inject()
            try:
                for ch in action.text:         # caractère par caractère : interruptible
                    if self._stopped():
                        return
                    self.kb.type(ch)           # gère les accents (unicode)
                if action.submit and not self._stopped():
                    self.kb.tap(self.Key.enter)
            finally:
                self._end_inject()

        elif isinstance(action, Hotkey):
            keys = [self._key(k) for k in action.keys]
            self._begin_inject()
            try:
                for k in keys:
                    self.kb.press(k)
            finally:
                for k in reversed(keys):
                    self.kb.release(k)
                self._end_inject()

        elif isinstance(action, Scroll):
            pos = pos or self.target(action, snap, elements)
            if pos:
                self._move(*pos)
            self.mouse.scroll(0, action.dy)

        elif isinstance(action, Wait):
            self.stop_event.wait(min(action.seconds, 10))

        elif isinstance(action, Point):
            pass  # affichage seulement (géré par l'overlay)
