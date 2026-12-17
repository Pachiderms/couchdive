"""Chaque module du paquet doit s'importer avec un simple `uv sync`.

Les imports propres à Windows (dxcam, pywinauto, ctypes.windll) sont faits
dans les constructeurs : ils ne sont donc pas exercés ici.
"""

import importlib
import pkgutil

import pytest

import couchdive

MODULES = sorted(
    m.name for m in pkgutil.walk_packages(couchdive.__path__, prefix="couchdive.")
)

# Modules qui demandent des bibliothèques système absentes de certains Linux
# sans écran (Qt a besoin de libEGL) : on les saute si Qt ne se charge pas.
NEEDS_QT = {"couchdive.ui.overlay"}


def test_tous_les_modules_sont_listes():
    assert "couchdive.main" in MODULES and "couchdive.agent.loop" in MODULES


@pytest.mark.parametrize("name", MODULES)
def test_import(name):
    if name in NEEDS_QT:
        try:
            importlib.import_module("PyQt6.QtWidgets")
        except ImportError as e:
            pytest.skip(f"Qt indisponible sur cette machine : {e}")
    importlib.import_module(name)
