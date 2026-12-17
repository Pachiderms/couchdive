"""Précision des clics : taille d'image alignée, zoom, aimantation UIA, calibrage."""

import json
import queue
import re
import threading

import pytest
from PIL import Image

from couchdive.agent.grounding import (
    element_under,
    parse_point,
    refine_with_zoom,
    screen_to_image,
    snap_to_element,
    zoom_box,
    zoom_to_local,
)
from couchdive.agent.actions import Step, parse_step
from couchdive.calibrate import (
    make_test_pattern,
    run,
    summarize,
    verdict,
)
from couchdive.config import Config
from couchdive.control.safety import Decision, SafetyGate
from couchdive.perception.screen import Frame, Snapshot, model_size
from couchdive.perception.uia import UIElement


# --- taille de l'image envoyée -------------------------------------------------

@pytest.mark.parametrize("w, h, maxw, align, attendu", [
    (2560, 1440, 1280, 32, (1280, 704)),    # 720 n'est pas multiple de 32 -> 704 (comme llama.cpp)
    (1920, 1080, 1280, 32, (1280, 704)),
    (1920, 1080, 1024, 32, (1024, 576)),
    (2560, 1440, 1280, 28, (1288 - 28, 728)),  # jamais plus large que max_width
    (2560, 1440, 1280, 1, (1280, 720)),
    (800, 600, 1280, 32, (800, 608)),
])
def test_model_size(w, h, maxw, align, attendu):
    out = model_size(w, h, maxw, align)
    assert out == attendu
    assert out[0] <= maxw and out[0] % align == 0 and out[1] % align == 0


# --- lecture du point ------------------------------------------------------------

@pytest.mark.parametrize("raw, attendu", [
    ('{"x": 512, "y": 300}', (512, 300)),
    ('```json\n{"point_2d": [10, 20]}\n```', (10, 20)),
    ('{"bbox_2d": [100, 200, 300, 400]}', (200, 300)),
    ("click(start_box='(197,525)')", (197, 525)),
    ("[12.5, 40]", (12.5, 40)),
    ('{"none": true}', None),
    ("je ne sais pas", None),
])
def test_parse_point(raw, attendu):
    assert parse_point(raw) == attendu


# --- zoom ----------------------------------------------------------------------------

def test_zoom_box_reste_dans_l_ecran():
    assert zoom_box(1280, 720, 2560, 1440, 768) == (896, 504, 768, 432)
    assert zoom_box(10, 10, 2560, 1440, 768) == (0, 0, 768, 432)
    assert zoom_box(2555, 1435, 2560, 1440, 768) == (1792, 1008, 768, 432)
    assert zoom_box(5, 5, 640, 360, 768) == (0, 0, 640, 360)


def test_zoom_to_local():
    box = (896, 504, 768, 432)
    assert zoom_to_local(500, 500, "norm1000", box, 768, 448) == (896 + 384, 504 + 216)
    assert zoom_to_local(384, 224, "pixel", box, 768, 448) == (896 + 384, 504 + 216)


def _frame(w=2560, h=1440):
    full = Image.new("RGB", (w, h), (200, 200, 200))
    return Frame(full.resize((1280, 704)), w, h, 0.0, None, full)


def test_zoom_corrige_le_point():
    calls = []

    def complete(msgs):
        calls.append(msgs)
        return '{"x": 600, "y": 450}', 0.2      # un peu à droite du centre du recadrage

    z = refine_with_zoom(complete, _frame(), (1280, 720), "bouton OK", "norm1000")
    assert z.moved and z.box == (896, 504, 768, 432)
    assert z.local == (896 + round(0.6 * 767), 504 + round(0.45 * 431))
    txt = calls[0][1]["content"][0]["text"]
    assert "768x" in txt and "bouton OK" in txt


@pytest.mark.parametrize("reply", ['{"none": true}', "???", '{"x": 0, "y": 0}'])
def test_zoom_garde_le_point_si_douteux(reply):
    z = refine_with_zoom(lambda m: (reply, 0.1), _frame(), (1280, 720), "OK", "norm1000")
    assert z.local == (1280, 720) and not z.moved      # (0,0) : trop loin, ignoré


def test_zoom_sans_pleine_resolution():
    f = Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)
    z = refine_with_zoom(lambda m: 1 / 0, f, (5, 5), "x", "norm1000")
    assert z.local == (5, 5) and z.box is None


def test_screen_to_image():
    f = _frame()
    assert screen_to_image(2560, 1440, f) == (1280, 704)


# --- aimantation UIA -------------------------------------------------------------------

def el(i, name, ctype, l, t, r, b):
    return UIElement(i, name, ctype, (l + r) // 2, (t + b) // 2, l, t, r, b)


ELS = [
    el(0, "Document", "Document", 0, 0, 2000, 1400),
    el(1, "Enregistrer", "Button", 100, 100, 180, 130),
    el(2, "Envoyer", "Button", 300, 100, 380, 130),
    el(3, "Barre", "Button", 0, 1300, 2000, 1400),         # trop large pour viser le centre
]


def test_snap():
    assert snap_to_element(110, 105, ELS).name == "Enregistrer"
    assert snap_to_element(190, 115, ELS, radius=12).name == "Enregistrer"   # 10 px à côté
    assert snap_to_element(220, 115, ELS, radius=12) is None
    assert snap_to_element(50, 1350, ELS) is None                         # élément trop grand
    assert element_under(110, 105, ELS).name == "Enregistrer"
    assert element_under(1000, 700, ELS).name == "Document"


def test_garde_fou_voit_le_bouton_sous_un_clic_par_coordonnees():
    gate = SafetyGate(["envoyer"], [], [])
    step = parse_step('{"action":{"type":"click","x":340,"y":115}}')
    assert gate.check(step, ELS)[0] == Decision.ALLOW
    decision, reason = gate.check(step, ELS, hit=ELS[2])
    assert decision == Decision.CONFIRM and "Envoyer" in reason


# --- boucle : zoom + aimantation --------------------------------------------------------

def test_boucle_resout_la_cible_et_confirme():
    from couchdive.agent.loop import Agent
    from couchdive.ui.null_bridge import NullBridge

    class M:
        def __init__(self):
            self.n = 0

        def complete(self, msgs, response_format=None):
            self.n += 1
            if self.n == 1:   # clic par coordonnées près du bouton « Envoyer » (norm1000)
                return json.dumps({"thought": "envoyer", "action": {
                    "type": "click", "x": 340 / 2560 * 1000, "y": 118 / 1440 * 1000,
                    "target": "bouton Envoyer"}}), 0.1
            return '{"none": true}', 0.1         # zoom : rien trouvé, on garde le point

    class Cap:
        def grab(self):
            return Snapshot([_frame()])

        def reference(self, before, size=96):
            return 0

        def settle(self, before, ref, params, stop_event=None):
            from couchdive.perception.settle import SettleResult

            return SettleResult()

    class Ex:
        def __init__(self):
            self.pos = []

        def execute(self, a, snap, els, pos=None):
            self.pos.append(pos)

    class Sp:
        def say(self, t):
            pass

    class Met:
        def __init__(self):
            self.rows = []

        def log(self, **row):
            self.rows.append(row)

    class Uia:
        def snapshot(self):
            return ELS

    inputs = queue.Queue()
    cfg = Config()
    cfg.safety.confirm_keywords = ["envoyer"]
    cfg.agent.max_steps = 1
    ex, met = Ex(), Met()
    agent = Agent(cfg, M(), Cap(), Uia(), ex,
                  SafetyGate(cfg.safety.confirm_keywords, [], []), NullBridge(), Sp(), met,
                  inputs, threading.Event(), None)
    asked = []
    agent.ask_confirmation = lambda what: asked.append(what) or True
    agent.run_task("envoie le message")
    assert asked == ["clic sur « Envoyer »"]
    assert ex.pos == [(340, 115)]               # aimanté au centre du bouton
    assert met.rows[-1]["target_source"] == "modele+uia"
    assert met.rows[-1]["decision"] == "confirm"


# --- calibrage avec un modèle simulé -------------------------------------------------

class SimModel:
    """Répond la position vraie décalée de `bias` px d'écran ; `swap` : pour ces
    cibles, répond la position d'une autre (réponse dupliquée), sauf si on le lui
    signale ; `missing` : cibles « introuvables »."""

    def __init__(self, targets, w, h, bias=(0, 0), mode="norm1000", swap=None,
                 missing=()):
        self.by_desc = {t.description: t for t in targets}
        self.w, self.h, self.bias, self.mode = w, h, bias, mode
        self.swap, self.missing = swap or {}, set(missing)

    def complete(self, msgs):
        text = msgs[1]["content"][0]["text"]
        iw, ih = map(int, re.search(r"Image : (\d+)x(\d+)", text).groups())
        if "agrandissement" in text:
            return '{"none": true}', 0.05
        desc = text.split("Élément à trouver : ", 1)[1].strip()
        t = self.by_desc[desc]
        if t.name in self.missing:
            return '{"none": true}', 0.05
        if t.name in self.swap and "Attention" not in text:
            t = next(x for x in self.by_desc.values() if x.name == self.swap[t.name])
        x, y = t.cx + self.bias[0], t.cy + self.bias[1]
        if self.mode == "norm1000":
            return json.dumps({"x": x / self.w * 1000, "y": y / self.h * 1000}), 0.05
        return json.dumps({"x": x * iw / self.w, "y": y * ih / self.h}), 0.05


def _run(sim_kwargs=None, n=15, zoom=False, **run_kw):
    img, targets = make_test_pattern(2560, 1440, n=n)
    sim = SimModel(targets, 2560, 1440, **(sim_kwargs or {}))
    res = run(sim, img, targets, Config(), zoom=zoom, log=lambda *_: None, **run_kw)
    return targets, res


def test_mire_a_des_icones_et_des_petits_elements():
    img, targets = make_test_pattern(2560, 1440, n=15)
    assert img.size == (2560, 1440) and len(targets) == 15
    kinds = {t.kind for t in targets}
    assert kinds == {"texte", "petit texte", "icône", "petite icône"}
    assert len({t.description for t in targets}) == 15          # cibles sans ambiguïté
    for t in targets:
        assert t.box[0] <= t.cx < t.box[2] and t.box[1] <= t.cy < t.box[3]


def test_police_avec_accents():
    from couchdive.calibrate import _font, strip_accents

    font, accents = _font(20)
    if accents:   # une vraie police : « é » n'est pas un carré vide
        assert font.getmask("é").getbbox() != font.getmask("\uffff").getbbox()
    assert strip_accents("Réglages Précédent") == "Reglages Precedent"


def test_calibrage_parfait():
    _, res = _run(zoom=True)
    s = summarize(res)
    assert s["dans_la_cible"] == 15 and s["mediane"] <= 2 and s["aberrations"] == 0
    tips = verdict(s, summarize(res, "pred_other"), "norm1000")
    assert any("Chaîne de coordonnées juste" in v for v in tips)


def test_calibrage_detecte_un_biais():
    _, res = _run({"bias": (0, 40)})
    s = summarize(res)
    assert abs(s["biais_dy"] - 40) <= 2
    assert any("Biais médian" in v for v in verdict(s, summarize(res, "pred_other"), "norm1000"))


def test_une_aberration_ne_fait_pas_conclure_a_un_biais():
    """Cas réel du 17/12 : 1 cible confondue avec une autre à ~1000 px, 1 introuvable."""
    img, targets = make_test_pattern(2560, 1440, n=15)
    sim = SimModel(targets, 2560, 1440, missing={targets[5].name})
    res = run(sim, img, targets, Config(), zoom=False, log=lambda *_: None)
    # aberration simulée : on remplace la prédiction d'une cible par celle d'une autre
    res[-1].pred = res[0].pred
    s = summarize(res)
    assert s["aberrations"] == 1 and s["trouves"] == 14
    tips = verdict(s, summarize(res, "pred_other"), "norm1000")
    assert not any("Biais" in v for v in tips)
    assert any("Chaîne de coordonnées juste" in v for v in tips)
    assert any("2 échec(s) ponctuel(s)" in v for v in tips)


def test_reponse_dupliquee_redemandee():
    img, targets = make_test_pattern(2560, 1440, n=15)
    a, b = targets[0].name, targets[3].name
    sim = SimModel(targets, 2560, 1440, swap={b: a})
    res = run(sim, img, targets, Config(), zoom=False, log=lambda *_: None)
    r = next(r for r in res if r.target.name == b)
    from couchdive.calibrate import error_px

    assert r.retried and error_px(r.pred, r.target) <= 2
    assert summarize(res)["dans_la_cible"] == 15


def test_doublons_signales():
    from couchdive.calibrate import Result, Target, duplicates

    t1 = Target("A", "a", 0, 0, (0, 0, 1, 1))
    t2 = Target("B", "b", 5, 5, (0, 0, 1, 1))
    res = [Result(t1, (267, 84), None, None, None, 0), Result(t2, (267, 84), None, None, None, 0)]
    assert duplicates(res) == [("A", "B")]


def test_calibrage_detecte_le_mauvais_coord_mode():
    _, res = _run({"mode": "pixel"})
    tips = verdict(summarize(res), summarize(res, "pred_other"), "norm1000")
    assert any("coord_mode: pixel" in v for v in tips)


def test_comparaison_de_modeles():
    from couchdive.calibrate import ModelSpec, comparison_table, parse_model_spec

    sp = parse_model_spec("http://127.0.0.1:8081/v1,pixel")
    assert (sp.coord_mode, sp.align) == ("pixel", 28)
    assert parse_model_spec("http://x/v1").coord_mode == "norm1000"
    assert parse_model_spec("http://x/v1,norm1000,16").align == 16
    with pytest.raises(ValueError):
        parse_model_spec("http://x/v1,pouces")

    _, good = _run()
    _, ui_tars = _run({"mode": "pixel"}, coord_mode="pixel", align=28)
    a = ModelSpec("u1", label="GUI-Owl", results=good)
    b = ModelSpec("u2", "pixel", 28, label="UI-TARS", results=ui_tars)
    c = ModelSpec("u3", label="absent")
    table = comparison_table([a, b, c])
    assert "GUI-Owl" in table and "UI-TARS" in table and "non mesuré" in table
    assert "15/15" in table


def test_boucle_redemande_un_clic_duplique():
    from couchdive.agent.loop import Agent
    from couchdive.ui.null_bridge import NullBridge

    replies = iter([
        {"type": "click", "x": 100, "y": 100, "target": "bouton Fichier"},
        {"type": "click", "x": 100, "y": 100, "target": "bouton Édition"},   # dupliqué
        {"type": "click", "x": 300, "y": 100, "target": "bouton Édition"},
        {"type": "done", "summary": "ok"},
    ])
    seen = []

    class M:
        def complete(self, msgs, response_format=None):
            seen.append(msgs[1]["content"][0]["text"])
            return json.dumps({"action": next(replies)}), 0.01

    class Cap:
        def grab(self):
            return Snapshot([_frame()])

        def reference(self, before, size=96):
            return 0

        def settle(self, before, ref, params, stop_event=None):
            from couchdive.perception.settle import SettleResult

            return SettleResult()

    class Ex:
        def __init__(self):
            self.done = []

        def execute(self, a, snap, els, pos=None):
            self.done.append(a.x)

    class Quiet:
        def say(self, t):
            pass

        def log(self, **row):
            pass

        def check(self, step, elements, hit=None):
            return Decision.ALLOW, ""

    ex, q = Ex(), Quiet()
    agent = Agent(Config(), M(), Cap(), None, ex, q, NullBridge(), q, q, queue.Queue(),
                  threading.Event(), None)
    assert agent.run_task("ouvre Fichier puis Édition") == "ok"
    assert ex.done == [100, 300]                    # le doublon n'a pas été cliqué
    assert "mêmes coordonnées" in seen[2]
