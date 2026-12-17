import math
from pathlib import Path

import numpy as np

from couchdive.voice import cuda_dll
from couchdive.voice.audio import (
    NoiseFloor,
    frame_dbfs,
    normalize_peak,
    speech_gate,
    suggest_min_speech_dbfs,
)
from couchdive.voice.stt_test import best_choice, load_bench, load_wav, recording_done, save_wav, summarize
from couchdive.voice.text import (
    apply_aliases,
    build_prompt,
    correct_vocabulary,
    is_hallucination,
    word_accuracy,
    word_errors,
)

VOCAB = ["Explorateur de fichiers", "Téléchargements", "Documents", "Bloc-notes", "Chrome",
         "Spotify", "onglet", "fenêtre", "Allez", "oui", "non"]


# --- corrections ------------------------------------------------------------------
def test_corrections_des_erreurs_vues_chez_l_utilisateur():
    c = lambda t: correct_vocabulary(t, VOCAB)  # noqa: E731
    assert c("Ouvre l'exploiteur de chier.") == "Ouvre l'Explorateur de fichiers."
    assert c("ouvre le dossier des téléfergements.") == "ouvre le dossier des Téléchargements."
    assert c("ouvre le dossier téléchargement dans l'exploitateur de fichiers.") == \
        "ouvre le dossier Téléchargements dans l'Explorateur de fichiers."
    assert c("ouvre le bloc note") == "ouvre le Bloc-notes"


def test_corrections_prudentes():
    c = lambda t: correct_vocabulary(t, VOCAB)  # noqa: E731
    for t in ["Qu'est-ce que tu fais ?", "Arrête tout.", "télécharger le fichier",
              "Ouvre les téléchargements.", "Non, on se trouve pas dans les téléchargements.",
              "mets la musique sur spotifaille", ""]:
        assert c(t) == t
    # Les mots outils autour ne sont pas avalés.
    assert c("On regarde sur l'exploitateur de fichiers dans les téléchargements.") == \
        "On regarde sur l'Explorateur de fichiers dans les téléchargements."


def test_alias_seulement_sur_la_phrase_entiere():
    al = {"allait": "Allez"}
    assert apply_aliases("Allait.", al) == "Allez"
    assert apply_aliases("Il allait au bureau", al) == "Il allait au bureau"


def test_prompt_et_hallucinations():
    p = build_prompt(VOCAB)
    assert p.startswith("Commandes vocales") and "Bloc-notes" in p and p.endswith(".")
    assert build_prompt([]) == ""
    assert is_hallucination("Sous-titrage ST' 501")
    assert is_hallucination("Merci d'avoir regardé !")
    assert is_hallucination("Chrome, Spotify, onglet", p)
    assert not is_hallucination("Ouvre Chrome", p)          # « ouvre » n'est pas dans le prompt
    assert not is_hallucination("oui non", p)               # moins de 3 mots
    assert is_hallucination("  ")


def test_taux_de_mots_corrects():
    assert word_errors("Ouvre l'explorateur de fichiers", "ouvre l'Explorateur de fichiers.") == (0, 5)
    assert word_accuracy("Va dans les téléchargements", "va dans les telechargements") == 1.0
    assert word_accuracy("Ouvre l'explorateur de fichiers", "Ouvre l'exploiteur de chier") == 0.6
    assert word_accuracy("Allez", "") == 0.0
    assert word_accuracy("Allez", "Allait") == 0.0


# --- niveaux et détection de parole -----------------------------------------------
def test_bruit_de_fond_descend_vite_et_monte_lentement():
    nf = NoiseFloor(initial=-60)
    for _ in range(30):
        nf.update(-80)
    assert nf.value < -79
    for _ in range(30):                      # 0,9 s de bruit fort : à peine bougé
        nf.update(-40)
    assert nf.value < -73
    nf.update(-math.inf)
    assert nf.value >= -90


def test_seuil_de_parole():
    assert speech_gate(-40, -80, 12, -52)
    assert not speech_gate(-60, -80, 12, -52)              # faux déclenchements du journal
    assert not speech_gate(-50, -45, 12, -70)              # trop près du bruit de fond


def test_normalisation():
    a = np.full(100, 0.1, dtype=np.float32)                 # -20 dBFS
    b, g = normalize_peak(a)
    assert round(g) == 17 and round(20 * math.log10(float(np.max(b)))) == -3
    _, g1 = normalize_peak(np.full(100, 0.02, dtype=np.float32))   # -34 dBFS : gain plafonné
    assert g1 == 30
    c, g2 = normalize_peak(np.full(10, 0.0001, dtype=np.float32), max_gain_db=30)
    assert g2 == 30
    d, g3 = normalize_peak(np.full(10, 0.9, dtype=np.float32))
    assert g3 == 0 and float(d[0]) == np.float32(0.9)
    assert normalize_peak(np.zeros(5, dtype=np.float32))[1] == 0


def test_conseil_de_seuil():
    levels = [-80.0] * 50 + [-40.0] * 30
    assert suggest_min_speech_dbfs(levels, -80) == -52
    assert suggest_min_speech_dbfs([-80.0] * 50, -80) is None
    assert frame_dbfs(np.full(480, 3277, dtype=np.int16)) < -19


# --- banc stt-test ------------------------------------------------------------------
def test_fin_d_enregistrement():
    voix, calme = [-40.0] * 10, [-70.0] * 27
    assert recording_done(voix + calme, -52, 27)
    assert not recording_done(calme + calme, -52, 27)      # jamais parlé
    assert not recording_done(voix + calme[:10], -52, 27)


def test_resume_et_conseil():
    rows = []
    for model, lat, acc in [("small", 0.2, 0.6), ("large-v3-turbo", 0.4, 0.95), ("medium", 1.5, 0.97)]:
        for i in range(3):
            rows.append({"model": model, "variante": "nouveau", "device": "cuda",
                         "latency_s": str(lat), "accuracy": str(acc if i else 1.0),
                         "load_s": "3.0", "vram_mo": 900})
    s = summarize(rows)
    assert len(s) == 3 and all(x["exact"] == 1 for x in s)
    assert best_choice(s, 1.0)["model"] == "large-v3-turbo"   # medium trop lent
    assert best_choice(s, 0.1) is None


def test_wav_aller_retour(tmp_path: Path):
    x = (np.sin(np.arange(16000) / 5) * 8000).astype(np.int16)
    save_wav(tmp_path / "01.wav", x)
    assert np.array_equal(load_wav(tmp_path / "01.wav"), x)
    (tmp_path / "phrases.tsv").write_text("01.wav\tAllez\n02.wav\tabsent\n", encoding="utf-8")
    assert load_bench(tmp_path) == [("01.wav", "Allez")]


# --- DLL CUDA -------------------------------------------------------------------------
def test_dossiers_bin_des_roues_nvidia(tmp_path: Path):
    (tmp_path / "cublas" / "bin").mkdir(parents=True)
    (tmp_path / "cublas" / "bin" / "cublas64_12.dll").write_bytes(b"")
    (tmp_path / "cuda_nvrtc" / "bin").mkdir(parents=True)
    (tmp_path / "cudnn" / "lib").mkdir(parents=True)
    dirs = cuda_dll.nvidia_bin_dirs([str(tmp_path), str(tmp_path)])
    assert [Path(d).parent.name for d in dirs] == ["cublas", "cuda_nvrtc"]
    assert cuda_dll.find_dll("cublas64_12.dll", dirs).endswith("cublas64_12.dll")
    assert cuda_dll.find_dll("cudnn64_9.dll", dirs) is None


def test_preparation_dll_sans_effet_hors_windows():
    assert cuda_dll.prepare_cuda_dlls() == []


def test_phrase_repetee_gardee_une_fois():
    from couchdive.voice.text import collapse_repeats
    assert collapse_repeats("Qu'est-ce que tu fais ? Qu'est-ce que tu fais ?") == "Qu'est-ce que tu fais ?"
    assert collapse_repeats("Qu'est ce que tu fais ? Qu'est-ce que tu fais ?") == "Qu'est ce que tu fais ?"
    assert collapse_repeats("Ouvre Chrome. Puis va sur YouTube.") == "Ouvre Chrome. Puis va sur YouTube."
    assert collapse_repeats("Allez.") == "Allez."
