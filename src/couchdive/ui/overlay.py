"""Calques transparents, un par écran, toujours au premier plan et « traversables ».

Affiche la cible de la prochaine action (cercle + étiquette) sur l'écran qui la
contient, et une barre de statut sur l'écran principal. Les autres threads
communiquent avec eux via `OverlayBridge` (signaux Qt thread-safe).

Repères : les cibles arrivent en pixels physiques du bureau virtuel de Windows
(négatifs pour un écran à gauche ou au-dessus du principal). Qt dessine en pixels
logiques, propres à chaque écran : chaque calque convertit avec l'origine physique
et l'échelle (devicePixelRatio) de son écran.
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from couchdive.perception.monitors import Monitor, to_local_logical


class OverlayBridge(QObject):
    show_target = pyqtSignal(int, int, str)   # x, y en pixels physiques du bureau virtuel
    set_status = pyqtSignal(str)
    clear = pyqtSignal()


def _monitors_or_empty() -> list[Monitor]:
    try:
        from couchdive.perception.monitors import list_monitors

        return list_monitors()
    except Exception:
        return []


class ScreenOverlay(QWidget):
    """Calque d'un seul écran."""

    def __init__(self, screen, monitor: Monitor | None, show_status: bool):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.qscreen = screen
        self.monitor = monitor
        self.show_status = show_status
        self.dpr = screen.devicePixelRatio()      # Qt travaille en pixels logiques
        geo = screen.geometry()
        self.setGeometry(geo)
        # Origine physique de l'écran : celle de Windows si on l'a retrouvé, sinon
        # le coin de Qt (sous Windows, Qt garde le coin des écrans en pixels natifs).
        if monitor is not None:
            self.origin = (monitor.left, monitor.top)
            self.phys_size = (monitor.width, monitor.height)
        else:
            self.origin = (geo.x(), geo.y())
            self.phys_size = (round(geo.width() * self.dpr), round(geo.height() * self.dpr))
        self.target: tuple[float, float, str] | None = None
        self.status = ""

    def contains_physical(self, x: int, y: int) -> bool:
        ox, oy = self.origin
        w, h = self.phys_size
        return ox <= x < ox + w and oy <= y < oy + h

    def show_target(self, x: int, y: int, label: str) -> None:
        lx, ly = to_local_logical(x, y, self.origin[0], self.origin[1], self.dpr)
        self.target = (lx, ly, label)
        self.update()

    def clear_target(self) -> None:
        self.target = None
        self.update()

    def set_status(self, text: str) -> None:
        self.status = text
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.target:
            x, y, label = self.target
            p.setPen(QPen(QColor(255, 80, 40, 230), 4))
            p.drawEllipse(QPointF(x, y), 22, 22)
            if label:
                p.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
                p.drawText(QPointF(x + 28, y - 10), label)
        if self.show_status:
            p.setFont(QFont("Segoe UI", 11))
            w, h = self.width(), self.height()
            p.fillRect(w // 2 - 360, h - 70, 720, 34, QColor(20, 20, 20, 190))
            p.setPen(QColor(255, 255, 255))
            p.drawText(w // 2 - 350, h - 47, self.status[:110])
        p.end()


class Overlay(QObject):
    """Un calque par écran ; s'utilise comme l'ancien calque unique (`show()`)."""

    def __init__(self, bridge: OverlayBridge):
        super().__init__()
        monitors = {m.device.upper(): m for m in _monitors_or_empty()}
        primary = QApplication.primaryScreen()
        self.layers: list[ScreenOverlay] = []
        for screen in QApplication.screens():
            mon = monitors.get((screen.name() or "").upper())   # Qt : \\.\DISPLAYn
            self.layers.append(ScreenOverlay(screen, mon, show_status=screen is primary))
        if not any(layer.show_status for layer in self.layers) and self.layers:
            self.layers[0].show_status = True

        self.status = "Prêt — parle ou tape une commande. Double Échap ou Ctrl+C = arrêt."
        for layer in self.layers:
            layer.status = self.status
        self._fade = QTimer(self, singleShot=True, interval=1500)
        self._fade.timeout.connect(self._clear)

        bridge.show_target.connect(self._show_target)
        bridge.set_status.connect(self._set_status)
        bridge.clear.connect(self._clear)

    def show(self) -> None:
        for layer in self.layers:
            layer.show()

    def _show_target(self, x: int, y: int, label: str) -> None:
        for layer in self.layers:
            if layer.contains_physical(x, y):
                layer.show_target(x, y, label)
            else:
                layer.clear_target()
        self._fade.start()

    def _set_status(self, text: str) -> None:
        for layer in self.layers:
            layer.set_status(text)

    def _clear(self) -> None:
        for layer in self.layers:
            layer.clear_target()
