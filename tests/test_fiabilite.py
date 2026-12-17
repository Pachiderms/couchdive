"""Fiabilité des actions : bascules (lecture/pause), double-clic, fenêtres, mesures."""

import csv
import json
import queue
import threading

import pytest
from PIL import Image

from couchdive.agent.actions import Click, DoubleClick, WindowAction, parse_step
from couchdive.agent.intent import wants_to_open
from couchdive.agent.loop import Agent, is_toggle_candidate
from couchdive.agent.prompts import build_messages
from couchdive.config import Config
from couchdive.control.safety import Decision, SafetyGate
from couchdive.control.windows import (
    WindowChoice,
    WinInfo,
    check_outcome,
    format_windows,
    match_windows,
    number,
    resolve_window,
)
from couchdive.perception.screen import Frame, Snapshot
from couchdive.perception.settle import SettleResult
from couchdive.perception.uia import OPEN_HINT, UIElement, format_elements, open_hint
from couchdive.ui.null_bridge import NullBridge


def wins():
    return number([
        WinInfo(101, "Lecture vidéo - YouTube - Google Chrome", "chrome.exe", active=True),
        WinInfo(102, "Sans titre - Bloc-notes", "notepad.exe"),
        WinInfo(103, "rapport.docx - Word", "winword.exe", maximized=True),
        WinInfo(104, "Documents", "explorer.exe", minimized=True),
        WinInfo(105, "Téléchargements", "explorer.exe"),
    ])


# --- fenêtres : choix et vérification (pur) -----------------------------------------

def test_liste_des_fenetres_pour_le_modele():
    text = format_windows(wins())
    assert "[1] « Lecture vidéo - YouTube - Google Chrome » (chrome.exe, active)" in text
    assert "[3] « rapport.docx - Word » (winword.exe, agrandie)" in text
    assert "[4] « Documents » (explorer.exe, réduite)" in text


@pytest.mark.parametrize("query, ids", [
    ("Documents", [4]),                  # titre exact
    ("youtube", [1]),                    # partie du titre, sans casse
    ("telechargements", [5]),            # sans accents
    ("notepad", [2]),                    # nom du programme
    ("explorer", [4, 5]),                # deux fenêtres du même programme
    ("word rapport", [3]),               # tous les mots
    ("Paint", []),
])
def test_correspondance_par_titre(query, ids):
    assert [w.id for w in match_windows(wins(), query)] == ids


def test_choix_par_numero_puis_titre_puis_fenetre_active():
    ws = wins()
    assert resolve_window(2, "", ws).win.hwnd == 102
    assert resolve_window(9, "", ws).error
    assert resolve_window(None, "", ws).win.hwnd == 101            # active
    c = resolve_window(None, "Bloc-notes", ws)
    assert c.win.hwnd == 102 and not c.ambiguous
    amb = resolve_window(None, "explorer", ws)
    assert amb.ambiguous and amb.win.hwnd == 104                  # la plus haute
    assert "aucune fenêtre" in resolve_window(None, "Paint", ws).error


def test_titre_ambigu_prefere_la_fenetre_active():
    ws = number([WinInfo(1, "Doc A - Word", "winword.exe"),
                 WinInfo(2, "Doc B - Word", "winword.exe", active=True)])
    c = resolve_window(None, "Word", ws)
    assert c.win.hwnd == 2 and c.ambiguous


@pytest.mark.parametrize("op, state, ok", [
    ("minimize", (True, True, False, False), True),
    ("minimize", (True, False, False, True), False),
    ("maximize", (True, False, True, True), True),
    ("restore", (True, False, False, True), True),
    ("restore", (True, False, True, True), False),
    ("close", (False, False, False, False), True),
    ("close", (True, False, False, True), False),
    ("focus", (True, False, False, True), True),
    ("focus", (True, True, False, False), False),
])
def test_verification_apres_action_fenetre(op, state, ok):
    assert check_outcome(op, *state)[0] is ok


def test_garde_fou_titre_ambigu_demande_confirmation():
    gate = SafetyGate([], [], ["keepass.exe"])
    step = parse_step('{"action":{"type":"window","op":"close","title":"explorer"}}')
    choice = resolve_window(None, "explorer", wins())
    decision, reason = gate.check(step, [], window=choice)
    assert decision == Decision.CONFIRM
    assert "fermer la fenêtre « Documents »" in reason and "2 fenêtres" in reason
    by_id = resolve_window(2, "", wins())                  # numéro seul : on demande
    assert gate.check(step, [], window=by_id)[0] == Decision.CONFIRM
    sure = resolve_window(2, "Sans titre - Bloc-notes", wins())
    assert sure.title_match and gate.check(step, [], window=sure)[0] == Decision.ALLOW
    kp = WindowChoice(WinInfo(9, "Base - KeePass", "keepass.exe"), [])
    assert gate.check(step, [], window=kp)[0] == Decision.BLOCK


def test_garde_fou_double_clic_comme_un_clic():
    gate = SafetyGate(["supprimer"], [], [])
    step = parse_step('{"action":{"type":"double_click","element_id":0}}')
    el = [UIElement(0, "Supprimer", "Button", 10, 10)]
    assert gate.check(step, el)[0] == Decision.CONFIRM


# --- double-clic ---------------------------------------------------------------------

def test_indice_double_clic_dans_l_explorateur():
    assert open_hint("explorer.exe", "ListItem") == OPEN_HINT
    assert open_hint("chrome.exe", "ListItem") == ""
    assert open_hint("explorer.exe", "Button") == ""
    el = [UIElement(0, "rapport.pdf", "ListItem", 5, 5, hint=OPEN_HINT)]
    assert format_elements(el) == "[0] ListItem 'rapport.pdf' (double-clic pour ouvrir)"


@pytest.mark.parametrize("texts, attendu", [
    (("ouvrir le fichier rapport.pdf",), True),
    (("", "dossier Documents", "Ouvre mes documents"), True),
    (("je lance le programme",), True),
    (("sélectionner le fichier",), False),
    (("cliquer sur Couvrir",), False),           # « ouvr » au milieu d'un mot
])
def test_veut_ouvrir(texts, attendu):
    assert wants_to_open(*texts) is attendu


def test_executor_double_clic():
    from couchdive.control.executor import Executor

    class Mouse:
        position = (0, 0)
        clicks = []

        def click(self, btn, n):
            self.clicks.append(n)

    ex = Executor.__new__(Executor)        # sans pynput
    ex.mouse, ex.Button = Mouse(), type("B", (), {"left": "L", "right": "R"})
    ex.move_duration_s, ex.stop_event = 0.0, threading.Event()
    snap = Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])
    ex.execute(DoubleClick(type="double_click", x=1, y=1), snap, [], pos=(5, 5))
    ex.execute(Click(type="click", x=1, y=1), snap, [], pos=(5, 5))
    assert Mouse.clicks == [2, 1]


def test_bascules():
    assert is_toggle_candidate(Click(type="click", x=1, y=1))
    assert is_toggle_candidate(parse_step('{"action":{"type":"hotkey","keys":["space"]}}').action)
    assert not is_toggle_candidate(parse_step('{"action":{"type":"hotkey","keys":["down"]}}').action)
    assert not is_toggle_candidate(parse_step('{"action":{"type":"scroll","dy":-3}}').action)


def test_prompt_contient_fenetres_et_consignes():
    snap = Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])
    msgs = build_messages("réduis YouTube", [], snap, [], "norm1000", 6, windows=wins())
    system, text = msgs[0]["content"], msgs[1]["content"][0]["text"]
    assert "double_click" in system and '"type":"window"' in system
    assert "BASCULES" in system
    assert "Fenêtres ouvertes" in text and "[2] « Sans titre - Bloc-notes »" in text


# --- boucle avec composants simulés ---------------------------------------------------

class Model:
    def __init__(self, *actions):
        self.replies = [json.dumps({"thought": t, "action": a}) for t, a in actions]
        self.texts = []

    def complete(self, msgs, response_format=None):
        self.texts.append(msgs[1]["content"][0]["text"])
        return self.replies.pop(0), 0.01


class Capture:
    """`results` : résultat d'attente renvoyé après chaque action, dans l'ordre."""

    def __init__(self, *results):
        self.results = list(results)

    def grab(self):
        return Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])

    def reference(self, before, size=96):
        return 0

    def settle(self, before, ref, params, stop_event=None):
        return self.results.pop(0) if self.results else SettleResult()


class Exec:
    def __init__(self):
        self.done = []

    def execute(self, a, snap, els, pos=None):
        self.done.append(a)


class Speaker:
    """Répond « oui » dans la file dès qu'une confirmation est demandée."""

    def __init__(self, inputs, answer="oui"):
        self.inputs, self.answer, self.said = inputs, answer, []

    def say(self, t):
        self.said.append(t)
        if "Je confirme" in t:
            self.inputs.put(self.answer)


class Metrics:
    def __init__(self):
        self.rows, self.tasks = [], []

    def log(self, **row):
        self.rows.append(row)

    def log_task(self, **row):
        self.tasks.append(row)


class Uia:
    def __init__(self, elements):
        self.elements = elements

    def snapshot(self):
        return self.elements


class Windows:
    def __init__(self, ws, after=(True, True, False, False)):
        self.ws, self.after, self.applied = ws, after, []

    def list(self):
        return self.ws

    def apply(self, op, win):
        self.applied.append((op, win.hwnd))

    def state(self, hwnd):
        return self.after


def agent(model, capture=None, uia=None, windows=None, safety=None, answer="oui"):
    inputs = queue.Queue()
    ex, met = Exec(), Metrics()
    a = Agent(Config(), model, capture or Capture(), uia, ex,
              safety or SafetyGate([], [], []), NullBridge(), Speaker(inputs, answer), met,
              inputs, threading.Event(), None, windows=windows)
    return a, ex, met


CHANGED = SettleResult(seconds=0.5, changed_frac=0.05, region="au centre")
HOVER = SettleResult(seconds=0.5, changed_frac=0.005, region="au centre")   # survol
PAUSED = SettleResult(seconds=0.4, animated_frac=0.2, animation_stopped=True)
PLAY = {"type": "click", "x": 500, "y": 500, "target": "vidéo"}


def test_pause_video_pas_relancee_par_erreur():
    """Problème signalé : pause puis relance de la vidéo. La 2e fois, le même clic
    n'est pas exécuté ; le modèle voit le résultat observé et termine."""
    model = Model(("mettre en pause", PLAY), ("toujours en lecture ?", PLAY),
                  ("en pause", {"type": "done", "summary": "Vidéo en pause."}))
    a, ex, met = agent(model, Capture(PAUSED))
    assert a.run_task("mets la vidéo en pause") == "Vidéo en pause."
    assert len(ex.done) == 1
    assert "résultat observé : une zone animée s'est arrêtée (vidéo mise en pause ?)" \
        in model.texts[1]
    assert "bascule" in model.texts[2]
    assert [r["action"] for r in met.rows] == ["click", "toggle_guard"]
    assert met.rows[0]["observed"] == "anim_arretee"
    assert met.tasks[0]["outcome"] == "done" and met.tasks[0]["actions"] == 1


def test_bascule_renvoyee_une_seconde_fois_est_executee():
    model = Model(("suivant", PLAY), ("suivant", PLAY), ("encore", PLAY),
                  ("fini", {"type": "done"}))
    a, ex, _ = agent(model, Capture(CHANGED, CHANGED))
    assert a.run_task("clique deux fois sur suivant") == "C'est fait."
    assert len(ex.done) == 2


def test_clic_sans_effet_repete_est_redirige_une_fois():
    """Même clic après un clic sans effet : il retomberait au même endroit. Le modèle
    est prié de viser autrement ; s'il insiste, le clic part."""
    model = Model(("clic", PLAY), ("encore", PLAY), ("encore", PLAY),
                  ("fini", {"type": "done"}))
    a, ex, met = agent(model, Capture(SettleResult(), SettleResult()))
    a.run_task("fais la tâche")
    assert len(ex.done) == 2
    assert "aucun changement visible" in model.texts[1]
    assert "Vise autrement" in model.texts[2]
    assert [r["action"] for r in met.rows][:2] == ["click", "noeffect_guard"]


def test_reduire_une_fenetre_par_son_numero():
    ws = Windows(wins())
    model = Model(("réduire YouTube", {"type": "window", "op": "minimize", "window": 1}),
                  ("fait", {"type": "done", "summary": "Réduite."}))
    a, ex, met = agent(model, windows=ws)
    assert a.run_task("réduis la fenêtre YouTube") == "Réduite."
    assert ws.applied == [("minimize", 101)] and ex.done == []
    assert "Fenêtres ouvertes" in model.texts[0]
    assert "fenêtre réduite" in model.texts[1]
    assert met.rows[0]["action"] == "window" and met.rows[0]["ok"] is True


def test_fenetre_pas_reduite_est_signalee():
    ws = Windows(wins(), after=(True, False, False, True))
    model = Model(("réduire", {"type": "window", "op": "minimize", "window": 2}),
                  ("?", {"type": "done"}))
    a, _, met = agent(model, windows=ws)
    a.run_task("réduis le bloc-notes")
    assert "fenêtre PAS réduite" in model.texts[1]
    assert met.tasks[0]["failed_actions"] == 1


def test_fenetre_introuvable_n_execute_rien():
    ws = Windows(wins())
    model = Model(("fermer", {"type": "window", "op": "close", "title": "Paint"}),
                  ("ok", {"type": "done"}))
    a, _, _ = agent(model, windows=ws)
    a.run_task("ferme Paint")
    assert ws.applied == []
    assert "aucune fenêtre ne correspond à « Paint »" in model.texts[1]


@pytest.mark.parametrize("answer, applied", [("oui", [("close", 104)]), ("non", [])])
def test_titre_ambigu_confirmation(answer, applied):
    ws = Windows(wins(), after=(False, False, False, False))
    model = Model(("fermer", {"type": "window", "op": "close", "title": "explorer"}),
                  ("ok", {"type": "done"}))
    a, _, _ = agent(model, windows=ws, answer=answer)
    a.run_task("ferme l'explorateur")
    assert ws.applied == applied
    if not applied:
        assert "numéro ET son titre exact" in model.texts[1]


def test_clic_simple_pour_ouvrir_un_fichier_devient_double_clic():
    els = [UIElement(0, "rapport.pdf", "ListItem", 50, 50, 0, 0, 100, 100, hint=OPEN_HINT)]
    model = Model(("ouvrir le fichier rapport.pdf", {"type": "click", "element_id": 0}),
                  ("ok", {"type": "done"}))
    a, ex, _ = agent(model, uia=Uia(els))
    a.run_task("ouvre rapport.pdf")
    assert isinstance(ex.done[0], DoubleClick)
    assert "double-clic pour ouvrir" in model.texts[0]
    assert "changé en double-clic" in model.texts[1]


def test_clic_simple_pour_selectionner_reste_simple():
    els = [UIElement(0, "rapport.pdf", "ListItem", 50, 50, 0, 0, 100, 100, hint=OPEN_HINT)]
    model = Model(("sélectionner le fichier", {"type": "click", "element_id": 0}),
                  ("ok", {"type": "done"}))
    a, ex, _ = agent(model, uia=Uia(els))
    a.run_task("sélectionne rapport.pdf")
    assert type(ex.done[0]) is Click


def test_journal_des_taches(tmp_path):
    from couchdive.utils.metrics import TASK_FIELDS, Metrics as M

    m = M(str(tmp_path / "steps.csv"), str(tmp_path / "tasks.csv"))
    m.log_task(task_id="a", goal="x", outcome="done", steps=2)
    rows = list(csv.DictReader((tmp_path / "tasks.csv").open(encoding="utf-8")))
    assert list(rows[0]) == TASK_FIELDS and rows[0]["outcome"] == "done"


def test_window_action_schema():
    w = WindowAction(type="window", op="maximize", title="Word")
    assert w.window is None and w.op == "maximize"


def test_resume_des_mesures():
    from couchdive.utils.stats import summarize

    tasks = [{"outcome": "done"}, {"outcome": "loop"}, {"outcome": "say"}, {"outcome": "done"}]
    steps = [{"action": "click", "ok": "True", "total_s": "2.0", "model_s": "1.5",
              "settle_s": "0.4", "observed": "partiel"},
             {"action": "click", "ok": "False", "total_s": "4.0", "model_s": "1.0",
              "settle_s": "", "observed": ""},
             {"action": "window", "ok": "True", "total_s": "1.0", "model_s": "0.8",
              "settle_s": "0.3", "observed": "grand"}]
    steps.append({"action": "intent_mismatch", "ok": "False", "model_s": "2.2"})
    r = summarize(tasks, steps)
    assert r["not_executed"] == {"intent_mismatch": 1} and "intent_mismatch" not in r["per_action"]
    assert r["old_steps_format"]                       # pas de colonne error
    assert r["action_tasks"] == 3 and r["success_rate"] == 0.667
    assert r["per_action"]["click"] == {"n": 2, "ok": 1, "total_s": 3.0, "model_s": 1.25,
                                        "settle_s": 0.4}
    assert r["observed"] == {"partiel": 1, "grand": 1}


def test_resume_causes_d_echec():
    from couchdive.utils.stats import summarize

    steps = [{"action": "click", "ok": "False", "observed": "sans_cible",
              "error": "element_id 12 absent (la liste va de 0 à 4) ; donne x et y"}] * 3
    r = summarize([], steps)
    assert r["errors"] == {"element_id 12 absent (la liste va de 0 à 4)": 3}
    assert not r["old_steps_format"]


def test_element_id_absent_sans_coordonnees_n_est_pas_execute():
    els = [UIElement(0, "OK", "Button", 5, 5, 0, 0, 10, 10)]
    model = Model(("clic", {"type": "click", "element_id": 7}),
                  ("ok", {"type": "done"}))
    a, ex, met = agent(model, uia=Uia(els))
    a.run_task("clique sur OK")
    assert ex.done == []
    assert "element_id 7 absent (la liste va de 0 à 0) ; donne x et y" in model.texts[1]
    assert met.rows[0]["observed"] == "sans_cible" and met.rows[0]["ok"] is False
    assert met.tasks[0]["actions"] == 0


def test_erreur_d_execution_journalisee():
    class Boom(Exec):
        def execute(self, a, snap, els, pos=None):
            raise RuntimeError("pynput HS")

    model = Model(("clic", PLAY), ("ok", {"type": "done"}))
    a, _, met = agent(model)
    a.executor = Boom()
    a.run_task("fais la tâche")
    assert met.rows[0]["ok"] is False and met.rows[0]["error"] == "RuntimeError: pynput HS"


# --- retours Windows du 17/12 : fichier refermé, mauvaises fenêtres fermées -----------

def test_numeros_de_fenetres_stables_apres_une_fermeture():
    from couchdive.control.windows import IdBook

    book = IdBook()
    a, b, c = (WinInfo(h, t) for h, t in ((1, "A"), (2, "B"), (3, "C")))
    assert [w.id for w in book.assign([a, b, c])] == [1, 2, 3]
    b2, c2 = WinInfo(2, "B"), WinInfo(3, "C")            # A fermée
    assert [w.id for w in book.assign([b2, c2])] == [2, 3]
    assert book.assign([WinInfo(9, "D"), c2])[0].id == 4  # jamais réutilisé


def test_fenetres_apparues_et_fermees():
    from couchdive.control.windows import diff_windows

    before = wins()
    after = [w for w in wins() if w.hwnd != 102] + [
        WinInfo(106, "notes.txt - Bloc-notes", "notepad.exe", id=6)]
    text = diff_windows(before, after)
    assert "nouvelle fenêtre : [6] « notes.txt - Bloc-notes »" in text
    assert "fenêtre fermée : « Sans titre - Bloc-notes »" in text
    assert diff_windows(before, wins()) == ""


def test_numero_et_titre_contradictoires():
    c = resolve_window(2, "explorer", wins())            # titre ambigu : on n'agit pas
    assert c.win is None and "« Sans titre - Bloc-notes », pas « explorer »" in c.error


def test_numero_faux_titre_unique_le_titre_l_emporte_avec_confirmation():
    c = resolve_window(2, "YouTube", wins())
    assert c.win.hwnd == 101 and not c.title_match
    gate = SafetyGate([], [], [])
    step = parse_step('{"action":{"type":"window","op":"close","window":2,"title":"YouTube"}}')
    assert gate.check(step, [], window=c)[0] == Decision.CONFIRM
    step = parse_step('{"action":{"type":"window","op":"minimize","window":2,"title":"YouTube"}}')
    assert gate.check(step, [], window=c)[0] == Decision.ALLOW


@pytest.mark.parametrize("policy, title, prior, attendu", [
    ("unless_exact", "Sans titre - Bloc-notes", 0, Decision.ALLOW),
    ("unless_exact", "Sans titre - Bloc-notes", 1, Decision.CONFIRM),   # 2e fermeture
    ("unless_exact", "", 0, Decision.CONFIRM),                          # numéro seul
    ("always", "Sans titre - Bloc-notes", 0, Decision.CONFIRM),
    ("never", "", 3, Decision.ALLOW),
])
def test_politique_de_fermeture(policy, title, prior, attendu):
    gate = SafetyGate([], [], [], confirm_window_close=policy)
    step = parse_step(json.dumps({"action": {"type": "window", "op": "close", "window": 2,
                                             "title": title}}))
    choice = resolve_window(2, title, wins())
    choice.prior_closes = prior
    decision, reason = gate.check(step, [], window=choice)
    assert decision == attendu
    if decision == Decision.CONFIRM:
        assert reason == "fermer la fenêtre « Sans titre - Bloc-notes » (notepad.exe)"


def test_reduire_ne_demande_pas_de_confirmation():
    gate = SafetyGate([], [], [])
    step = parse_step('{"action":{"type":"window","op":"minimize","window":2}}')
    assert gate.check(step, [], window=resolve_window(2, "", wins()))[0] == Decision.ALLOW


class OpeningWindows(Windows):
    """La liste change après la première action : un fichier s'est ouvert."""

    def __init__(self, ws, extra):
        super().__init__(ws)
        self.extra, self.calls = extra, 0

    def list(self):
        self.calls += 1
        return self.ws + (self.extra if self.calls > 1 else [])


def test_fichier_ouvert_vu_dans_la_liste_des_fenetres():
    opened = [WinInfo(106, "notes.txt - Bloc-notes", "notepad.exe", active=True, id=6)]
    model = Model(("ouvrir notes.txt", {"type": "double_click", "x": 10, "y": 10}),
                  ("ouvert", {"type": "done", "summary": "Ouvert."}))
    a, ex, _ = agent(model, windows=OpeningWindows(wins(), opened))
    assert a.run_task("ouvre notes.txt") == "Ouvert."
    assert "résultat observé : nouvelle fenêtre : [6] « notes.txt - Bloc-notes »" \
        in model.texts[1]
    assert "Ne ferme JAMAIS une fenêtre" in build_messages(
        "x", [], Capture().grab(), [], "norm1000", 6)[0]["content"]


def test_deuxieme_fermeture_demande_confirmation():
    ws = Windows(wins(), after=(False, False, False, False))
    model = Model(
        ("fermer", {"type": "window", "op": "close", "window": 2,
                    "title": "Sans titre - Bloc-notes"}),
        ("fermer", {"type": "window", "op": "close", "window": 3,
                    "title": "rapport.docx - Word"}),
        ("ok", {"type": "done"}))
    a, _, _ = agent(model, windows=ws, answer="non")
    a.run_task("ferme le bloc-notes")
    assert ws.applied == [("close", 102)]                # la 2e attend un « oui »
    assert "Ne la ferme pas" in model.texts[2]


def test_overlay_exclu_des_captures_sans_planter_hors_windows():
    pytest.importorskip("PyQt6.QtWidgets", exc_type=ImportError)
    from couchdive.ui.overlay import exclude_from_capture

    assert exclude_from_capture(0) is False


# --- précision : liste UIA, survol, mesures --------------------------------------------

def test_survol_ne_declenche_pas_la_garde_des_bascules():
    """Un clic tombé à côté (simple survol) peut être retenté tout de suite."""
    model = Model(("clic", PLAY), ("encore", PLAY), ("fini", {"type": "done"}))
    a, ex, _ = agent(model, Capture(HOVER, CHANGED))
    a.run_task("fais la tâche")
    assert len(ex.done) == 2


class Tree:
    """Arbre UIA simulé : chaque lecture d'élément coûte `cost` secondes."""

    def __init__(self, clock, cost=0.01):
        from couchdive.perception.uia import Node

        self.clock, self.cost, self.Node = clock, cost, Node
        self.kids = {"root": ["pane", "off"], "pane": [f"b{i}" for i in range(50)],
                     "off": ["hidden"]}

    def children(self, el):
        return self.kids.get(el, [])

    def read(self, el):
        self.clock.t += self.cost
        visible = el not in ("off", "hidden")
        ctype = "Pane" if el == "pane" else "Button"
        i = int(el[1:]) if el.startswith("b") else 0
        return self.Node(el, ctype, visible, True, (i * 10, 0, i * 10 + 8, 8))


class Tick:
    t = 0.0

    def __call__(self):
        return self.t


def test_liste_uia_partielle_gardee_au_lieu_de_vide():
    from couchdive.perception.uia import collect

    clock = Tick()
    tree = Tree(clock)
    els, status = collect("root", tree.read, tree.children, 80, 0.2, clock)
    assert status == "partiel" and 10 <= len(els) <= 20      # avant : liste vide
    assert [e.id for e in els] == list(range(len(els)))
    assert all(e.name != "hidden" for e in els)              # sous-arbre invisible sauté


def test_liste_uia_complete_et_plafond():
    from couchdive.perception.uia import collect

    clock = Tick()
    tree = Tree(clock, cost=0.0)
    els, status = collect("root", tree.read, tree.children, 80, 1.0, clock, "explorer.exe")
    assert status == "complet" and len(els) == 50
    els, status = collect("root", tree.read, tree.children, 5, 1.0, clock)
    assert status == "plafond" and len(els) == 5


def test_invite_sans_elements_demande_x_y():
    snap = Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])
    text = build_messages("x", [], snap, [], "norm1000", 6)[1]["content"][0]["text"]
    assert "sans element_id" in text


def test_mesures_uia_et_element_vise():
    class U(Uia):
        last_status = "partiel"

    els = [UIElement(0, "Enregistrer", "Button", 50, 50, 0, 0, 100, 100)]
    model = Model(("clic", {"type": "click", "element_id": 0}), ("ok", {"type": "done"}))
    a, _, met = agent(model, uia=U(els))
    a.run_task("enregistre")
    row = met.rows[0]
    assert row["uia_n"] == 1 and row["uia_status"] == "partiel" and row["hit"] == "Enregistrer"


def test_resume_uia_et_clics_sur_element():
    from couchdive.utils.stats import summarize

    steps = [{"action": "click", "ok": "True", "hit": "OK", "uia_status": "complet"},
             {"action": "click", "ok": "True", "hit": "", "uia_status": "partiel"},
             {"action": "double_click", "ok": "True", "hit": "a.txt",
              "uia_status": "erreur: COMError: x"}]
    r = summarize([], steps)
    assert r["clicks_on_element"] == (2, 3)
    assert r["uia_status"] == {"complet": 1, "partiel": 1, "erreur": 1}



# --- commande tapée dans le terminal de l'agent ---------------------------------------

class OwnTerminal(Windows):
    """Le premier plan est le terminal de l'agent : aucune fenêtre listée n'est active."""

    def __init__(self, ws):
        super().__init__([WinInfo(w.hwnd, w.title, w.process, id=w.id) for w in ws])

    def foreground_is_own(self):
        # Une mise au premier plan réussie fait passer le terminal en arrière-plan.
        return not any(op == "focus" for op, _ in self.applied)


class UiaSpy(Uia):
    def __init__(self, elements):
        super().__init__(elements)
        self.hwnds = []

    def snapshot(self, hwnd=None):
        self.hwnds.append(hwnd)
        return self.elements


def test_uia_lit_la_fenetre_cible_et_pas_le_terminal():
    spy = UiaSpy([])
    model = Model(("ok", {"type": "done"}))
    a, _, _ = agent(model, uia=spy, windows=OwnTerminal(wins()))
    a.run_task("la suite")
    assert spy.hwnds == [101]                 # la plus haute fenêtre, pas le terminal


def test_frappe_apres_mise_au_premier_plan_de_la_cible():
    ws = OwnTerminal(wins())
    model = Model(("taper", {"type": "type", "text": "bonjour"}), ("ok", {"type": "done"}))
    a, ex, _ = agent(model, windows=ws)
    a.run_task("tape bonjour")
    assert ws.applied == [("focus", 101)] and ex.done[0].type == "type"
    assert "mise au premier plan avant la frappe" in model.texts[1]


def test_pas_de_mise_au_premier_plan_si_une_fenetre_est_deja_active():
    ws = Windows(wins())
    model = Model(("taper", {"type": "type", "text": "x"}), ("ok", {"type": "done"}))
    a, _, _ = agent(model, windows=ws)
    a.run_task("tape x")
    assert ws.applied == []


def test_stats_depuis_une_date_et_exemples():
    from couchdive.utils.stats import examples, since

    rows = [{"ts": "2026-12-17 15:00:00", "outcome": "loop", "goal": "vieux"},
            {"ts": "2026-12-17 16:40:00", "outcome": "loop", "goal": "ouvre Paint"},
            {"ts": "2026-12-17 16:41:00", "outcome": "say", "goal": "que vois-tu"}]
    recent = since(rows, "2026-12-17 16:35")
    assert [r["goal"] for r in recent] == ["ouvre Paint", "que vois-tu"]
    assert examples(recent, "loop") == ["ouvre Paint"]
    assert since(rows, "") == rows


# --- terminal de l'agent ------------------------------------------------------------

def test_fenetre_de_l_agent_reconnue():
    from couchdive.control.windows import AGENT_TITLE, is_agent_window, is_terminal_process

    # Terminal Windows qui n'est pas un parent de l'agent (PowerShell lancé du menu
    # Démarrer, confié au Terminal) : reconnu par son titre ou par la fenêtre relevée.
    assert is_agent_window(9, 777, f"{AGENT_TITLE} - Windows PowerShell", {1}, set())
    assert is_agent_window(9, 777, "Windows PowerShell", {1}, {9})
    assert is_agent_window(9, 1, "x", {1}, set())
    assert not is_agent_window(9, 777, "Accueil - Explorateur", {1}, {8})
    assert is_terminal_process("WindowsTerminal.exe") and not is_terminal_process("explorer.exe")


class StuckTerminal(OwnTerminal):
    """Windows refuse de changer le premier plan : le terminal reste devant."""

    def foreground_is_own(self):
        return True


def test_jamais_de_frappe_dans_le_terminal_de_l_agent():
    ws = StuckTerminal(wins())
    model = Model(("aller", {"type": "hotkey", "keys": ["ctrl", "l"]}),
                  ("taper", {"type": "type", "text": "shell:downloads", "submit": True}),
                  ("ok", {"type": "done", "summary": "?"}))
    a, ex, met = agent(model, windows=ws)
    a.run_task("va dans les téléchargements")
    assert ex.done == []                          # aucune touche envoyée
    assert [r["action"] for r in met.rows] == ["terminal_agent", "terminal_agent"]
    assert "terminal de l'agent est au premier plan" in model.texts[1]


def test_raccourci_windows_permis_avec_le_terminal_devant():
    ws = StuckTerminal(wins())
    model = Model(("explorateur", {"type": "hotkey", "keys": ["win", "e"]}),
                  ("ok", {"type": "done", "summary": "ouvert"}))
    a, ex, _ = agent(model, windows=ws)
    a.run_task("ouvre l'explorateur")
    assert [d.type for d in ex.done] == ["hotkey"]


def test_clic_sur_le_terminal_de_l_agent_refuse():
    class Ws(Windows):
        def own_window_at(self, x, y):
            return True

    model = Model(("clic", {"type": "click", "x": 500, "y": 500, "target": "dossier"}),
                  ("ok", {"type": "done", "summary": "?"}))
    a, ex, met = agent(model, windows=Ws(wins()))
    a.run_task("clique sur le dossier")
    assert ex.done == [] and met.rows[0]["action"] == "terminal_agent"


def test_prompt_ne_pas_rouvrir():
    snap = Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])
    system = build_messages("x", [], snap, [], "norm1000", 6)[0]["content"]
    assert "au lieu d'en ouvrir une autre" in system
