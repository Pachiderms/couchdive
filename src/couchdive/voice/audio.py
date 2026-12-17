"""Outils audio purs (sans micro) : choix du périphérique, rééchantillonnage, niveaux.

Tout est testable sous Linux sans carte son.
"""

from __future__ import annotations

import math

import numpy as np

TARGET_SR = 16_000          # fréquence attendue par webrtcvad et Whisper


def input_devices(devices) -> list[tuple[int, dict]]:
    """(numéro, description) des périphériques qui ont au moins une entrée."""
    return [(i, d) for i, d in enumerate(devices) if d.get("max_input_channels", 0) > 0]


def resolve_input_device(spec: int | str | None, devices, default_index: int | None) -> int:
    """Numéro du micro à utiliser.

    - `None` : périphérique d'entrée par défaut du système ;
    - entier : ce numéro (doit avoir une entrée) ;
    - texte : premier périphérique d'entrée dont le nom contient ce texte
      (sans tenir compte de la casse). Un texte qui n'est fait que de chiffres
      est traité comme un numéro.
    """
    inputs = input_devices(devices)
    if not inputs:
        raise ValueError("Aucun périphérique d'entrée audio (micro) trouvé.")
    if isinstance(spec, str) and spec.strip().isdigit():
        spec = int(spec.strip())
    if spec is None or spec == "":
        if default_index is not None and default_index >= 0 and any(
                i == default_index for i, _ in inputs):
            return default_index
        return inputs[0][0]
    if isinstance(spec, int):
        if any(i == spec for i, _ in inputs):
            return spec
        raise ValueError(f"Le périphérique n°{spec} n'est pas une entrée audio. "
                         f"Entrées disponibles : {[i for i, _ in inputs]}")
    needle = spec.lower()
    for i, d in inputs:
        if needle in d.get("name", "").lower():
            return i
    raise ValueError(f"Aucun micro dont le nom contient « {spec} ».")


def to_mono_int16(block: np.ndarray) -> np.ndarray:
    """(n,) ou (n, canaux) en int16 mono."""
    a = np.asarray(block)
    if a.ndim == 2:
        a = a.astype(np.int32).mean(axis=1)
    return np.clip(a, -32768, 32767).astype(np.int16)


def resample_int16(x: np.ndarray, src_sr: int, dst_sr: int = TARGET_SR) -> np.ndarray:
    """Rééchantillonnage linéaire (suffisant pour la voix). Garde l'int16."""
    x = np.asarray(x, dtype=np.int16)
    if src_sr == dst_sr or len(x) == 0:
        return x
    n_out = int(round(len(x) * dst_sr / src_sr))
    if n_out <= 0:
        return np.zeros(0, dtype=np.int16)
    t_out = np.arange(n_out) * (src_sr / dst_sr)
    y = np.interp(t_out, np.arange(len(x)), x.astype(np.float32))
    return np.clip(np.round(y), -32768, 32767).astype(np.int16)


class FrameSplitter:
    """Découpe un flux int16 en trames de taille fixe (30 ms à 16 kHz = 480 échantillons)."""

    def __init__(self, frame_samples: int):
        self.frame_samples = frame_samples
        self._buf = np.zeros(0, dtype=np.int16)

    def push(self, samples: np.ndarray) -> list[bytes]:
        self._buf = np.concatenate([self._buf, np.asarray(samples, dtype=np.int16)])
        n = len(self._buf) // self.frame_samples
        frames = [self._buf[k * self.frame_samples:(k + 1) * self.frame_samples].tobytes()
                  for k in range(n)]
        self._buf = self._buf[n * self.frame_samples:]
        return frames


def levels_dbfs(samples: np.ndarray) -> tuple[float, float]:
    """(RMS, pic) en dBFS ; -inf pour un silence numérique parfait."""
    a = np.asarray(samples, dtype=np.float32) / 32768.0
    if a.size == 0:
        return -math.inf, -math.inf
    rms = float(np.sqrt(np.mean(a * a)))
    peak = float(np.max(np.abs(a)))
    to_db = lambda v: 20 * math.log10(v) if v > 0 else -math.inf  # noqa: E731
    return to_db(rms), to_db(peak)


def is_silent(peak_dbfs: float, threshold_dbfs: float = -50.0) -> bool:
    """Vrai si le pic reste sous le seuil : micro coupé, mauvais micro ou niveau trop bas."""
    return peak_dbfs < threshold_dbfs


def meter(rms_dbfs: float, width: int = 30, floor_dbfs: float = -60.0) -> str:
    """Barre de niveau texte, de `floor_dbfs` à 0 dBFS."""
    if rms_dbfs == -math.inf:
        filled = 0
    else:
        filled = int(round(width * min(1.0, max(0.0, 1 - rms_dbfs / floor_dbfs))))
    return "#" * filled + "." * (width - filled)


def is_cuda_load_error(err: BaseException) -> bool:
    """Erreur typique de CUDA absent ou incomplet (DLL cuBLAS / cuDNN manquantes…)."""
    text = str(err).lower()
    return any(k in text for k in ("cublas", "cudnn", "cuda", "libcudart", "cudart",
                                   "no cuda", "gpu"))
