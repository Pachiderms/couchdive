"""Calques transparents, un par écran, toujours au premier plan et « traversables ».

Affiche la cible de la prochaine action (cercle + étiquette) sur l'écran qui la
contient, et un panneau de statut sur l'écran principal. Le panneau grandit avec
le texte (réponse de l'agent) jusqu'à un maximum relatif à son écran, puis fait
défiler le texte ou le coupe (`ui/layout.py`, réglages `overlay` de config.yaml).
Il est dessiné dans le calque plein écran : aucune fenêtre ne bouge ni ne prend
le focus, et les clics le traversent comme le reste du calque. Les autres threads
communiquent avec eux via `OverlayBridge` (signaux Qt thread-safe).

Repères : les cibles arrivent en pixels physiques du bureau virtuel de Windows
(négatifs pour un écran à gauche ou au-dessus du principal). Qt dessine en pixels
logiques, propres à chaque écran : chaque calque convertit avec l'origine physique
et l'échelle (devicePixelRatio) de son écran.
"""

from __future__ import annotations

import time

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from couchdive.config import OverlayCfg
from couchdive.perception.monitors import Monitor, to_local_logical
from couchdive.ui.layout import Panel, PanelStyle, elide_to_fit, fit_panel, scroll_offset

# Texte coupé en lignes sur les espaces, aligné en haut à gauche.
_TEXT_FLAGS = (Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignTop.value
               | Qt.TextFlag.TextWordWrap.value)


class OverlayBridge(QObject):
    show_target = pyqtSignal(int, int, str)   # x, y en pixels physiques du bureau virtuel
    set_status = pyqtSignal(str)
    clear = pyqtSignal()


WDA_EXCLUDEFROMCAPTURE = 0x11     # Windows 10 2004 et plus


def exclude_from_capture(hwnd: int) -> bool:
    """Rend le calque invisible pour les captures d'écran (dxcam compris), pas pour
    l'utilisateur. Sans cela, le modèle voyait le cercle de cible et le panneau de
    statut, et l'attente de stabilité prenait leurs changements (et le défilement
    du texte) pour une animation de la page : « vidéo mise en pause ? » à tort."""
    try:
        import ctypes

        ok = bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
    except Exception as e:
        print(f"[overlay] exclusion des captures impossible : {e}", flush=True)
        return False
    if not ok:
        print("[overlay] exclusion des captures refusée par Windows (version < 10 2004 ?) ; "
              "le calque apparaîtra dans les captures.", flush=True)
    return ok


def _monitors_or_empty() -> list[Monitor]:
    try:
        from couchdive.perception.monitors import list_monitors

        return list_monitors()
    except Exception:
        return []


class ScreenOverlay(QWidget):
    """Calque d'un seul écran."""

    def __init__(self, screen, monitor: Monitor | None, show_status: bool,
                 cfg: OverlayCfg | None = None):
        super().__init__()
        self.cfg = cfg or OverlayCfg()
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
        c = self.cfg
        self.status_font = QFont("Segoe UI")
        self.status_font.setPointSizeF(c.status_font_pt)
        self._metrics = QFontMetricsF(self.status_font)
        self.style = PanelStyle(min_width=c.status_min_width, min_height=c.status_min_height,
                                max_width_ratio=c.status_max_width_ratio,
                                max_height_ratio=c.status_max_height_ratio,
                                padding=c.status_padding, bottom_margin=c.status_bottom_margin)
        self.panel: Panel | None = None
        self.shown_text = ""             # texte affiché (coupé avec « … » si besoin)
        self._scroll_t0 = time.monotonic()
        # Défilement : ne tourne que si le texte déborde (rien à faire sinon).
        self._scroll_timer = QTimer(self, interval=33)
        self._scroll_timer.timeout.connect(self.update)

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
        if text != self.status:
            self.status = text
            self._scroll_t0 = time.monotonic()
        self.relayout()
        self.update()

    # --- panneau de statut ---------------------------------------------------------

    def measure_text(self, text: str, width: float) -> tuple[float, float]:
        """Taille du texte coupé en lignes à `width` pixels logiques."""
        r = self._metrics.boundingRect(QRectF(0, 0, max(width, 1.0), 1e6), _TEXT_FLAGS, text)
        return r.width(), r.height()

    def relayout(self) -> None:
        """Recalcule le panneau pour le texte et la taille actuels de l'écran.
        Texte vide : pas de panneau (retour à rien, puis au minimum au texte suivant)."""
        text = self.status.strip() if self.show_status else ""
        if not text:
            self.panel, self.shown_text = None, ""
            self._scroll_timer.stop()
            return
        panel = fit_panel(self.width(), self.height(),
                          lambda w: self.measure_text(text, w), self.style)
        shown = text
        if panel.overflow > 0 and self.cfg.status_overflow == "ellipsis":
            shown = elide_to_fit(text, lambda s: self.measure_text(s, panel.text_width)[1]
                                 <= panel.text_height + 0.5)
        self.panel, self.shown_text = panel, shown
        scrolling = panel.overflow > 0 and self.cfg.status_overflow == "scroll"
        if scrolling and not self._scroll_timer.isActive():
            self._scroll_timer.start()
        elif not scrolling:
            self._scroll_timer.stop()

    def current_scroll(self) -> float:
        p = self.panel
        if p is None or p.overflow <= 0 or self.cfg.status_overflow != "scroll":
            return 0.0
        return scroll_offset(time.monotonic() - self._scroll_t0, p.overflow,
                             self.cfg.status_scroll_speed, self.cfg.status_scroll_pause_s)

    def resizeEvent(self, event) -> None:      # changement de résolution ou d'écran
        super().resizeEvent(event)
        self.relayout()

    def _paint_status(self, p: QPainter) -> None:
        panel = self.panel
        if panel is None:
            return
        pad = self.style.padding
        p.fillRect(QRectF(panel.x, panel.y, panel.width, panel.height), QColor(20, 20, 20, 190))
        p.setFont(self.status_font)
        p.setPen(QColor(255, 255, 255))
        clip = QRectF(panel.x + pad, panel.y + pad, panel.text_width, panel.text_height)
        p.save()
        p.setClipRect(clip)
        offset = self.current_scroll()
        p.drawText(QRectF(clip.x(), clip.y() - offset, clip.width(),
                          max(panel.content_height, clip.height()) + 2),
                   _TEXT_FLAGS, self.shown_text)
        p.restore()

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
            self._paint_status(p)
        p.end()


class Overlay(QObject):
    """Un calque par écran ; s'utilise comme l'ancien calque unique (`show()`)."""

    def __init__(self, bridge: OverlayBridge, cfg: OverlayCfg | None = None):
        super().__init__()
        self.cfg = cfg or OverlayCfg()
        monitors = {m.device.upper(): m for m in _monitors_or_empty()}
        primary = QApplication.primaryScreen()
        self.layers: list[ScreenOverlay] = []
        for screen in QApplication.screens():
            mon = monitors.get((screen.name() or "").upper())   # Qt : \\.\DISPLAYn
            self.layers.append(ScreenOverlay(screen, mon, show_status=screen is primary,
                                             cfg=cfg))
        if not any(layer.show_status for layer in self.layers) and self.layers:
            self.layers[0].show_status = True

        self.status = "Prêt — parle ou tape une commande. Double Échap ou Ctrl+C = arrêt."
        for layer in self.layers:
            layer.set_status(self.status)
        self._fade = QTimer(self, singleShot=True, interval=1500)
        self._fade.timeout.connect(self._clear)

        bridge.show_target.connect(self._show_target)
        bridge.set_status.connect(self._set_status)
        bridge.clear.connect(self._clear)

    def show(self) -> None:
        for layer in self.layers:
            layer.show()
            if self.cfg.exclude_from_capture:
                exclude_from_capture(int(layer.winId()))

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
