"""DLL CUDA de Whisper sous Windows (cuBLAS), sans installer le CUDA Toolkit.

ctranslate2 (moteur de faster-whisper) charge `cublas64_12.dll` seulement à la
première transcription : sans elle, Whisper « démarre » sur le GPU puis plante
au premier mot. La roue pip `nvidia-cublas-cu12` (extra `cuda` du projet,
installée par `tasks.ps1 sync`) apporte cette DLL dans
`site-packages/nvidia/cublas/bin`, un dossier que Windows ne cherche pas.

`prepare_cuda_dlls()` ajoute ces dossiers au chemin de recherche des DLL
(`os.add_dll_directory` + PATH) et précharge cuBLAS par son chemin complet :
le chargement différé de ctranslate2 la trouve alors déjà en mémoire.
À appeler avant d'importer faster_whisper. Sans effet hors Windows.
"""

from __future__ import annotations

import glob
import os
import sys

# Préchargées dans cet ordre (cublas64_12 dépend de cublasLt64_12).
PRELOAD = ("cublasLt64_12.dll", "cublas64_12.dll")


def nvidia_bin_dirs(roots: list[str]) -> list[str]:
    """Dossiers `bin` des paquets `nvidia/*` (roues pip CUDA) trouvés sous ces racines."""
    found: list[str] = []
    for root in roots:
        for d in sorted(glob.glob(os.path.join(root, "*", "bin"))):
            if os.path.isdir(d) and d not in found:
                found.append(d)
    return found


def _nvidia_roots() -> list[str]:
    try:
        import importlib.util
        spec = importlib.util.find_spec("nvidia")
    except (ImportError, ValueError):
        return []
    return list(spec.submodule_search_locations or []) if spec else []


def find_dll(name: str, dirs: list[str]) -> str | None:
    for d in dirs:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def prepare_cuda_dlls(log=print) -> list[str]:
    """Rend cuBLAS trouvable. Renvoie les DLL préchargées (liste vide hors Windows)."""
    if sys.platform != "win32":
        return []
    import ctypes

    dirs = nvidia_bin_dirs(_nvidia_roots())
    for d in dirs:
        try:
            os.add_dll_directory(d)
        except OSError:
            pass
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
    loaded: list[str] = []
    for name in PRELOAD:
        path = find_dll(name, dirs)
        if not path:
            continue
        try:
            ctypes.WinDLL(path)
            loaded.append(name)
        except OSError as e:
            log(f"{name} trouvée mais impossible à charger ({e}).")
    return loaded


CUDA_HELP = ("Pour Whisper sur le GPU : lance `.\\tasks.ps1 sync` (installe nvidia-cublas-cu12, "
             "~630 Mo) puis relance. Sinon mets voice.whisper_device: cpu dans config.yaml.")
