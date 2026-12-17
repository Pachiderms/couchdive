"""Chargement et validation de config.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator


class ModelCfg(BaseModel):
    base_url: str = "http://127.0.0.1:8080/v1"
    name: str = "local"
    temperature: float = 0.0
    max_tokens: int = 384
    coord_mode: Literal["norm1000", "pixel"] = "norm1000"
    timeout_s: float = 60.0
    structured_output: bool = True   # schéma JSON imposé (champ intent en premier)


class PerceptionCfg(BaseModel):
    # Écrans envoyés au modèle : "active", "primary", "all" ou numéros ([1, 2]).
    monitors: str | int | list[int] = "active"
    max_width: int = 1280          # largeur de la capture quand un seul écran est envoyé
    multi_max_width: int = 1024    # largeur de chaque capture quand plusieurs sont envoyées
    max_screens: int = 3           # plafond d'images par étape (budget VRAM)
    # Côtés de l'image arrondis à ce multiple : 32 pour Qwen3-VL / GUI-Owl-1.5 / Holo2,
    # 28 pour Qwen2.5-VL / UI-TARS-1.5 (1 = pas d'arrondi).
    align: int = 32
    jpeg_quality: int = 85
    use_uia: bool = True
    uia_max_elements: int = 80
    uia_time_budget_s: float = 0.5  # lecture de l'arbre UIA coupée ici (éléments trouvés gardés)
    list_windows: bool = True      # liste des fenêtres ouvertes dans le prompt (action window)
    max_windows: int = 15
    read_window_text: bool = True  # texte des terminaux et du Bloc-notes lu par UIA
    window_text_lines: int = 30
    read_media: bool = True        # état lecture/pause lu par Windows (action media)
    media_timeout_s: float = 0.5

    @field_validator("monitors")
    @classmethod
    def _check_monitors(cls, v):
        from couchdive.perception.monitors import parse_monitor_spec

        parse_monitor_spec(v)
        return v


DEFAULT_VOCABULARY = (
    "Explorateur de fichiers", "Téléchargements", "Documents", "Bureau", "Images",
    "Musique", "Vidéos", "Bloc-notes", "Paramètres", "Chrome", "Firefox", "Edge",
    "Spotify", "YouTube", "Discord", "onglet", "fenêtre", "dossier", "fichier",
    "double-clic", "Allez", "oui", "non", "stop",
)
DEFAULT_ALIASES = {"allait": "Allez", "allé": "Allez", "allée": "Allez"}


class VoiceCfg(BaseModel):
    enabled: bool = True
    whisper_model: str = "large-v3-turbo"   # mesure stt-test du 17/12 : 91 % vs 87 % (small)
    whisper_device: str = "cuda"
    whisper_compute_type: str = "int8_float16"   # CPU : int8 d'office
    whisper_warmup: bool = True    # essai au démarrage : GPU utilisable ou repli CPU tout de suite
    language: str = "fr"
    beam_size: int = 5
    # Vocabulaire de l'agent : prompt de Whisper (orthographe) et corrections légères
    vocabulary: list[str] = Field(default_factory=lambda: list(DEFAULT_VOCABULARY))
    use_prompt: bool = True
    corrections: bool = True
    aliases: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_ALIASES))
    normalize: bool = True         # amplifie la phrase (pic à -3 dBFS) avant Whisper
    max_gain_db: float = 30.0
    vad_aggressiveness: int = 2
    silence_ms: int = 600
    speech_start_ms: int = 120
    min_speech_ms: int = 300
    # Détection de parole : webrtcvad ET trame assez forte (bruit de fond adaptatif)
    snr_db: float = 12.0           # écart minimal au bruit de fond
    min_speech_dbfs: float = -65.0  # plancher absolu de la voix (tasks.ps1 mic, 17/12)
    tts_tail_ms: int = 400         # micro encore ignoré après la fin de la synthèse vocale
    input_device: int | str | None = None
    input_samplerate: int | None = None
    level_log_s: float = 10.0
    tts_engine: Literal["pyttsx3", "kokoro"] = "pyttsx3"


class AgentCfg(BaseModel):
    max_steps: int = 25
    history_steps: int = 6
    # Attente de stabilité après chaque action (perception/settle.py)
    settle_timeout_s: float = 2.5  # plafond (écran qui bouge sans arrêt)
    settle_min_s: float = 0.3      # délai minimal avant de regarder l'écran
    settle_change_wait_s: float = 0.6  # écran encore identique : attente d'une réaction
    settle_poll_s: float = 0.1     # intervalle entre deux comparaisons
    settle_stable_polls: int = 2   # comparaisons calmes d'affilée = écran stable
    settle_thumb_px: int = 160     # côté des miniatures comparées (plus grand = plus fin)
    settle_pixel_delta: float = 8.0  # écart de gris (0-255) compté comme un changement
    auto_double_click: bool = True  # clic simple pour « ouvrir » un fichier -> double-clic
    toggle_guard: bool = True      # même clic juste après un changement : redemander une fois
    done_needs_proof: bool = True  # ordre déclaré « déjà fait » sans agir : redemander une fois
    mouse_move_duration_s: float = 0.12
    zoom: bool = False             # second passage sur un recadrage (n'a pas aidé au calibrage)
    zoom_crop_px: int = 768        # largeur du recadrage, en pixels physiques de l'écran
    snap_to_uia: bool = True       # clic au centre du bouton UIA sous le point du modèle
    snap_radius_px: int = 20       # tolérance autour des boutons (pixels physiques)
    intent_prefilter: bool = True  # règles sans modèle : salutations et questions -> réponse


class SafetyCfg(BaseModel):
    confirm_keywords: list[str] = []
    app_whitelist: list[str] = []
    app_blacklist: list[str] = []
    confirm_timeout_s: float = 15
    # Fermer une fenêtre : always | unless_exact (sauf titre exact et unique, et jamais
    # deux fermetures d'affilée sans confirmer) | never (seul le titre ambigu confirme)
    confirm_window_close: Literal["always", "unless_exact", "never"] = "unless_exact"
    hard_exit_after_s: float = 2.0


class OverlayCfg(BaseModel):
    enabled: bool = True
    exclude_from_capture: bool = True    # calque absent des captures envoyées au modèle
    # Panneau de statut (réponse de l'agent) : s'ajuste au texte, en pixels logiques.
    status_font_pt: float = 11
    status_min_width: float = 420
    status_min_height: float = 34
    status_max_width_ratio: float = Field(0.6, gt=0, le=1)    # part de l'écran du panneau
    status_max_height_ratio: float = Field(0.4, gt=0, le=1)
    status_padding: float = 8
    status_bottom_margin: float = 36
    status_overflow: Literal["scroll", "ellipsis"] = "scroll"  # au-delà du maximum
    status_scroll_speed: float = 40      # pixels logiques par seconde
    status_scroll_pause_s: float = 1.5   # pause en haut et en bas du texte


class DebugCfg(BaseModel):
    save_clicks: bool = False      # enregistre la capture + la cible de chaque clic
    save_steps: bool = False       # image + texte envoyés et réponse (rejeu) ; true dans config.yaml
    keep_steps: int = 200          # nombre d'étapes gardées dans dir/steps
    dir: str = "logs/debug"


class MetricsCfg(BaseModel):
    csv_path: str = "logs/steps.csv"
    tasks_csv_path: str = "logs/tasks.csv"   # une ligne par tâche (taux de réussite)


class Config(BaseModel):
    model: ModelCfg = ModelCfg()
    perception: PerceptionCfg = PerceptionCfg()
    voice: VoiceCfg = VoiceCfg()
    agent: AgentCfg = AgentCfg()
    safety: SafetyCfg = SafetyCfg()
    overlay: OverlayCfg = OverlayCfg()
    metrics: MetricsCfg = MetricsCfg()
    debug: DebugCfg = DebugCfg()


def load_config(path: str | Path = "config.yaml") -> Config:
    p = Path(path)
    data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    return Config.model_validate(data or {})
