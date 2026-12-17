"""Synthèse vocale dans un thread dédié (pyttsx3 par défaut, Kokoro en option)."""

from __future__ import annotations

import queue
import threading


class Speaker(threading.Thread):
    def __init__(self, mute_event: threading.Event, engine: str = "pyttsx3"):
        super().__init__(daemon=True, name="Speaker")
        self.mute_event = mute_event       # coupe le micro pendant qu'on parle
        self.engine_name = engine
        self._q: queue.Queue[str] = queue.Queue()

    def say(self, text: str) -> None:
        print(f"[agent] {text}")
        self._q.put(text)

    def run(self) -> None:
        if self.engine_name == "kokoro":
            speak = self._init_kokoro()
        else:
            speak = self._init_pyttsx3()
        while True:
            text = self._q.get()
            self.mute_event.set()
            try:
                speak(text)
            finally:
                self.mute_event.clear()

    def _init_pyttsx3(self):
        import pyttsx3   # pyttsx3 doit être créé dans le thread qui l'utilise

        eng = pyttsx3.init()
        for v in eng.getProperty("voices"):
            if "fr" in (v.id + v.name).lower():
                eng.setProperty("voice", v.id)
                break
        eng.setProperty("rate", 190)

        def speak(text: str) -> None:
            eng.say(text)
            eng.runAndWait()
        return speak

    def _init_kokoro(self):
        # TODO : télécharger kokoro-v1.0.onnx et voices-v1.0.bin (voir README)
        import sounddevice as sd
        from kokoro_onnx import Kokoro

        k = Kokoro("models/kokoro-v1.0.onnx", "models/voices-v1.0.bin")

        def speak(text: str) -> None:
            samples, sr = k.create(text, voice="ff_siwis", speed=1.1, lang="fr-fr")
            sd.play(samples, sr)
            sd.wait()
        return speak
