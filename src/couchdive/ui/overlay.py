"""Calque transparent plein écran, toujours au premier plan et « traversable » par la souris.

Affiche la cible de la prochaine action (cercle + étiquette) et une barre de statut.
Les autres threads communiquent avec lui via `OverlayBridge` (signaux Qt thread-safe).
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget


class OverlayBridge(QObject):
    show_target = pyqtSignal(int, int, str)   # x, y en pixels physiques, étiquette
    set_status = pyqtSignal(str)
    clear = pyqtSignal()


class Overlay(QWidget):
    def __init__(self, bridge: OverlayBridge):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        screen = QApplication.primaryScreen()
        self.dpr = screen.devicePixelRatio()      # Qt travaille en pixels logiques
        self.setGeometry(screen.geometry())

        self.target: tuple[float, float, str] | None = None
        self.status = "Prêt — parle ou tape une commande. Double Échap ou Ctrl+C = arrêt."
        self._fade = QTimer(self, singleShot=True, interval=1500)
        self._fade.timeout.connect(self._clear)

        bridge.show_target.connect(self._show_target)
        bridge.set_status.connect(self._set_status)
        bridge.clear.connect(self._clear)

    def _show_target(self, x: int, y: int, label: str) -> None:
        self.target = (x / self.dpr, y / self.dpr, label)
        self._fade.start()
        self.update()

    def _set_status(self, text: str) -> None:
        self.status = text
        self.update()

    def _clear(self) -> None:
        self.target = None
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
        # barre de statut en bas
        p.setFont(QFont("Segoe UI", 11))
        w, h = self.width(), self.height()
        p.fillRect(w // 2 - 360, h - 70, 720, 34, QColor(20, 20, 20, 190))
        p.setPen(QColor(255, 255, 255))
        p.drawText(w // 2 - 350, h - 47, self.status[:110])
        p.end()
