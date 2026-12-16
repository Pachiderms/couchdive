"""Écoute micro en continu : VAD (webrtcvad) + transcription (faster-whisper).

- `speech_started` est levé dès que l'utilisateur commence à parler : l'agent
  peut s'arrêter avant même la fin de la phrase (interruption à la Skydive).
- Chaque phrase transcrite est poussée dans `out_queue`.
- Le micro est ignoré pendant que la synthèse vocale parle (`mute_event`).
"""

from __future__ import annotations

import queue
import threading

import numpy as np

SAMPLE_RATE = 16_000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000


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
    ):
        super().__init__(daemon=True, name="VoiceListener")
        import webrtcvad
        from faster_whisper import WhisperModel

        self.out_queue = out_queue
        self.mute_event = mute_event
        self.speech_started = threading.Event()
        self.vad = webrtcvad.Vad(vad_aggressiveness)
        self.whisper = WhisperModel(model_size, device=device, compute_type=compute_type)
        self.language = language
        self.silence_frames = silence_ms // FRAME_MS
        self._audio: queue.Queue[bytes] = queue.Queue()

    def _callback(self, indata, frames, time_info, status):
        if not self.mute_event.is_set():
            self._audio.put(bytes(indata))

    def _transcribe(self, pcm: bytes) -> str:
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self.whisper.transcribe(
            audio, language=self.language, beam_size=1, vad_filter=False,
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments).strip()

    def run(self) -> None:
        import sounddevice as sd

        buf = bytearray()
        in_speech, silent, voiced = False, 0, 0
        with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=FRAME_SAMPLES,
                               channels=1, dtype="int16", callback=self._callback):
            while True:
                frame = self._audio.get()
                if len(frame) != FRAME_SAMPLES * 2:
                    continue
                is_speech = self.vad.is_speech(frame, SAMPLE_RATE)
                if is_speech:
                    voiced += 1
                    silent = 0
                    if not in_speech and voiced >= 3:      # ~90 ms de voix : début de phrase
                        in_speech = True
                        self.speech_started.set()
                else:
                    voiced = 0
                    silent += 1
                if in_speech or voiced:
                    buf.extend(frame)
                if in_speech and silent >= self.silence_frames:
                    text = self._transcribe(bytes(buf))
                    if len(text) > 1:
                        self.out_queue.put(text)
                    buf.clear()
                    in_speech = False
                    self.speech_started.clear()
                elif not in_speech and not voiced:
                    buf.clear()
