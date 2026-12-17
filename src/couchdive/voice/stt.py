"""Écoute micro en continu : détection de parole + transcription (faster-whisper).

- `speech_started` est levé dès que l'utilisateur commence à parler : l'agent
  peut s'arrêter avant même la fin de la phrase (interruption à la Skydive).
- Chaque phrase transcrite est poussée dans `out_queue`.
- Une trame compte comme parole si webrtcvad le dit **et** si elle dépasse le
  bruit de fond (estimé en continu, `NoiseFloor`) de `snr_db` et le plancher
  `min_speech_dbfs` : un bruit faible (-60 dBFS) ne déclenche plus Whisper.
- Le micro est ignoré pendant que la synthèse vocale parle (`mute_event`) et
  `tts_tail_ms` après : l'agent ne s'entend pas lui-même.
- Le micro est ouvert à **sa** fréquence native puis rééchantillonné à 16 kHz.
- Whisper (`voice/whisper.py`) : essai CUDA au démarrage, repli CPU clair.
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
    NoiseFloor,
    frame_dbfs,
    levels_dbfs,
    resample_int16,
    resolve_input_device,
    speech_gate,
    to_mono_int16,
)
from couchdive.voice.whisper import SttOptions, Transcriber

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
        compute_type: str = "int8_float16",
        language: str = "fr",
        vad_aggressiveness: int = 2,
        silence_ms: int = 600,
        input_device: int | str | None = None,
        input_samplerate: int | None = None,
        speech_start_ms: int = 120,
        min_speech_ms: int = 300,
        level_log_s: float = 10.0,
        stop_event: threading.Event | None = None,
        options: SttOptions | None = None,
        snr_db: float = 12.0,
        min_speech_dbfs: float = -65.0,
        tts_tail_ms: int = 400,
        warmup: bool = True,
    ):
        super().__init__(daemon=True, name="VoiceListener")
        import webrtcvad

        self.out_queue = out_queue
        self.mute_event = mute_event
        self.stop_event = stop_event or threading.Event()
        self.speech_started = threading.Event()
        self.vad = webrtcvad.Vad(vad_aggressiveness)
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.start_frames = max(1, speech_start_ms // FRAME_MS)
        self.min_speech_frames = max(1, min_speech_ms // FRAME_MS)
        self.input_device = input_device
        self.input_samplerate = input_samplerate
        self.level_log_s = level_log_s
        self.snr_db, self.min_speech_dbfs = snr_db, min_speech_dbfs
        self.tts_tail_s = tts_tail_ms / 1000
        self.noise = NoiseFloor()
        self._audio: queue.Queue[np.ndarray] = queue.Queue()
        opts = options or SttOptions(language=language)
        self.stt = Transcriber(model_size, device, compute_type, opts, warmup=warmup, log=log)

    @classmethod
    def from_config(cls, v, out_queue, mute_event, stop_event) -> "VoiceListener":
        return cls(out_queue, mute_event, v.whisper_model, v.whisper_device,
                   v.whisper_compute_type, v.language, v.vad_aggressiveness, v.silence_ms,
                   input_device=v.input_device, input_samplerate=v.input_samplerate,
                   speech_start_ms=v.speech_start_ms, min_speech_ms=v.min_speech_ms,
                   level_log_s=v.level_log_s, stop_event=stop_event,
                   options=SttOptions.from_cfg(v), snr_db=v.snr_db,
                   min_speech_dbfs=v.min_speech_dbfs, tts_tail_ms=v.tts_tail_ms,
                   warmup=v.whisper_warmup)

    @property
    def whisper_device(self) -> str:
        return self.stt.device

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

    def is_speech(self, frame: bytes) -> bool:
        """webrtcvad ET niveau au-dessus du bruit de fond et du plancher."""
        level = frame_dbfs(frame)
        if not speech_gate(level, self.noise.value, self.snr_db, self.min_speech_dbfs):
            return False
        return self.vad.is_speech(frame, TARGET_SR)

    def _finish(self, buf: bytearray) -> None:
        res = self.stt.transcribe(bytes(buf))
        if res.text:
            fixed = f" (entendu « {res.raw} »)" if res.text != res.raw else ""
            log(f"compris ({res.seconds:.1f} s) : « {res.text} »{fixed}")
            self.out_queue.put(res.text)
        elif res.dropped == "vide":
            log(f"rien de compréhensible ({res.seconds:.1f} s).")
        else:
            log(f"ignoré : {res.dropped} (« {res.raw} »).")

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
        deaf_until = 0.0

        def reset() -> None:
            nonlocal in_speech, silent, voiced, speech_frames
            buf.clear()
            in_speech, silent, voiced, speech_frames = False, 0, 0, 0
            self.speech_started.clear()

        with sd.RawInputStream(device=dev, samplerate=src_sr, blocksize=blocksize,
                               channels=1, dtype="int16", callback=self._callback):
            log("écoute… (parle normalement ; la phrase se termine après un court silence)")
            while not self.stop_event.is_set():
                try:
                    block = self._audio.get(timeout=0.5)
                except queue.Empty:
                    if self.mute_event.is_set():
                        deaf_until = time.perf_counter() + self.tts_tail_s
                        continue
                    if time.perf_counter() - last_level > max(self.level_log_s, 5):
                        log("aucun son reçu du micro depuis plusieurs secondes.")
                        last_level = time.perf_counter()
                    continue
                # Synthèse vocale en cours ou juste finie : on jette ce que le micro
                # entend (la voix de l'agent, l'écho de la pièce).
                now = time.perf_counter()
                if self.mute_event.is_set():
                    deaf_until = now + self.tts_tail_s
                if now < deaf_until:
                    if buf or in_speech:
                        reset()
                    continue
                if self._status:
                    log(f"état du flux audio : {self._status}")
                    self._status = ""
                samples = resample_int16(to_mono_int16(block), src_sr, TARGET_SR)

                if self.level_log_s > 0:
                    level_chunk.append(samples)
                    if now - last_level >= self.level_log_s:
                        rms, peak = levels_dbfs(np.concatenate(level_chunk))
                        log(f"niveau : moyen {rms:.0f} dBFS, pic {peak:.0f} dBFS, "
                            f"bruit de fond {self.noise.value:.0f} dBFS"
                            + ("  (silence total : micro coupé ou mauvais micro ?)"
                               if peak < -80 else ""))
                        level_chunk.clear()
                        last_level = now

                for frame in splitter.push(samples):
                    is_speech = self.is_speech(frame)
                    if not in_speech and not is_speech:
                        self.noise.update(frame_dbfs(frame))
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
                            self._finish(buf)
                        else:
                            log("son trop court, ignoré.")
                        reset()
                    elif not in_speech and not voiced:
                        buf.clear()
                        speech_frames = 0
