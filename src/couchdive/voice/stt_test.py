"""Banc de reconnaissance vocale : compare des modèles Whisper sur tes propres phrases.

1. Enregistre une fois des phrases types (logs/stt/NN.wav + phrases.tsv) avec le
   micro de config.yaml ; Entrée, puis tu lis la phrase, l'enregistrement
   s'arrête après un court silence.
2. Transcrit ces mêmes fichiers avec chaque modèle (small, medium,
   large-v3-turbo…) et deux réglages : `ancien` (beam 1, sans prompt, sans
   normalisation ni correction : réglage d'avant) et `nouveau` (config.yaml).
3. Affiche texte, latence, taux de mots corrects et VRAM ; écrit logs/stt.csv.

Usage :
  uv run python -m couchdive.voice.stt_test                 # enregistre si besoin, puis compare
  uv run python -m couchdive.voice.stt_test --record        # réenregistre les phrases
  uv run python -m couchdive.voice.stt_test --models small,large-v3-turbo --sans-ancien
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import gc
import os
import statistics
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

from couchdive.voice.audio import TARGET_SR, frame_dbfs, resample_int16, to_mono_int16
from couchdive.voice.text import word_accuracy

PHRASES = [
    "Ouvre l'explorateur de fichiers",
    "Va dans les téléchargements",
    "Ouvre le dossier Documents",
    "Ouvre le Bloc-notes",
    "Lance Spotify",
    "Ouvre un nouvel onglet dans Chrome",
    "Cherche des vidéos de chats sur YouTube",
    "Réduis cette fenêtre",
    "Ferme la fenêtre de Chrome",
    "Double-clique sur le fichier",
    "Allez",
    "Non, ne fais pas ça",
    "Qu'est-ce que tu fais ?",
    "Arrête tout",
]

FRAME = 480                       # 30 ms à 16 kHz
CSV_FIELDS = ["date", "model", "variante", "device", "compute_type", "phrase", "reference",
              "raw", "text", "latency_s", "accuracy", "load_s", "vram_mo"]


# --- logique pure (testée) -------------------------------------------------------
def recording_done(levels: list[float], threshold: float, silence_frames: int,
                   min_voice_frames: int = 5) -> bool:
    """Vrai quand on a entendu de la voix puis `silence_frames` trames calmes d'affilée."""
    if sum(1 for v in levels if v >= threshold) < min_voice_frames:
        return False
    tail = levels[-silence_frames:]
    return len(tail) == silence_frames and all(v < threshold for v in tail)


def summarize(rows: list[dict]) -> list[dict]:
    """Une ligne par (modèle, réglage) : précision moyenne, phrases exactes, latences."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["model"], r["variante"]), []).append(r)
    out = []
    for (model, var), rs in groups.items():
        lat = [float(r["latency_s"]) for r in rs]
        acc = [float(r["accuracy"]) for r in rs]
        out.append({
            "model": model, "variante": var, "device": rs[0]["device"], "n": len(rs),
            "accuracy": sum(acc) / len(acc),
            "exact": sum(1 for a in acc if a >= 0.999),
            "lat_median": statistics.median(lat), "lat_max": max(lat),
            "load_s": float(rs[0]["load_s"]), "vram_mo": rs[0]["vram_mo"],
        })
    return out


def best_choice(summary: list[dict], max_latency_s: float = 1.0) -> dict | None:
    """Meilleure précision (réglage nouveau) dont la latence médiane reste sous le plafond."""
    ok = [s for s in summary if s["variante"] == "nouveau" and s["lat_median"] <= max_latency_s]
    return max(ok, key=lambda s: (s["accuracy"], -s["lat_median"])) if ok else None


# --- fichiers ----------------------------------------------------------------------
def save_wav(path: Path, samples: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TARGET_SR)
        w.writeframes(np.asarray(samples, dtype=np.int16).tobytes())


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return resample_int16(data, w.getframerate(), TARGET_SR)


def load_bench(folder: Path) -> list[tuple[str, str]]:
    """[(fichier wav, phrase de référence)] depuis phrases.tsv."""
    tsv = folder / "phrases.tsv"
    if not tsv.exists():
        return []
    items = []
    for line in tsv.read_text(encoding="utf-8").splitlines():
        if "\t" in line:
            name, ref = line.split("\t", 1)
            if (folder / name).exists():
                items.append((name, ref))
    return items


# --- enregistrement ----------------------------------------------------------------
def record(folder: Path, phrases: list[str], v, max_s: float = 8.0) -> list[tuple[str, str]]:
    import sounddevice as sd

    from couchdive.voice.audio import resolve_input_device

    devices = sd.query_devices()
    default_in = sd.default.device[0] if sd.default.device else None
    dev = resolve_input_device(v.input_device, devices, default_in)
    sr = int(v.input_samplerate or devices[dev]["default_samplerate"])
    folder.mkdir(parents=True, exist_ok=True)
    print(f"Micro n°{dev} « {devices[dev]['name']} », {sr} Hz. "
          f"{len(phrases)} phrases : Entrée, puis lis la phrase à voix normale.\n")
    items = []
    for i, ref in enumerate(phrases, 1):
        input(f"[{i}/{len(phrases)}] Entrée puis dis : « {ref} »")
        chunks: list[np.ndarray] = []
        levels: list[float] = []
        rest = np.zeros(0, dtype=np.int16)
        with sd.InputStream(device=dev, samplerate=sr, channels=1, dtype="int16") as st:
            # 0,3 s de calme pour mesurer le bruit de fond (ne parle pas tout de suite).
            t_end = time.perf_counter() + max_s
            threshold = None
            while time.perf_counter() < t_end:
                block, _ = st.read(max(1, sr // 20))                # 50 ms
                s16 = resample_int16(to_mono_int16(block), sr, TARGET_SR)
                chunks.append(s16)
                rest = np.concatenate([rest, s16])
                while len(rest) >= FRAME:
                    levels.append(frame_dbfs(rest[:FRAME]))
                    rest = rest[FRAME:]
                if threshold is None and len(levels) >= 10:
                    floor = statistics.median(levels[:10])
                    threshold = max(floor + v.snr_db, v.min_speech_dbfs)
                if threshold is not None and recording_done(levels, threshold, 27):  # 0,8 s
                    break
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)
        name = f"{i:02d}.wav"
        save_wav(folder / name, audio)
        voiced = sum(1 for x in levels if threshold is not None and x >= threshold)
        print(f"    {len(audio) / TARGET_SR:.1f} s enregistrées"
              + ("  (attention : presque pas de voix détectée)" if voiced < 5 else ""))
        items.append((name, ref))
    (folder / "phrases.tsv").write_text(
        "".join(f"{n}\t{r}\n" for n, r in items), encoding="utf-8")
    return items


# --- comparaison -------------------------------------------------------------------
def vram_used_mo() -> int | None:
    try:
        import pynvml
        pynvml.nvmlInit()
        h = pynvml.nvmlDeviceGetHandleByIndex(0)
        return int(pynvml.nvmlDeviceGetMemoryInfo(h).used // (1024 * 1024))
    except Exception:
        return None


def run_model(model: str, variante: str, items, folder: Path, v, device: str,
              compute_type: str) -> list[dict]:
    from couchdive.voice.whisper import SttOptions, Transcriber

    opts = SttOptions.from_cfg(v)
    if variante == "ancien":
        opts = dataclasses.replace(opts, beam_size=1, use_prompt=False, corrections=False,
                                   aliases={}, normalize=False)
    before = vram_used_mo()
    stt = Transcriber(model, device, compute_type, opts, warmup=True,
                      log=lambda m: print(f"    {m}"))
    rows = []
    vram = None
    date = datetime.now().strftime("%Y-%m-%d %H:%M")
    for name, ref in items:
        res = stt.transcribe(load_wav(folder / name))
        if vram is None and before is not None:
            after = vram_used_mo()
            vram = after - before if after is not None else None
        acc = word_accuracy(ref, res.text)
        mark = "OK " if acc >= 0.999 else f"{acc:4.0%}"
        print(f"  {mark} {res.seconds:4.2f} s  « {res.text or '∅'} »"
              + (f"   [brut : {res.raw}]" if res.raw != res.text else ""))
        rows.append({"date": date, "model": model, "variante": variante, "device": stt.device,
                     "compute_type": stt.compute_type, "phrase": name, "reference": ref,
                     "raw": res.raw, "text": res.text, "latency_s": f"{res.seconds:.3f}",
                     "accuracy": f"{acc:.3f}", "load_s": f"{stt.load_seconds:.1f}",
                     "vram_mo": "" if vram is None else vram})
    stt.close()
    del stt
    gc.collect()
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Compare des modèles Whisper sur tes phrases")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--models", default="small,medium,large-v3-turbo")
    p.add_argument("--record", action="store_true", help="réenregistre les phrases")
    p.add_argument("--dir", default="logs/stt")
    p.add_argument("--device", default=None, help="cuda | cpu (défaut : config.yaml)")
    p.add_argument("--compute-type", default=None)
    p.add_argument("--sans-ancien", action="store_true", help="ne teste pas l'ancien réglage")
    p.add_argument("--max-latency", type=float, default=1.0,
                   help="latence médiane acceptable pour la recommandation (s)")
    a = p.parse_args(argv)

    from couchdive.config import load_config

    v = load_config(a.config).voice
    folder = Path(a.dir)
    items = [] if a.record else load_bench(folder)
    if not items:
        items = record(folder, PHRASES, v)
    else:
        print(f"{len(items)} phrases déjà enregistrées dans {folder} (--record pour refaire).")

    device = a.device or v.whisper_device
    compute = a.compute_type or v.whisper_compute_type
    variants = ["nouveau"] if a.sans_ancien else ["ancien", "nouveau"]
    rows: list[dict] = []
    for model in [m.strip() for m in a.models.split(",") if m.strip()]:
        for var in variants:
            print(f"\n=== {model} — réglage {var} ===")
            try:
                rows += run_model(model, var, items, folder, v, device, compute)
            except Exception as e:
                print(f"  ERREUR avec {model} : {type(e).__name__}: {e}")

    if not rows:
        return 1
    log_path = Path("logs/stt.csv")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    new = not log_path.exists()
    with log_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)

    summary = summarize(rows)
    print("\nModèle            Réglage  Appareil  Mots corrects  Phrases exactes  "
          "Latence méd./max  Chargement  VRAM")
    for s in summary:
        vram = f"{s['vram_mo']} Mo" if s["vram_mo"] != "" else "?"
        print(f"{s['model']:<17} {s['variante']:<8} {s['device']:<9} {s['accuracy']:>12.0%}  "
              f"{s['exact']:>7}/{s['n']:<7}  {s['lat_median']:>6.2f} / {s['lat_max']:.2f} s"
              f"  {s['load_s']:>8.1f} s  {vram}")
    best = best_choice(summary, a.max_latency)
    if best:
        print(f"\n=> Conseil : voice.whisper_model: {best['model']}  "
              f"({best['accuracy']:.0%} de mots corrects, {best['lat_median']:.2f} s médiane).")
    else:
        print(f"\n=> Aucun modèle sous {a.max_latency:.1f} s de latence médiane.")
    print(f"Détail : {log_path} (VRAM = mémoire GPU prise par Whisper, mesurée par NVML).")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    sys.exit(main())
