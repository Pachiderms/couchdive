"""Overlay réel avec Qt hors écran (QT_QPA_PLATFORM=offscreen) : panneau ajusté au
texte, sans focus et transparent aux clics. Sauté si Qt ne se charge pas."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
except ImportError as e:  # libEGL absent sur certains Linux sans écran
    pytest.skip(f"Qt indisponible sur cette machine : {e}", allow_module_level=True)

from couchdive.config import OverlayCfg
from couchdive.ui.overlay import Overlay, OverlayBridge, ScreenOverlay


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _layer(app, **cfg) -> ScreenOverlay:
    layer = ScreenOverlay(app.primaryScreen(), None, show_status=True, cfg=OverlayCfg(**cfg))
    layer.resize(1920, 1080)
    return layer


def test_calque_sans_focus_et_traversable(app):
    layer = _layer(app)
    flags = layer.windowFlags()
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert layer.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def test_panneau_grandit_puis_revient(app):
    layer = _layer(app)
    layer.set_status("Prêt")
    court = layer.panel
    assert court is not None and court.height < 40 and court.width == 420

    layer.set_status("Voici une longue réponse de l'agent. " * 30)
    long = layer.panel
    assert long.height > court.height and long.width > court.width
    assert long.width <= 1920 * 0.6 + 0.5 and long.height <= 1080 * 0.4 + 0.5

    layer.set_status("")
    assert layer.panel is None                      # texte disparu : plus de panneau
    layer.set_status("ok")
    assert layer.panel.height == court.height


def test_debordement_defilement_ou_points(app):
    texte = "mot " * 3000
    defile = _layer(app, status_overflow="scroll")
    defile.set_status(texte)
    assert defile.panel.overflow > 0 and defile._scroll_timer.isActive()
    defile.set_status("court")
    assert not defile._scroll_timer.isActive()

    coupe = _layer(app, status_overflow="ellipsis")
    coupe.set_status(texte)
    assert coupe.shown_text.endswith("…") and len(coupe.shown_text) < len(texte.strip())
    assert not coupe._scroll_timer.isActive()
    _, h = coupe.measure_text(coupe.shown_text, coupe.panel.text_width)
    assert h <= coupe.panel.text_height + 0.5


def test_dessin_sans_erreur(app):
    layer = _layer(app)
    layer.set_status("Réponse " * 400)
    layer.show_target(100, 100, "OK")
    img = layer.grab()                              # appelle paintEvent
    assert not img.isNull()


def test_overlay_complet_et_bridge(app):
    bridge = OverlayBridge()
    ov = Overlay(bridge, OverlayCfg())
    status = [layer for layer in ov.layers if layer.show_status]
    assert len(status) == 1 and status[0].panel is not None   # message « Prêt » initial
    bridge.set_status.emit("Réponse " * 500)
    assert status[0].panel.overflow > 0
