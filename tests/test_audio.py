import math
import queue
import threading

import numpy as np
import pytest

from couchdive.voice import stt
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
    def __init__(self, fail=None):
        self.fail = fail

    def transcribe(self, audio, **kw):
        if self.fail:
            raise self.fail
        return [_Seg(" bonjour ")], None


def test_transcription_repli_cpu_si_cuda_echoue(monkeypatch):
    loads = []

    def fake_load(self, device, compute_type):
        loads.append(device)
        self.whisper_device = device
        return _Whisper(RuntimeError("cublas64_12.dll is not found")) if device == "cuda" \
            else _Whisper()

    monkeypatch.setattr(stt.VoiceListener, "_load_whisper", fake_load)
    vl = stt.VoiceListener(queue.Queue(), threading.Event(), device="cuda")
    assert vl._transcribe(np.zeros(1600, dtype=np.int16).tobytes()) == "bonjour"
    assert loads == ["cuda", "cpu"] and vl.whisper_device == "cpu"
