"""Exécution des actions : souris et clavier via pynput."""

from __future__ import annotations

import time

from couchdive.agent.actions import Action, Click, Hotkey, Point, Scroll, TypeText, Wait
from couchdive.control.coords import model_to_screen
from couchdive.perception.screen import Frame
from couchdive.perception.uia import UIElement


class Executor:
    def __init__(self, coord_mode: str, move_duration_s: float = 0.12):
        from pynput.keyboard import Controller as KController, Key
        from pynput.mouse import Button, Controller as MController

        self.mouse, self.kb = MController(), KController()
        self.Key, self.Button = Key, Button
        self.coord_mode = coord_mode
        self.move_duration_s = move_duration_s

    # --- résolution de la cible -------------------------------------------------
    def target(self, action, frame: Frame, elements: list[UIElement]) -> tuple[int, int] | None:
        eid = getattr(action, "element_id", None)
        if eid is not None and 0 <= eid < len(elements):
            e = elements[eid]
            return e.cx, e.cy
        x, y = getattr(action, "x", None), getattr(action, "y", None)
        if x is None or y is None:
            return None
        return model_to_screen(x, y, self.coord_mode, frame.img_w, frame.img_h,
                               frame.screen_w, frame.screen_h)

    # --- primitives -------------------------------------------------------------
    def _move(self, x: int, y: int) -> None:
        """Mouvement court et visible (l'utilisateur voit où va le curseur)."""
        sx, sy = self.mouse.position
        n = max(1, int(self.move_duration_s / 0.01))
        for i in range(1, n + 1):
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
    def execute(self, action: Action, frame: Frame, elements: list[UIElement]) -> None:
        if isinstance(action, Click):
            pos = self.target(action, frame, elements)
            if pos is None:
                raise ValueError("Click sans cible")
            self._move(*pos)
            btn = self.Button.right if action.button == "right" else self.Button.left
            self.mouse.click(btn, 2 if action.double else 1)

        elif isinstance(action, TypeText):
            self.kb.type(action.text)          # gère les accents (unicode)
            if action.submit:
                self.kb.tap(self.Key.enter)

        elif isinstance(action, Hotkey):
            keys = [self._key(k) for k in action.keys]
            for k in keys:
                self.kb.press(k)
            for k in reversed(keys):
                self.kb.release(k)

        elif isinstance(action, Scroll):
            pos = self.target(action, frame, elements)
            if pos:
                self._move(*pos)
            self.mouse.scroll(0, action.dy)

        elif isinstance(action, Wait):
            time.sleep(min(action.seconds, 10))

        elif isinstance(action, Point):
            pass  # affichage seulement (géré par l'overlay)
