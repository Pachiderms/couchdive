"""État lu par Windows, « déjà fait » sans preuve, action media, rejeu, oui/non."""

from __future__ import annotations

import json

from PIL import Image

from couchdive.agent.intent import answer_kind, is_correction, is_noise
from couchdive.agent.loop import target_mismatch
from couchdive.agent.prompts import build_messages, state_text
from couchdive.control.windows import WinInfo, number
from couchdive.perception.media import (
    MediaSession, already_done, app_label, check_outcome, choose_session, format_media,
)
from couchdive.perception.screen import Frame, Snapshot
from couchdive.perception.uia import UIElement
from couchdive.utils.replay import latest, load_exchange, save_exchange, user_text
from test_fiabilite import Model, agent

SPOTIFY = MediaSession("Spotify", "lecture", "Titre", "Artiste", current=True, key="Spotify.exe")
CHROME = MediaSession("Chrome", "pause", "Vidéo", "", key="Chrome")


class Media:
    def __init__(self, sessions, after=None):
        self.list, self.after, self.applied = sessions, after, []

    def sessions(self):
        return self.list

    def apply(self, op, target):
        self.applied.append((op, target.app))
        return self.after


def explorer_wins():
    return number([WinInfo(201, "Accueil", "explorer.exe", active=True),
                   WinInfo(202, "Terminal", "WindowsTerminal.exe")])


# --- pur --------------------------------------------------------------------------------

def test_noms_d_applications():
    assert app_label("Spotify.exe") == "Spotify"
    assert app_label("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic") == "Lecteur multimédia"
    assert app_label("Chrome") == "Chrome"
    assert app_label("308046B0AF4A39CB") == "Firefox"


def test_choix_de_session_et_deja_fait():
    assert choose_session([CHROME, SPOTIFY], op="pause") is SPOTIFY     # celle qui joue
    assert choose_session([CHROME, SPOTIFY], op="play") is CHROME       # celle en pause
    assert choose_session([CHROME, SPOTIFY], app="chrome") is CHROME
    assert choose_session([]) is None
    assert already_done("pause", CHROME) and not already_done("pause", SPOTIFY)
    assert already_done("play", SPOTIFY)
    ok, _ = check_outcome("pause", SPOTIFY, MediaSession("Spotify", "pause", key="Spotify.exe"))
    assert ok
    assert not check_outcome("pause", SPOTIFY, SPOTIFY)[0]
    assert "EN LECTURE" in format_media([SPOTIFY, CHROME])


def test_etat_lu_par_windows_dans_le_prompt():
    t = state_text(explorer_wins()[0], [SPOTIFY])
    assert "Fenêtre au premier plan : « Accueil » (explorer.exe)" in t
    assert "l'Explorateur est sur « Accueil »" in t
    assert "Spotify « Titre — Artiste » : EN LECTURE" in t
    assert "aucun lecteur" in state_text(None, [])
    assert state_text(None, None) == ""
    snap = Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])
    msgs = build_messages("ouvre les téléchargements", [], snap, [], "norm1000", 6,
                          windows=explorer_wins(), foreground=explorer_wins()[0], media=[])
    system, text = msgs[0]["content"], msgs[1]["content"][0]["text"]
    assert text.index("État lu par Windows") < text.index("Capture")
    assert "SOURCES DE VÉRITÉ" in system and "« Pause » est affiché PENDANT" in system
    assert '"type":"open_folder"' in system and '"type":"media"' in system


def test_cible_differente():
    hit = UIElement(0, "Envoyer des commentaires", "Button", 10, 10)
    assert target_mismatch("dossier Téléchargements", hit)
    assert not target_mismatch("bouton Envoyer", hit)
    assert not target_mismatch("", hit) and not target_mismatch("x", None)


def test_oui_non_correction_bruit():
    assert answer_kind("oui") == "oui" and answer_kind("vas-y") == "oui"
    assert answer_kind("non") == "non" and answer_kind("je ne veux pas") == "non"
    assert answer_kind("Louis") == "autre" and answer_kind("bloqué") == "autre"   # plus de sous-chaînes
    assert is_correction("Non, on se trouve pas dans les téléchargements.")
    assert not is_correction("non")
    assert is_noise("Allait.") and not is_noise("pause") and not is_noise("Ferme")
    assert not is_noise("oui") and not is_noise("Bonjour") and not is_noise("ouvre Paint")


# --- boucle ------------------------------------------------------------------------------

def test_deja_fait_sans_preuve_redemande_une_fois():
    model = Model(("déjà là", {"type": "done", "summary": "On est dans Téléchargements."}),
                  ("aller", {"type": "hotkey", "keys": ["ctrl", "l"]}),
                  ("ok", {"type": "done", "summary": "Fait."}))
    a, ex, met = agent(model, windows=_Wins(explorer_wins()))
    assert a.run_task("ouvre les téléchargements") == "Fait."
    assert "non accepté" in model.texts[1] and "preuve" in model.texts[1]
    assert met.rows[0]["action"] == "done_sans_preuve"
    assert "Fenêtre au premier plan : « Accueil »" in model.texts[0]


def test_deja_fait_accepte_la_deuxieme_fois():
    model = Model(("déjà", {"type": "done", "summary": "Déjà ouvert."}),
                  ("preuve", {"type": "done", "summary": "Titre « Téléchargements »."}))
    a, _, _ = agent(model)
    assert a.run_task("ouvre les téléchargements") == "Titre « Téléchargements »."


def test_media_pause_deja_en_pause_ne_touche_a_rien():
    media = Media([CHROME])
    model = Model(("pause", {"type": "media", "op": "pause"}))
    a, ex, _ = agent(model)
    a.media = media
    out = a.run_task("mets la vidéo en pause")
    assert "déjà pause" in out and media.applied == [] and ex.done == []


def test_media_pause_sur_le_lecteur_qui_joue():
    media = Media([CHROME, SPOTIFY], after=MediaSession("Spotify", "pause", key="Spotify.exe"))
    model = Model(("pause", {"type": "media", "op": "pause"}),
                  ("ok", {"type": "done", "summary": "En pause."}))
    a, ex, met = agent(model)
    a.media = media
    assert a.run_task("mets la musique en pause") == "En pause."
    assert media.applied == [("pause", "Spotify")] and ex.done == []
    assert "média Spotify : pause" in model.texts[1]
    assert "Spotify « Titre — Artiste » : EN LECTURE" in model.texts[0]
    assert met.rows[0]["action"] == "media" and met.rows[0]["ok"]


def test_clic_a_confirmer_sur_une_autre_cible_n_est_pas_propose():
    from couchdive.control.safety import SafetyGate

    els = [UIElement(0, "Envoyer des commentaires", "Button", 500, 500, 480, 490, 520, 510)]

    class Uia:
        last_status = "complet"

        def snapshot(self, hwnd=None):
            return els

    model = Model(("dossier", {"type": "click", "x": 195, "y": 347,
                               "target": "dossier Téléchargements"}),
                  ("raccourci", {"type": "hotkey", "keys": ["ctrl", "l"]}),
                  ("ok", {"type": "done", "summary": "ok"}))
    a, ex, met = agent(model, uia=Uia(), safety=SafetyGate(["envoyer"], [], []))
    asked = []
    a.ask_confirmation = lambda what: asked.append(what) or True
    a.run_task("ouvre les téléchargements")
    assert asked == [] and [d.type for d in ex.done] == ["hotkey"]
    assert "le point tombe sur « Envoyer des commentaires »" in model.texts[1]
    assert met.rows[0]["action"] == "cible_differente"


def test_mot_isole_ignore_et_correction_reprend_la_demande():
    model = Model(("déjà", {"type": "done", "summary": "On est dans Téléchargements."}),
                  ("preuve", {"type": "done", "summary": "On est dans Téléchargements."}),
                  ("vérifie", {"type": "hotkey", "keys": ["ctrl", "l"]}),
                  ("ok", {"type": "done", "summary": "Corrigé."}))
    a, _, met = agent(model)
    a.run_task("ouvre les téléchargements")
    assert a.run_task("Allait.") == "Je n'ai pas compris. Peux-tu répéter ?"
    assert len(model.texts) == 2                       # le modèle n'a pas été appelé
    assert a.run_task("Non, on se trouve pas dans les téléchargements.") == "Corrigé."
    assert "l'utilisateur te corrige" in model.texts[2]
    assert "ouvre les téléchargements" in model.texts[2]


def test_non_a_une_proposition():
    model = Model(("?", {"type": "say", "text": "Veux-tu que j'ouvre Paint ?"}))
    a, _, _ = agent(model)
    a.run_task("Paint, tu connais ?")
    assert a.run_task("non") == "D'accord, je ne fais rien."


class _Wins:
    def __init__(self, ws):
        self.ws, self.applied = ws, []

    def list(self):
        return self.ws

    def foreground_is_own(self):
        return False

    def apply(self, op, w):
        self.applied.append((op, w.hwnd))


# --- rejeu -------------------------------------------------------------------------------

def test_enregistrement_et_rejeu(tmp_path):
    snap = Snapshot([Frame(Image.new("RGB", (64, 36), "red"), 2560, 1440, 0.0)])
    msgs = build_messages("ouvre", [], snap, [], "norm1000", 6)
    for k in range(3):
        save_exchange(tmp_path, "t1", k, msgs, {"type": "json_schema"}, '{"a":1}',
                      goal="ouvre", keep=2)
    files = sorted((tmp_path / "steps").glob("*.json"))
    assert len(files) == 2 and len(list((tmp_path / "steps").glob("*.jpg"))) == 2
    raw = json.loads(files[0].read_text(encoding="utf-8"))
    assert raw["messages"][1]["content"][1]["image_url"]["url"].startswith("file:")
    data = load_exchange(latest(tmp_path))
    url = data["messages"][1]["content"][1]["image_url"]["url"]
    assert url == msgs[1]["content"][1]["image_url"]["url"]       # image identique
    assert data["response_format"] == {"type": "json_schema"} and data["goal"] == "ouvre"
    assert "Objectif : ouvre" in user_text(data)


# --- dossiers et Explorateur (17/12, après la PR 28) -----------------------------------

def test_parents_de_l_agent_sans_l_explorateur():
    from couchdive.control.windows import agent_ancestors

    # PowerShell lancé du menu Démarrer : son parent est explorer.exe, qui ne doit pas
    # être pris pour l'agent (toutes les fenêtres de l'Explorateur disparaissaient).
    chain = [(10, "uv.exe"), (11, "powershell.exe"), (12, "explorer.exe"), (13, "winlogon.exe")]
    assert agent_ancestors(chain) == {10, 11}
    assert agent_ancestors([(5, "explorer.exe"), (6, "uv.exe")]) == set()
    assert agent_ancestors([(7, "WindowsTerminal.exe")]) == {7}


def test_resolution_des_dossiers():
    from couchdive.control.folders import resolve_folder

    assert resolve_folder("Téléchargements")[:2] == ("shell:Downloads", "Téléchargements")
    assert resolve_folder("le dossier des téléchargements")[0] == "shell:Downloads"
    assert resolve_folder("Documents")[1] == "Documents"
    assert resolve_folder("explorateur de fichiers")[1] == "Accueil"
    assert resolve_folder(r"C:\Users\moi\Projets")[1] == "Projets"
    assert resolve_folder("truc")[2].startswith("dossier inconnu")
    assert resolve_folder("")[2]


def test_verification_dossier_ouvert():
    from couchdive.control.folders import folder_outcome

    ok, text = folder_outcome("Téléchargements",
                              [WinInfo(1, "Téléchargements", "explorer.exe")])
    assert ok and "Téléchargements" in text
    ok, text = folder_outcome("Téléchargements", [WinInfo(1, "Accueil", "explorer.exe")])
    assert not ok and "Accueil" in text
    assert "aucun Explorateur ouvert" in folder_outcome("Bureau", [])[1]


def test_reponse_contredite_par_la_liste_des_fenetres():
    from couchdive.agent.loop import claims_absent_window

    ws = number([WinInfo(4, "Vidéo - YouTube", "firefox.exe", active=True)])
    assert "explorer.exe" in claims_absent_window(
        "L'explorateur de fichiers est déjà ouvert et au premier plan.", ws)
    assert claims_absent_window("L'explorateur est ouvert.",
                                ws + [WinInfo(5, "Accueil", "explorer.exe")]) == ""
    assert claims_absent_window("C'est fait.", ws) == ""


class Folders:
    def __init__(self, wins_after):
        self.opened, self.wins_after = [], wins_after

    def open(self, target, prefer=None):
        self.opened.append(target)
        return "nouvelle"


class _WinsAfter(_Wins):
    """La liste change après l'ouverture du dossier."""

    def __init__(self, before, after, folders):
        super().__init__(before)
        self.after, self.folders = after, folders

    def list(self):
        return self.after if self.folders.opened else self.ws


def test_deja_ouvert_faux_puis_ouverture_du_dossier():
    """Cas réel : Firefox au premier plan, aucun Explorateur ; « L'Explorateur est déjà
    ouvert » est refusé, puis open_folder ouvre Téléchargements sans clavier."""
    before = number([WinInfo(4, "Vidéo - YouTube", "firefox.exe", active=True)])
    after = before + [WinInfo(9, "Téléchargements", "explorer.exe")]
    folders = Folders(after)
    model = Model(("déjà", {"type": "say", "text": "L'explorateur de fichiers est déjà ouvert "
                                                   "et au premier plan."}),
                  ("ouvrir", {"type": "open_folder", "folder": "Téléchargements"}),
                  ("ok", {"type": "done", "summary": "Téléchargements ouvert."}))
    a, ex, met = agent(model, windows=_WinsAfter(before, after, folders))
    a.folders = folders
    assert a.run_task("va dans les téléchargements") == "Téléchargements ouvert."
    assert folders.opened == ["shell:Downloads"] and ex.done == []
    assert "aucune fenêtre explorer.exe" in model.texts[1]
    assert "Explorateur ouvert sur « Téléchargements »" in model.texts[2]
    assert [r["action"] for r in met.rows] == ["contradiction", "open_folder"]


def test_dossier_inconnu_n_ouvre_rien():
    folders = Folders([])
    model = Model(("ouvrir", {"type": "open_folder", "folder": "truc"}),
                  ("ok", {"type": "say", "text": "Quel dossier ?"}))
    a, _, _ = agent(model, windows=_Wins([]))
    a.folders = folders
    a.run_task("ouvre le dossier truc")
    assert folders.opened == [] and "dossier inconnu" in model.texts[1]


def test_message_de_boucle_avec_le_blocage():
    from couchdive.agent.loop import loop_message

    h = ["0: non exécuté : le terminal de l'agent est au premier plan : les touches "
         "n'ont pas été envoyées. Mets d'abord la bonne fenêtre au premier plan"]
    assert "Bloqué : le terminal de l'agent est au premier plan" in loop_message(h)
    assert loop_message(["0: ok"]).endswith("préciser ?")
