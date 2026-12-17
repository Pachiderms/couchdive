import math
import queue
import threading

import numpy as np
import pytest

from couchdive.voice import stt, whisper
from couchdive.voice.audio import (
    FrameSplitter,
    is_cuda_load_error,
    is_silent,
    levels_dbfs,
    meter,
    resample_int16,
    resolve_input_device,
    to_mono_int16,
)

DEVICES = [
    {"name": "Haut-parleurs (Realtek)", "max_input_channels": 0},
    {"name": "Microphone (USB Audio)", "max_input_channels": 1},
    {"name": "Mixage stéréo", "max_input_channels": 2},
]


def test_resolve_par_defaut_numero_et_nom():
    assert resolve_input_device(None, DEVICES, 1) == 1
    assert resolve_input_device(None, DEVICES, -1) == 1      # pas de défaut : 1re entrée
    assert resolve_input_device(2, DEVICES, 1) == 2
    assert resolve_input_device("2", DEVICES, 1) == 2         # texte numérique = numéro
    assert resolve_input_device("usb", DEVICES, None) == 1


def test_resolve_erreurs():
    with pytest.raises(ValueError):
        resolve_input_device(0, DEVICES, 1)                    # sortie, pas une entrée
    with pytest.raises(ValueError):
        resolve_input_device("casque", DEVICES, 1)
    with pytest.raises(ValueError):
        resolve_input_device(None, DEVICES[:1], None)          # aucun micro


def test_resample_48k_vers_16k_garde_la_frequence():
    sr = 48_000
    t = np.arange(sr) / sr
    x = (10_000 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
    y = resample_int16(x, sr, 16_000)
    assert len(y) == 16_000 and y.dtype == np.int16
    spectrum = np.abs(np.fft.rfft(y.astype(np.float32)))
    assert abs(int(np.argmax(spectrum)) - 440) <= 1           # 1 Hz par case sur 1 s
    assert resample_int16(x, 16_000, 16_000) is not None


def test_to_mono_et_decoupage():
    stereo = np.array([[100, 300], [-100, -300]], dtype=np.int16)
    assert to_mono_int16(stereo).tolist() == [200, -200]
    sp = FrameSplitter(480)
    assert sp.push(np.zeros(300, dtype=np.int16)) == []
    frames = sp.push(np.zeros(700, dtype=np.int16))
    assert len(frames) == 2 and all(len(f) == 960 for f in frames)   # 480 × 2 octets


def test_niveaux_et_silence():
    rms, peak = levels_dbfs(np.zeros(100, dtype=np.int16))
    assert rms == -math.inf and is_silent(peak)
    rms, peak = levels_dbfs(np.full(100, 16384, dtype=np.int16))
    assert round(peak) == -6 and not is_silent(peak)
    assert meter(-math.inf) == "." * 30 and meter(0.0) == "#" * 30


def test_detection_erreur_cuda():
    assert is_cuda_load_error(RuntimeError("Library cublas64_12.dll is not found"))
    assert is_cuda_load_error(RuntimeError("Could not load library cudnn_ops64_9.dll"))
    assert not is_cuda_load_error(ValueError("mauvais format"))


class _Seg:
    def __init__(self, text):
        self.text = text


class _Whisper:
    def __init__(self, fail=None, warm_fail=None, text=" bonjour "):
        self.fail, self.warm_fail, self.text = fail, warm_fail, text
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append(kw)
        warm = kw.get("initial_prompt") is None and kw.get("beam_size") == 1 and len(audio) == 16000
        if warm and self.warm_fail:
            raise self.warm_fail
        if self.fail:
            raise self.fail
        return [_Seg(self.text)], None


def _fake_models(monkeypatch, cuda_model):
    loads = []

    def fake_new(self, device, compute_type):
        loads.append((device, compute_type))
        return cuda_model if device == "cuda" else _Whisper()

    monkeypatch.setattr(whisper.Transcriber, "_new_model", fake_new)
    return loads


def test_essai_au_demarrage_repli_cpu_si_cublas_manque(monkeypatch):
    loads = _fake_models(monkeypatch, _Whisper(warm_fail=RuntimeError(
        "Library cublas64_12.dll is not found or cannot be loaded")))
    msgs = []
    t = whisper.Transcriber("small", "cuda", options=whisper.SttOptions(), log=msgs.append)
    assert t.device == "cpu" and t.compute_type == "int8"
    assert loads == [("cuda", "int8_float16"), ("cpu", "int8")]
    assert any("tasks.ps1 sync" in m for m in msgs)       # message clair
    assert t.transcribe(np.zeros(1600, dtype=np.int16)).text == "bonjour"


def test_essai_reussi_reste_sur_cuda(monkeypatch):
    loads = _fake_models(monkeypatch, _Whisper())
    t = whisper.Transcriber("small", "cuda", log=lambda m: None)
    assert t.device == "cuda" and loads == [("cuda", "int8_float16")]


def test_transcription_repli_cpu_si_cuda_echoue_plus_tard(monkeypatch):
    loads = _fake_models(monkeypatch, _Whisper(fail=RuntimeError("cublas64_12.dll is not found")))
    t = whisper.Transcriber("small", "cuda", warmup=False, log=lambda m: None)
    assert t.device == "cuda"
    assert t.transcribe(np.zeros(1600, dtype=np.int16).tobytes()).text == "bonjour"
    assert loads[-1] == ("cpu", "int8") and t.device == "cpu"


def test_options_de_transcription():
    o = whisper.SttOptions(vocabulary=["Téléchargements", "Chrome"], beam_size=5)
    kw = o.transcribe_kwargs()
    assert kw["language"] == "fr" and kw["beam_size"] == 5
    assert kw["condition_on_previous_text"] is False and kw["vad_filter"] is False
    assert "Téléchargements" in kw["initial_prompt"]
    assert whisper.SttOptions(use_prompt=False).transcribe_kwargs()["initial_prompt"] is None


def test_post_traitement(monkeypatch):
    _fake_models(monkeypatch, _Whisper())
    o = whisper.SttOptions(vocabulary=["Explorateur de fichiers", "Téléchargements", "Documents"],
                           aliases={"allait": "Allez"})
    t = whisper.Transcriber("small", "cuda", options=o, log=lambda m: None)
    assert t.postprocess("Ouvre l'exploiteur de chier.").text == "Ouvre l'Explorateur de fichiers."
    assert t.postprocess("Allait.").text == "Allez"
    r = t.postprocess("Téléchargements, Documents, Explorateur de fichiers.")
    assert r.text == "" and "inventée" in r.dropped                  # écho du prompt
    assert t.postprocess("Sous-titres réalisés par la communauté d'Amara.org").text == ""
    assert t.postprocess(" . ").dropped == "vide"
    assert t.postprocess("Allez. Allez.").text == "Allez."


def test_ecoute_construit_le_transcripteur(monkeypatch):
    _fake_models(monkeypatch, _Whisper())
    vl = stt.VoiceListener(queue.Queue(), threading.Event(), device="cuda")
    assert vl.whisper_device == "cuda"
    # Trame faible (-60 dBFS) : jamais de la parole, même si webrtcvad hésite.
    quiet = (np.sin(np.arange(480) / 3) * 33).astype(np.int16).tobytes()
    assert not vl.is_speech(quiet)


def test_ecoute_depuis_la_config(monkeypatch):
    from couchdive.config import VoiceCfg
    _fake_models(monkeypatch, _Whisper())
    vl = stt.VoiceListener.from_config(VoiceCfg(min_speech_dbfs=-45, tts_tail_ms=250),
                                       queue.Queue(), threading.Event(), threading.Event())
    assert vl.min_speech_dbfs == -45 and vl.tts_tail_s == 0.25
    assert "Téléchargements" in vl.stt.options.vocabulary
