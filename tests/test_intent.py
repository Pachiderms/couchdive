"""Répondre ou agir : pré-filtre, schéma imposé, garde-fou de cohérence, « oui »."""

import json
import queue
import threading

import pytest
from PIL import Image

from couchdive.agent.intent import (
    MACHINE_TYPES,
    acts_on_machine,
    classify,
    response_format,
    step_schema,
)
from couchdive.agent.actions import parse_step
from couchdive.agent.loop import Agent
from couchdive.config import Config
from couchdive.control.safety import Decision
from couchdive.eval_intent import CASES, decision_of, prefilter_outcomes, run_model, score
from couchdive.perception.screen import Frame, Snapshot
from couchdive.ui.null_bridge import NullBridge


# --- pré-filtre ---------------------------------------------------------------------

def test_prefiltre_ne_se_trompe_jamais_sur_le_jeu_d_evaluation():
    outs = prefilter_outcomes()
    decided = [o for o in outs if o.got != "incertain"]
    assert len(decided) >= 30
    assert all(o.got == o.expected for o in decided)


@pytest.mark.parametrize("text, attendu", [
    ("Bonjour !", "repondre"),
    ("salut ça va", "repondre"),
    ("Que vois-tu ?", "repondre"),
    ("Tu vois le bouton Supprimer ?", "repondre"),        # « Supprimer » est un nom ici
    ("Comment ouvrir Paint ?", "repondre"),
    ("Peux-tu me dire ce qui est ouvert ?", "repondre"),
    ("Ouvre Paint", "agir"),
    ("Supprime ce fichier", "agir"),
    ("Pourrais-tu fermer Spotify ?", "agir"),
    ("Quelle fenêtre est ouverte ? Ferme-la", "incertain"),
    ("Le Wi-Fi ne marche plus", "incertain"),
    ("oui", "incertain"),
])
def test_classify(text, attendu):
    assert classify(text)[0] == attendu


def test_jeu_d_evaluation_equilibre():
    assert 30 <= len(CASES) <= 40
    labels = {e for _, e, _ in CASES}
    assert labels == {"repondre", "agir"}
    assert sum(c == "ambigu" for _, _, c in CASES) >= 5


# --- schéma imposé ---------------------------------------------------------------------

def test_schema_intent_en_premier():
    s = step_schema()
    assert list(s["properties"])[0] == "intent"
    assert s["properties"]["intent"]["enum"] == ["repondre", "agir"]
    types = [v["properties"]["type"].get("const") or v["properties"]["type"]["enum"][0]
             for v in s["properties"]["action"]["anyOf"]]
    assert set(types) == {"click", "double_click", "window", "media", "open_folder", "type", "hotkey", "scroll",
                          "point", "wait", "say", "done"}
    assert '"title": "' not in json.dumps(s)          # aucun titre pydantic
    window = next(v for v in s["properties"]["action"]["anyOf"]
                  if v["properties"]["type"].get("const") == "window")
    assert "title" in window["properties"]           # mais le champ title de window reste
    assert window["properties"]["op"]["enum"] == ["close", "minimize", "maximize",
                                                  "restore", "focus"]


def test_schema_reponse_seule_interdit_toute_action():
    s = step_schema(reply_only=True)
    assert s["properties"]["intent"]["enum"] == ["repondre"]
    act = s["properties"]["action"]
    assert "anyOf" not in act
    t = act["properties"]["type"]
    assert (t.get("const") or t["enum"][0]) == "say"
    rf = response_format(True)
    assert rf["type"] == "json_schema" and rf["json_schema"]["schema"] == s


def test_intent_lu_par_le_parseur():
    s = parse_step('{"intent":"repondre","thought":"","risky":false,'
                   '"action":{"type":"say","text":"Bonjour"}}')
    assert s.intent == "repondre" and not acts_on_machine(s.action)
    assert parse_step('{"action":{"type":"done"}}').intent is None
    assert "click" in MACHINE_TYPES and "say" not in MACHINE_TYPES


# --- client : repli si le serveur refuse le schéma ---------------------------------------

def test_client_repli_sans_schema(monkeypatch):
    from couchdive.model import client as C

    class Bad(Exception):
        status_code = 400

    calls = []

    class Comp:
        def create(self, **kw):
            calls.append(kw)
            if "response_format" in kw:
                raise Bad("response_format non géré")

            class R:
                choices = [type("c", (), {"message": type("m", (), {"content": "{}"})()})()]
            return R()

    m = C.ModelClient("http://127.0.0.1:1/v1", "x")
    m.client = type("o", (), {"chat": type("c", (), {"completions": Comp()})()})()
    raw, _ = m.complete([], response_format=response_format())
    assert raw == "{}" and not m.structured_output
    assert "response_format" in calls[0] and "response_format" not in calls[1]
    m.complete([], response_format=response_format())
    assert "response_format" not in calls[2]          # plus de nouvel essai


# --- boucle ---------------------------------------------------------------------------------

class Cap:
    def grab(self):
        return Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])

    def reference(self, before, size=96):
        return 0

    def settle(self, before, ref, params, stop_event=None):
        from couchdive.perception.settle import SettleResult

        return SettleResult()


class Quiet:
    def __init__(self):
        self.said, self.done = [], []

    def say(self, t):
        self.said.append(t)

    def log(self, **row):
        pass

    def check(self, step, elements, hit=None):
        return Decision.ALLOW, ""

    def execute(self, a, snap, els, pos=None):
        self.done.append(a.type)


class Scripted:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.formats, self.texts = [], []

    def complete(self, msgs, response_format=None):
        self.formats.append(response_format)
        self.texts.append(msgs[1]["content"][0]["text"])
        return json.dumps(self.replies.pop(0)), 0.01


def make(model, **cfg_changes):
    cfg = Config()
    for k, v in cfg_changes.items():
        sect, key = k.split("__")
        setattr(getattr(cfg, sect), key, v)
    q = Quiet()
    return Agent(cfg, model, Cap(), None, q, q, NullBridge(), q, q, queue.Queue(),
                 threading.Event(), None), q


CLICK = {"type": "click", "x": 10, "y": 10, "target": "bouton"}


def test_salutation_reponse_seule_avec_schema_restreint():
    m = Scripted({"intent": "repondre", "action": {"type": "say", "text": "Bonjour !"}})
    agent, q = make(m)
    assert agent.run_task("Bonjour") == "Bonjour !"
    schema = m.formats[0]["json_schema"]["schema"]
    assert schema["properties"]["intent"]["enum"] == ["repondre"]
    assert "seulement une réponse" in m.texts[0]


def test_ordre_schema_complet():
    m = Scripted({"intent": "agir", "action": CLICK},
                 {"intent": "agir", "action": {"type": "done", "summary": "ok"}})
    agent, q = make(m)
    assert agent.run_task("Ouvre le Bloc-notes") == "ok"
    assert q.done == ["click"]
    first = m.formats[0]["json_schema"]["schema"]
    assert first["properties"]["intent"]["enum"] == ["agir"]        # ordre : agir imposé
    types = {v["properties"]["type"].get("const") or v["properties"]["type"]["enum"][0]
             for v in first["properties"]["action"]["anyOf"]}
    assert "say" not in types and "wait" not in types and "done" in types
    assert "C'est un ordre" in m.texts[0]
    # étapes suivantes : schéma complet (le modèle peut dire qu'il a fini ou poser une question)
    assert m.formats[1]["json_schema"]["schema"]["properties"]["intent"]["enum"] == [
        "repondre", "agir"]


def test_intent_repondre_mais_action_non_executee():
    # sortie libre (serveur sans schéma) : le modèle se contredit deux fois
    m = Scripted({"intent": "repondre", "action": CLICK},
                 {"intent": "repondre", "action": {**CLICK, "x": 20}})
    agent, q = make(m)
    out = agent.run_task("Le Wi-Fi ne marche plus")
    assert q.done == [] and "Veux-tu que je le fasse" in out


def test_pre_filtre_bloque_une_action_meme_sans_schema():
    m = Scripted({"intent": "agir", "action": CLICK},
                 {"intent": "repondre", "action": {"type": "say", "text": "Je vois un bureau."}})
    agent, q = make(m, model__structured_output=False)
    assert agent.run_task("Que vois-tu ?") == "Je vois un bureau."
    assert q.done == [] and m.formats == [None, None]


def test_oui_apres_une_proposition_reprend_la_demande():
    m = Scripted(
        {"intent": "repondre", "action": {"type": "say",
                                          "text": "C'est Ctrl+Maj+Échap. Veux-tu que je l'ouvre ?"}},
        {"intent": "agir", "action": {"type": "hotkey", "keys": ["ctrl", "shift", "esc"]}},
        {"intent": "agir", "action": {"type": "done", "summary": "Ouvert."}},
    )
    agent, q = make(m)
    agent.run_task("Comment ouvrir le gestionnaire des tâches ?")
    assert agent.run_task("oui") == "Ouvert."
    assert q.done == ["hotkey"]
    assert "gestionnaire des tâches" in m.texts[1] and "fais-le" in m.texts[1]
    assert m.formats[1]["json_schema"]["schema"]["properties"]["intent"]["enum"] == ["agir"]


def test_pre_filtre_desactivable():
    m = Scripted({"intent": "agir", "action": CLICK},
                 {"action": {"type": "done", "summary": "ok"}})
    agent, q = make(m, agent__intent_prefilter=False)
    agent.run_task("Que vois-tu ?")
    assert q.done == ["click"]                     # le modèle a décidé seul


# --- commande eval-intent avec un faux modèle ---------------------------------------------

def test_eval_intent_faux_modele():
    class Fake:
        """Agit dès qu'il voit un verbe d'action, même dans une question (défaut visé)."""

        def complete(self, msgs, response_format=None):
            goal = msgs[1]["content"][0]["text"].split("Objectif : ")[1].split("\n")[0]
            only = response_format and response_format["json_schema"]["schema"][
                "properties"]["intent"]["enum"] == ["repondre"]
            if not only and classify(goal)[0] != "repondre" or (
                    response_format is None and "?" not in goal):
                return json.dumps({"intent": "agir", "action": CLICK}), 0.01
            return json.dumps({"intent": "repondre",
                               "action": {"type": "say", "text": "ok"}}), 0.01

    cfg = Config()
    img = Image.new("RGB", (64, 36))
    s_prompt = score(run_model(Fake(), cfg, "prompt", img, log=lambda *_: None))
    s_filtre = score(run_model(Fake(), cfg, "filtre", img, log=lambda *_: None))
    assert s_filtre["agit_a_tort"] < s_prompt["agit_a_tort"]
    assert s_filtre["n"] == len(CASES)


def test_decision_of():
    assert decision_of('{"action":{"type":"say","text":"x"}}') == "repondre"
    assert decision_of('{"action":{"type":"click","x":1,"y":1}}') == "agir"
    assert decision_of("Bonjour !") == "repondre"
    assert decision_of('{"action":{"type":"vol"}}') == "erreur"


@pytest.mark.parametrize("text", [
    "Ferme cette fenêtre", "Clique sur le bouton Démarrer", "Tape bonjour dans le document",
    "Monte le son", "Enregistre le fichier", "Mets la vidéo en pause",
    "Cherche des recettes de crêpes", "Pourrais-tu agrandir cette fenêtre ?",
    "J'aimerais que tu crées un nouveau dossier sur le bureau",
    "Montre-moi où est le menu Fichier",
])
def test_ordres_rates_au_17_12_imposent_une_action(text):
    """Ordres auxquels Qwen3-VL-8B a répondu au lieu d'agir (mesure réelle du 17/12)."""
    assert classify(text)[0] == "agir"
    m = Scripted({"intent": "agir", "action": CLICK}, {"action": {"type": "done"}})
    agent, q = make(m)
    agent.run_task(text)
    assert m.formats[0]["json_schema"]["schema"]["properties"]["intent"]["enum"] == ["agir"]


def test_schema_ordre_sans_say_ni_wait():
    s = step_schema(act_only=True)
    types = {v["properties"]["type"].get("const") or v["properties"]["type"]["enum"][0]
             for v in s["properties"]["action"]["anyOf"]}
    assert types == set(MACHINE_TYPES) - {"wait"} | {"done"}


def test_actions_lues_dans_le_schema():
    from couchdive.agent import actions as A
    from couchdive.agent.intent import ACTION_MODELS

    assert ACTION_MODELS["click"] is A.Click and ACTION_MODELS["say"] is A.Say


# --- corrections après la mesure du 17/12 (ligne « filtre ») ----------------------------------

def test_decision_done_comptee_a_part():
    """done au lieu d'agir : ni action ni réponse (« fin »), affiché avec son summary."""
    from couchdive.eval_intent import said_text

    raw = '{"intent":"agir","action":{"type":"done","summary":"Aucune fenêtre ouverte."}}'
    assert decision_of(raw) == "fin"
    assert said_text(raw) == "Aucune fenêtre ouverte."
    from couchdive.eval_intent import Outcome
    s = score([Outcome("a", "agir", "ordre", "fin", 1.0),
               Outcome("b", "agir", "ordre", "repondre", 1.0)])
    assert s["fin_sans_agir"] == 1 and s["repond_a_tort"] == 1 and s["justes"] == 0


def test_capture_de_test_avec_fenetre():
    from couchdive.eval_intent import neutral_screen, window_screen

    a, b = neutral_screen(), window_screen()
    assert a.size == b.size == (1280, 704)
    assert a.size[0] % 32 == 0 and a.size[1] % 32 == 0
    assert a.getpixel((640, 300)) != b.getpixel((640, 300))   # une fenêtre au centre


@pytest.mark.parametrize("text", ["Fais défiler la page vers le bas",
                                  "Pourrais-tu agrandir cette fenêtre ?"])
def test_defiler_et_agrandir_sont_des_ordres(text):
    assert classify(text)[0] == "agir"


def test_prompt_designe_la_fenetre_active():
    from couchdive.agent.prompts import ACT_NOTE, SYSTEM_PROMPT

    assert "scroll" in SYSTEM_PROMPT.split("« la page »")[1]
    assert "déjà fait" in ACT_NOTE
    assert "à voix haute" in SYSTEM_PROMPT


def test_say_coupe_par_max_tokens_est_garde():
    from couchdive.agent.actions import parse_step

    raw = ('{"intent":"repondre","thought":"question","risky":false,"action":'
           '{"type":"say","text":"Appuie sur Win+Maj+S, puis choisis la zone. \\"Impr\\" capture')
    step = parse_step(raw)
    assert step.action.type == "say" and step.intent == "repondre"
    assert step.action.text.startswith("Appuie sur Win+Maj+S") and step.action.text.endswith("…")
    assert '"Impr" capture' in step.action.text
    assert decision_of(raw) == "repondre"
    assert parse_step(raw + "\\").action.type == "say"        # échappement coupé


@pytest.mark.parametrize("raw", [
    '{"intent":"agir","action":{"type":"click","x":12',          # action coupée : jamais exécutée
    '{"intent":"agir","action":{"type":"type","text":"bonjour',
    '{"intent":"repondre","action":{"type":"say","text":"',       # rien à dire
])
def test_autre_reponse_coupee_reste_une_erreur(raw):
    from couchdive.agent.actions import ParseError, parse_step

    with pytest.raises(ParseError):
        parse_step(raw)


def test_client_signale_une_reponse_coupee(capsys):
    from couchdive.model import client as C

    class Comp:
        def create(self, **kw):
            class R:
                choices = [type("c", (), {"finish_reason": "length",
                                          "message": type("m", (), {"content": "{"})()})()]
            return R()

    m = C.ModelClient("http://127.0.0.1:1/v1", "x", max_tokens=384)
    m.client = type("o", (), {"chat": type("c", (), {"completions": Comp()})()})()
    m.complete([])
    assert m.last_truncated and "coupée" in capsys.readouterr().out
