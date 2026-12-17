"""Diagnostic du micro : liste les entrées, enregistre quelques secondes, affiche le niveau.

Usage : uv run python -m couchdive.voice.mic [--device N|nom] [--seconds 5] [--config config.yaml]
Affiche aussi le bruit de fond et le seuil `voice.min_speech_dbfs` conseillé.
Sans --device, prend `voice.input_device` de config.yaml, sinon le micro par défaut.
"""

from __future__ import annotations

import argparse
import sys
import time

import numpy as np

from couchdive.voice.audio import (
    TARGET_SR,
    input_devices,
    frame_dbfs,
    is_silent,
    levels_dbfs,
    meter,
    resample_int16,
    resolve_input_device,
    suggest_min_speech_dbfs,
    to_mono_int16,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Test du micro pour CouchDive")
    parser.add_argument("--device", default=None, help="numéro ou partie du nom du micro")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args(argv)

    import sounddevice as sd

    from couchdive.config import load_config

    spec = args.device if args.device is not None else load_config(args.config).voice.input_device
    devices = sd.query_devices()
    default_in = sd.default.device[0] if sd.default.device else None

    print("Périphériques d'entrée :")
    for i, d in input_devices(devices):
        api = sd.query_hostapis(d["hostapi"])["name"]
        mark = "  <- défaut" if i == default_in else ""
        print(f"  n°{i:>2}  {d['name'][:45]:<45}  {api:<20} {int(d['default_samplerate'])} Hz"
              f"  {d['max_input_channels']} canal(aux){mark}")

    try:
        dev = resolve_input_device(spec, devices, default_in)
    except ValueError as e:
        print(f"\nERREUR : {e}")
        return 2
    info = devices[dev]
    sr = int(info["default_samplerate"])
    print(f"\nEnregistrement de {args.seconds:.0f} s sur n°{dev} « {info['name']} » à {sr} Hz."
          " Parle maintenant…\n")

    chunks: list[np.ndarray] = []
    try:
        with sd.InputStream(device=dev, samplerate=sr, channels=1, dtype="int16") as stream:
            end = time.perf_counter() + args.seconds
            while time.perf_counter() < end:
                block, overflow = stream.read(max(1, sr // 10))       # 100 ms
                mono = to_mono_int16(block)
                chunks.append(mono)
                rms, peak = levels_dbfs(mono)
                sys.stdout.write(f"\r  {meter(rms)}  moyen {rms:6.1f} dBFS  pic {peak:6.1f} dBFS ")
                sys.stdout.flush()
    except Exception as e:
        print(f"\nERREUR à l'ouverture du micro : {type(e).__name__}: {e}")
        print("Essaie un autre numéro avec --device, ou un micro d'une autre API audio "
              "(MME, DirectSound, WASAPI).")
        return 1

    audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)
    rms, peak = levels_dbfs(audio)
    print(f"\n\nBilan : moyen {rms:.1f} dBFS, pic {peak:.1f} dBFS "
          f"({len(resample_int16(audio, sr, TARGET_SR))} échantillons à 16 kHz).")
    if is_silent(peak):
        print("=> SILENCE : aucun son exploitable. Vérifie que le micro n'est pas coupé,\n"
              "   l'autorisation « Accès au microphone » dans les paramètres de "
              "confidentialité de Windows,\n   et essaie un autre périphérique avec --device.")
        return 1
    if peak < -30:
        print("=> Son très faible : monte le volume du micro dans les paramètres de son Windows\n"
              "   (Son > Entrée > Volume, ou « Amplification du micro » dans les propriétés).")
    else:
        print("=> Le micro fonctionne. Mets ce numéro dans voice.input_device de config.yaml.")
    advise_speech_threshold(resample_int16(audio, sr, TARGET_SR))
    return 0


def advise_speech_threshold(audio16k: np.ndarray, frame: int = 480) -> None:
    """Affiche bruit de fond, niveau de la voix et `voice.min_speech_dbfs` conseillé."""
    levels = [frame_dbfs(audio16k[i:i + frame]) for i in range(0, len(audio16k) - frame, frame)]
    finite = sorted(v for v in levels if v > -200)
    if not finite:
        return
    floor = finite[len(finite) // 10]                 # 10e centile : le calme entre les mots
    sugg = suggest_min_speech_dbfs(finite, floor)
    print(f"\nBruit de fond ≈ {floor:.0f} dBFS (par trame de 30 ms).")
    if sugg is None:
        print("Pas assez de voix pour conseiller un seuil : parle pendant l'enregistrement.")
    else:
        print(f"Seuil de parole conseillé : voice.min_speech_dbfs: {sugg:.0f}  "
              "(une trame plus faible n'est pas prise pour de la voix).")


if __name__ == "__main__":
    sys.exit(main())
