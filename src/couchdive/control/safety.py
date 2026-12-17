"""Garde-fous : arrêt d'urgence (double Échap) et filtrage des actions sensibles."""

from __future__ import annotations

import threading
import time
from enum import Enum

from couchdive.agent.actions import Click, Hotkey, Step, TypeText
from couchdive.perception.uia import UIElement, foreground_process_name

LLKHF_INJECTED = 0x10   # drapeau Windows : touche simulée par un programme


class KillSwitch:
    """Double Échap (< 0,4 s) => stop_event. Ignore les touches simulées par l'agent lui-même."""

    def __init__(self, stop_event: threading.Event, window_s: float = 0.4):
        from pynput import keyboard

        self.stop_event = stop_event
        self.window_s = window_s
        self._last_esc = 0.0
        self._keyboard = keyboard
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            win32_event_filter=self._filter,
        )

    def _filter(self, msg, data):
        # Renvoyer False : la touche va quand même au système, mais _on_press ne la voit pas.
        # Ainsi un Échap tapé par l'agent ne déclenche pas l'arrêt d'urgence.
        if data.flags & LLKHF_INJECTED:
            return False
        return True

    def _on_press(self, key):
        if key == self._keyboard.Key.esc:
            now = time.perf_counter()
            if now - self._last_esc < self.window_s:
                self.stop_event.set()
            self._last_esc = now

    def start(self) -> None:
        self._listener.daemon = True
        self._listener.start()


class Decision(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    BLOCK = "block"


class SafetyGate:
    def __init__(self, confirm_keywords: list[str], whitelist: list[str], blacklist: list[str]):
        self.keywords = [k.lower() for k in confirm_keywords]
        self.whitelist = [a.lower() for a in whitelist]
        self.blacklist = [a.lower() for a in blacklist]

    def check(self, step: Step, elements: list[UIElement]) -> tuple[Decision, str]:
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

        if isinstance(a, Hotkey) and {k.lower() for k in a.keys} >= {"shift", "delete"}:
            return Decision.CONFIRM, "suppression définitive (Maj+Suppr)"

        return Decision.ALLOW, ""
