"""Écoute micro en continu : VAD (webrtcvad) + transcription (faster-whisper).

- `speech_started` est levé dès que l'utilisateur commence à parler : l'agent
  peut s'arrêter avant même la fin de la phrase (interruption à la Skydive).
- Chaque phrase transcrite est poussée dans `out_queue`.
- Le micro est ignoré pendant que la synthèse vocale parle (`mute_event`).
- Le micro est ouvert à **sa** fréquence native puis rééchantillonné à 16 kHz :
  beaucoup de micros sous Windows refusent d'ouvrir directement en 16 kHz.
- Whisper : si CUDA échoue (DLL cuBLAS/cuDNN absentes…), repli sur le CPU.
- Journal `[voix]` : périphérique, niveau sonore, parole détectée, texte, erreurs.
"""

from __future__ import annotations

import queue
import threading
import time

import numpy as np

from couchdive.voice.audio import (
    TARGET_SR,
    FrameSplitter,
    is_cuda_load_error,
    levels_dbfs,
    resample_int16,
    resolve_input_device,
    to_mono_int16,
)

FRAME_MS = 30
FRAME_SAMPLES = TARGET_SR * FRAME_MS // 1000      # 480 échantillons à 16 kHz


def log(msg: str) -> None:
    print(f"[voix] {msg}", flush=True)


class VoiceListener(threading.Thread):
    def __init__(
        self,
        out_queue: queue.Queue,
        mute_event: threading.Event,
        model_size: str = "small",
        device: str = "cuda",
        compute_type: str = "int8",
        language: str = "fr",
        vad_aggressiveness: int = 2,
        silence_ms: int = 600,
        input_device: int | str | None = None,
        input_samplerate: int | None = None,
        speech_start_ms: int = 90,
        min_speech_ms: int = 250,
        level_log_s: float = 3.0,
        stop_event: threading.Event | None = None,
    ):
        super().__init__(daemon=True, name="VoiceListener")
        import webrtcvad

        self.out_queue = out_queue
        self.mute_event = mute_event
        self.stop_event = stop_event or threading.Event()
        self.speech_started = threading.Event()
        self.vad = webrtcvad.Vad(vad_aggressiveness)
        self.language = language
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.start_frames = max(1, speech_start_ms // FRAME_MS)
        self.min_speech_frames = max(1, min_speech_ms // FRAME_MS)
        self.input_device = input_device
        self.input_samplerate = input_samplerate
        self.level_log_s = level_log_s
        self.model_size, self.compute_type = model_size, compute_type
        self._audio: queue.Queue[np.ndarray] = queue.Queue()
        self.whisper = self._load_whisper(device, compute_type)

    # --- Whisper ----------------------------------------------------------------
    def _load_whisper(self, device: str, compute_type: str):
        from faster_whisper import WhisperModel

        log(f"chargement de Whisper « {self.model_size} » sur {device}…")
        try:
            model = WhisperModel(self.model_size, device=device, compute_type=compute_type)
            self.whisper_device = device
        except Exception as e:
            if device == "cpu":
                raise
            log(f"Whisper n'a pas pu démarrer sur {device} ({e}). Repli sur le CPU.")
            model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
            self.whisper_device = "cpu"
        log(f"Whisper prêt ({self.whisper_device}).")
        return model

    def _transcribe(self, pcm: bytes) -> str:
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

        def run() -> str:
            segments, _ = self.whisper.transcribe(
                audio, language=self.language, beam_size=1, vad_filter=False,
                condition_on_previous_text=False,
            )
            return " ".join(s.text.strip() for s in segments).strip()

        try:
            return run()
        except Exception as e:
            # Sous Windows, les DLL CUDA manquantes n'apparaissent souvent qu'à la
            # première transcription : on bascule sur le CPU et on réessaie une fois.
            if self.whisper_device != "cpu" and is_cuda_load_error(e):
                log(f"erreur CUDA pendant la transcription ({e}). Repli sur le CPU.")
                self.whisper = self._load_whisper("cpu", "int8")
                return run()
            raise

    # --- micro ------------------------------------------------------------------
    def _callback(self, indata, frames, time_info, status):
        if status:
            self._status = str(status)
        if not self.mute_event.is_set():
            self._audio.put(np.frombuffer(bytes(indata), dtype=np.int16).copy())

    def run(self) -> None:
        try:
            self._run()
        except Exception as e:
            # Sans ça, une erreur dans ce thread passerait inaperçue : l'agent
            # semblerait simplement « ne pas entendre ».
            log(f"ERREUR, la voix est désactivée : {type(e).__name__}: {e}")

    def _run(self) -> None:
        import sounddevice as sd

        devices = sd.query_devices()
        default_in = sd.default.device[0] if sd.default.device else None
        dev = resolve_input_device(self.input_device, devices, default_in)
        info = devices[dev]
        src_sr = int(self.input_samplerate or info["default_samplerate"])
        hostapi = sd.query_hostapis(info["hostapi"])["name"]
        log(f"micro n°{dev} « {info['name']} » ({hostapi}), {src_sr} Hz"
            + (f" → {TARGET_SR} Hz" if src_sr != TARGET_SR else ""))

        splitter = FrameSplitter(FRAME_SAMPLES)
        buf = bytearray()
        in_speech, silent, voiced, speech_frames = False, 0, 0, 0
        self._status = ""
        last_level = time.perf_counter()
        level_chunk: list[np.ndarray] = []
        blocksize = max(1, src_sr * FRAME_MS // 1000)

        with sd.RawInputStream(device=dev, samplerate=src_sr, blocksize=blocksize,
                               channels=1, dtype="int16", callback=self._callback):
            log("écoute… (parle normalement ; la phrase se termine après un court silence)")
            while not self.stop_event.is_set():
                try:
                    block = self._audio.get(timeout=0.5)
                except queue.Empty:
                    if self.mute_event.is_set():
                        continue
                    if time.perf_counter() - last_level > max(self.level_log_s, 5):
                        log("aucun son reçu du micro depuis plusieurs secondes.")
                        last_level = time.perf_counter()
                    continue
                if self._status:
                    log(f"état du flux audio : {self._status}")
                    self._status = ""
                samples = resample_int16(to_mono_int16(block), src_sr, TARGET_SR)

                if self.level_log_s > 0:
                    level_chunk.append(samples)
                    if time.perf_counter() - last_level >= self.level_log_s:
                        rms, peak = levels_dbfs(np.concatenate(level_chunk))
                        log(f"niveau : moyen {rms:.0f} dBFS, pic {peak:.0f} dBFS"
                            + ("  (très faible : micro coupé ou mauvais micro ?)"
                               if peak < -50 else ""))
                        level_chunk.clear()
                        last_level = time.perf_counter()

                for frame in splitter.push(samples):
                    is_speech = self.vad.is_speech(frame, TARGET_SR)
                    if is_speech:
                        voiced += 1
                        silent = 0
                        if not in_speech and voiced >= self.start_frames:
                            in_speech = True
                            self.speech_started.set()
                            log("parole détectée…")
                    else:
                        voiced = 0
                        silent += 1
                    if in_speech or voiced:
                        buf.extend(frame)
                        speech_frames += 1 if is_speech else 0
                    if in_speech and silent >= self.silence_frames:
                        if speech_frames >= self.min_speech_frames:
                            t0 = time.perf_counter()
                            text = self._transcribe(bytes(buf))
                            dt = time.perf_counter() - t0
                            if len(text) > 1:
                                log(f"compris ({dt:.1f} s) : « {text} »")
                                self.out_queue.put(text)
                            else:
                                log(f"rien de compréhensible ({dt:.1f} s).")
                        else:
                            log("son trop court, ignoré.")
                        buf.clear()
                        in_speech, speech_frames = False, 0
                        self.speech_started.clear()
                    elif not in_speech and not voiced:
                        buf.clear()
                        speech_frames = 0
