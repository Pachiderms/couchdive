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


def frame_dbfs(frame: bytes | np.ndarray) -> float:
    """Niveau RMS d'une trame int16 (octets ou tableau) en dBFS."""
    a = np.frombuffer(frame, dtype=np.int16) if isinstance(frame, (bytes, bytearray)) \
        else np.asarray(frame, dtype=np.int16)
    return levels_dbfs(a)[0]


class NoiseFloor:
    """Estimation du bruit de fond (dBFS), trame par trame, hors parole.

    Descend vite (une pièce qui se calme) et remonte lentement (un bruit qui
    s'installe) : une phrase isolée ne fait pas monter le seuil. Bornée entre
    `low` et `high` pour qu'un silence numérique ou un vacarme ne le fige pas.
    """

    def __init__(self, initial: float = -70.0, down: float = 0.2, up: float = 0.005,
                 low: float = -90.0, high: float = -35.0):
        self.value = initial
        self.down, self.up, self.low, self.high = down, up, low, high

    def update(self, level_dbfs: float) -> float:
        lvl = max(self.low, min(self.high, level_dbfs if math.isfinite(level_dbfs) else self.low))
        rate = self.down if lvl < self.value else self.up
        self.value += rate * (lvl - self.value)
        return self.value


def speech_gate(level_dbfs: float, floor_dbfs: float, snr_db: float,
                min_dbfs: float) -> bool:
    """Vrai si une trame est assez forte pour être de la parole.

    webrtcvad seul prend volontiers un bruit faible pour de la voix : la trame
    doit aussi dépasser le bruit de fond de `snr_db` **et** le plancher absolu
    `min_dbfs` (voix réelle du micro, voir `tasks.ps1 mic`).
    """
    return level_dbfs >= max(floor_dbfs + snr_db, min_dbfs)


def normalize_peak(audio: np.ndarray, target_dbfs: float = -3.0,
                   max_gain_db: float = 30.0) -> tuple[np.ndarray, float]:
    """Amplifie un signal float32 (-1..1) pour que son pic atteigne `target_dbfs`.

    Gain plafonné à `max_gain_db` (on n'amplifie pas un silence jusqu'au bruit)
    et jamais négatif. Renvoie (signal, gain appliqué en dB).
    """
    a = np.asarray(audio, dtype=np.float32)
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    if peak <= 0:
        return a, 0.0
    gain_db = min(max_gain_db, max(0.0, target_dbfs - 20 * math.log10(peak)))
    if gain_db <= 0:
        return a, 0.0
    return np.clip(a * (10 ** (gain_db / 20)), -1.0, 1.0).astype(np.float32), gain_db


def suggest_min_speech_dbfs(frame_levels: list[float], floor_dbfs: float) -> float | None:
    """Plancher conseillé pour `voice.min_speech_dbfs` d'après un enregistrement parlé.

    Médiane des trames nettement au-dessus du bruit (la voix), moins 12 dB,
    sans descendre sous bruit + 10 dB. None s'il n'y a pas assez de voix.
    """
    voiced = sorted(v for v in frame_levels if math.isfinite(v) and v > floor_dbfs + 10)
    if len(voiced) < 10:
        return None
    median = voiced[len(voiced) // 2]
    return round(max(median - 12.0, floor_dbfs + 10.0))
