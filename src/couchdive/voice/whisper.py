"""Transcription Whisper (faster-whisper) partagée par l'écoute micro et `tasks.ps1 stt-test`.

- Au chargement sur CUDA, une transcription d'essai (1 s de silence) force le
  chargement de cuBLAS : le bon appareil est connu **dès le démarrage**, avec un
  message clair si le GPU est inutilisable (repli sur le CPU).
- Avant Whisper : normalisation du niveau (micro faible), puis après : filtre
  des phrases inventées, réponses entières corrigées (`aliases`), termes du
  vocabulaire corrigés (`correct_vocabulary`), phrase répétée gardée une fois.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from couchdive.voice.audio import TARGET_SR, is_cuda_load_error, normalize_peak
from couchdive.voice.text import (
    apply_aliases,
    build_prompt,
    collapse_repeats,
    correct_vocabulary,
    is_hallucination,
)


@dataclass
class SttOptions:
    language: str = "fr"
    beam_size: int = 5
    vocabulary: list[str] = field(default_factory=list)
    use_prompt: bool = True
    corrections: bool = True
    aliases: dict[str, str] = field(default_factory=dict)
    normalize: bool = True
    max_gain_db: float = 30.0

    @property
    def prompt(self) -> str:
        return build_prompt(self.vocabulary) if self.use_prompt else ""

    def transcribe_kwargs(self) -> dict:
        """Arguments de `WhisperModel.transcribe` (pur, testé)."""
        return dict(
            language=self.language or None,
            beam_size=max(1, self.beam_size),
            vad_filter=False,                       # la détection de parole est faite avant
            condition_on_previous_text=False,       # chaque commande est indépendante
            initial_prompt=self.prompt or None,
            without_timestamps=True,
        )

    @classmethod
    def from_cfg(cls, v) -> "SttOptions":
        return cls(language=v.language, beam_size=v.beam_size, vocabulary=list(v.vocabulary),
                   use_prompt=v.use_prompt, corrections=v.corrections,
                   aliases=dict(v.aliases), normalize=v.normalize, max_gain_db=v.max_gain_db)


@dataclass
class Transcript:
    text: str                 # texte final (corrigé), "" si rien
    raw: str                  # sortie brute de Whisper
    seconds: float            # durée de la transcription
    gain_db: float = 0.0      # gain de normalisation appliqué
    dropped: str = ""         # raison si le texte est écarté (vide, phrase inventée…)


def _log(msg: str) -> None:
    print(f"[voix] {msg}", flush=True)


class Transcriber:
    def __init__(self, model_size: str = "small", device: str = "cuda",
                 compute_type: str = "int8_float16", options: SttOptions | None = None,
                 warmup: bool = True, log=_log):
        self.model_size = model_size
        if device == "cpu" and "float16" in compute_type:
            compute_type = "int8"                   # float16 n'existe pas sur CPU
        self.compute_type = compute_type
        self.options = options or SttOptions()
        self.warmup = warmup
        self.log = log
        self.device = device
        self.load_seconds = 0.0
        self.model = self._load(device, compute_type)

    # --- chargement -------------------------------------------------------------
    def _new_model(self, device: str, compute_type: str):
        from faster_whisper import WhisperModel
        return WhisperModel(self.model_size, device=device, compute_type=compute_type)

    def _load(self, device: str, compute_type: str):
        from couchdive.voice.cuda_dll import CUDA_HELP, prepare_cuda_dlls

        t0 = time.perf_counter()
        if device != "cpu":
            loaded = prepare_cuda_dlls(self.log)
            if loaded:
                self.log(f"DLL CUDA trouvées : {', '.join(loaded)}")
        self.log(f"chargement de Whisper « {self.model_size} » sur {device} ({compute_type})…")
        try:
            model = self._new_model(device, compute_type)
            if device != "cpu" and self.warmup:
                # Force le chargement de cuBLAS maintenant plutôt qu'au premier mot.
                segs, _ = model.transcribe(np.zeros(TARGET_SR, dtype=np.float32),
                                           language=self.options.language or None,
                                           beam_size=1, without_timestamps=True)
                list(segs)
            self.device = device
        except Exception as e:
            if device == "cpu":
                raise
            why = "DLL CUDA manquante" if is_cuda_load_error(e) else "erreur"
            self.log(f"GPU inutilisable pour Whisper ({why} : {e}).")
            self.log(CUDA_HELP)
            self.log("Repli sur le CPU (transcription plus lente).")
            model = self._new_model("cpu", "int8")
            self.device, self.compute_type = "cpu", "int8"
        self.load_seconds = time.perf_counter() - t0
        self.log(f"Whisper prêt ({self.device}, {self.load_seconds:.1f} s).")
        return model

    # --- transcription ----------------------------------------------------------
    def _run(self, audio: np.ndarray) -> str:
        segments, _ = self.model.transcribe(audio, **self.options.transcribe_kwargs())
        return " ".join(s.text.strip() for s in segments).strip()

    def transcribe(self, pcm: bytes | np.ndarray) -> Transcript:
        """Audio int16 mono 16 kHz (octets ou tableau) → Transcript."""
        a = np.frombuffer(pcm, dtype=np.int16) if isinstance(pcm, (bytes, bytearray)) \
            else np.asarray(pcm, dtype=np.int16)
        audio = a.astype(np.float32) / 32768.0
        gain = 0.0
        if self.options.normalize:
            audio, gain = normalize_peak(audio, max_gain_db=self.options.max_gain_db)
        t0 = time.perf_counter()
        try:
            raw = self._run(audio)
        except Exception as e:
            # Filet de sécurité : DLL CUDA qui manque seulement maintenant.
            if self.device == "cpu" or not is_cuda_load_error(e):
                raise
            self.log(f"erreur CUDA pendant la transcription ({e}). Repli sur le CPU.")
            self.model = self._new_model("cpu", "int8")
            self.device, self.compute_type = "cpu", "int8"
            raw = self._run(audio)
        dt = time.perf_counter() - t0
        return self.postprocess(raw, dt, gain)

    def postprocess(self, raw: str, seconds: float = 0.0, gain_db: float = 0.0) -> Transcript:
        """Filtres et corrections sur la sortie brute (pur, testé)."""
        o = self.options
        if len(raw.strip()) <= 1:
            return Transcript("", raw, seconds, gain_db, "vide")
        if is_hallucination(raw, o.prompt):
            return Transcript("", raw, seconds, gain_db, "phrase inventée sur du bruit")
        once = collapse_repeats(raw)
        text = apply_aliases(once, o.aliases)
        if o.corrections and text == once:
            text = correct_vocabulary(text, o.vocabulary)
        return Transcript(text, raw, seconds, gain_db)

    def close(self) -> None:
        """Libère le modèle (et sa VRAM) : utile pour comparer plusieurs tailles."""
        self.model = None
