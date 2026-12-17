"""Plusieurs écrans simulés : choix des écrans, coordonnées, invite du modèle."""

import pytest
from PIL import Image

from couchdive.agent.actions import parse_step
from couchdive.agent.prompts import build_messages
from couchdive.config import Config, PerceptionCfg
from couchdive.control.coords import model_to_desktop
from couchdive.perception.monitors import (
    Monitor,
    describe_layout,
    monitor_at,
    nearest_monitor,
    order_monitors,
    parse_monitor_spec,
    relative_position,
    select_monitors,
    to_local_logical,
    virtual_bounds,
)
from couchdive.perception.screen import Frame, Snapshot, find_dxcam_output, screen_change

# Disposition de la personne : principal 2560x1440 ; second écran 1080p placé à
# gauche (coordonnées négatives) ; un troisième au-dessus, à 150 %.
PRINCIPAL = Monitor(0, r"\\.\DISPLAY1", 0, 0, 2560, 1440, 1.0, True)
GAUCHE = Monitor(0, r"\\.\DISPLAY2", -1920, 360, 1920, 1080, 1.0)
DESSUS = Monitor(0, r"\\.\DISPLAY3", 320, -1800, 1920, 1800, 1.5)
ECRANS = order_monitors([GAUCHE, DESSUS, PRINCIPAL])


def by_dev(n):
    return next(m for m in ECRANS if m.device.endswith(str(n)))


def snap_of(monitors, active, width=1024):
    frames = []
    for m in monitors:
        h = round(m.height * width / m.width)
        frames.append(Frame(Image.new("RGB", (width, h)), m.width, m.height, 0.0, m))
    return Snapshot(frames, active, ECRANS)


def test_ordre_principal_puis_gauche_a_droite():
    assert [m.device[-1] for m in ECRANS] == ["1", "2", "3"]
    assert [m.index for m in ECRANS] == [1, 2, 3]
    assert ECRANS[0].primary


@pytest.mark.parametrize("spec, attendu", [
    (None, "active"), ("active", "active"), ("ALL", "all"), ("primary", "primary"),
    (2, [2]), ("2", [2]), ("1, 3", [1, 3]), ([2, 1], [2, 1]),
])
def test_parse_spec(spec, attendu):
    assert parse_monitor_spec(spec) == attendu


@pytest.mark.parametrize("spec", ["gauche", [], True, 1.5])
def test_parse_spec_invalide(spec):
    with pytest.raises(ValueError):
        parse_monitor_spec(spec)


def test_config_refuse_un_reglage_invalide():
    with pytest.raises(ValueError):
        PerceptionCfg(monitors="gauche")
    assert Config().perception.monitors == "active"


def test_selection():
    g = by_dev(2).index
    assert select_monitors("active", ECRANS, g) == [by_dev(2)]
    assert select_monitors("primary", ECRANS, g) == [ECRANS[0]]
    # all : l'écran actif en premier, puis les autres dans l'ordre
    assert [m.index for m in select_monitors("all", ECRANS, g)] == [g, 1, 3]
    assert [m.index for m in select_monitors("all", ECRANS, g, max_screens=2)] == [g, 1]
    assert [m.index for m in select_monitors([3, 1], ECRANS, 1)] == [1, 3]
    # actif inconnu : repli sur le principal
    assert select_monitors("active", ECRANS, None) == [ECRANS[0]]
    with pytest.raises(ValueError):
        select_monitors([9], ECRANS, 1)


def test_point_dans_quel_ecran():
    assert monitor_at(-1, 500, ECRANS) == by_dev(2)
    assert monitor_at(0, 0, ECRANS) == ECRANS[0]
    assert monitor_at(400, -1, ECRANS) == by_dev(3)
    assert monitor_at(-1, 0, ECRANS) is None          # trou au-dessus de l'écran gauche
    assert nearest_monitor(-1, 0, ECRANS) in (by_dev(2), ECRANS[0])
    assert virtual_bounds(ECRANS) == (-1920, -1800, 2560, 1440)


def test_positions_relatives():
    p = ECRANS[0]
    assert relative_position(by_dev(2), p) == "à gauche de l'écran 1"
    assert relative_position(by_dev(3), p) == "au-dessus de l'écran 1"
    txt = describe_layout([by_dev(2), p], by_dev(2))
    assert "Écran 2 (actif, à gauche de l'écran 1)" in txt
    assert "Écran 1 (principal)" in txt


def test_coordonnees_ecran_a_gauche_negatives():
    g = by_dev(2)
    # centre de l'écran de gauche, en norm1000
    assert model_to_desktop(500, 500, "norm1000", 1024, 576, 1920, 1080,
                            g.left, g.top) == (-1920 + 960, 360 + 540)
    # coin haut gauche
    assert model_to_desktop(0, 0, "norm1000", 1024, 576, 1920, 1080,
                            g.left, g.top) == (-1920, 360)


def test_coordonnees_ecran_au_dessus_en_pixels():
    d = by_dev(3)
    snap = snap_of([d], d.index, width=1024)
    f = snap.frames[0]
    assert (f.img_w, f.img_h) == (1024, 960)
    x, y = f.to_desktop(512, 480, "pixel")
    assert (x, y) == (320 + 960, -1800 + 900)
    assert monitor_at(x, y, ECRANS) == d


def test_action_choisit_son_ecran():
    snap = snap_of([by_dev(2), ECRANS[0]], by_dev(2).index)
    step = parse_step('{"action":{"type":"click","x":500,"y":500,"screen":1}}')
    f = snap.frame_for(step.action.screen)
    assert f.monitor == ECRANS[0]
    assert f.to_desktop(500, 500, "norm1000") == (1280, 720)
    # sans screen : première capture (écran actif)
    assert snap.frame_for(None).monitor == by_dev(2)
    with pytest.raises(ValueError):
        snap.frame_for(3)


def test_invite_plusieurs_ecrans():
    snap = snap_of([by_dev(2), ECRANS[0]], by_dev(2).index)
    msgs = build_messages("ouvre la calculatrice", [], snap, [], "norm1000", 6)
    content = msgs[1]["content"]
    images = [c for c in content if c["type"] == "image_url"]
    labels = [c["text"] for c in content if c["type"] == "text"][1:]
    assert len(images) == 2
    assert labels == ["Écran 2 : 1024x576 px", "Écran 1 : 1024x576 px"]
    assert '"screen": N' in msgs[0]["content"]
    assert "à gauche de l'écran 1" in content[0]["text"]


def test_invite_un_seul_ecran_sur_plusieurs():
    snap = snap_of([ECRANS[0]], 1, width=1280)
    msgs = build_messages("x", [], snap, [], "norm1000", 6)
    assert '"screen"' not in msgs[0]["content"]
    assert "écran 1 sur 3 écrans" in msgs[1]["content"][0]["text"]
    assert sum(c["type"] == "image_url" for c in msgs[1]["content"]) == 1


def test_changement_d_ecran_detecte_sur_un_seul_ecran():
    import numpy as np

    a = [np.zeros((4, 4)), np.zeros((4, 4))]
    b = [np.zeros((4, 4)), np.full((4, 4), 10.0)]
    assert screen_change(a, a) == 0
    assert screen_change(a, b) == 10.0


def test_overlay_local_logique():
    # écran de gauche à 100 % : x = -1920 est le bord gauche du calque
    assert to_local_logical(-1920, 360, -1920, 360, 1.0) == (0, 0)
    # écran du dessus à 150 %
    assert to_local_logical(320 + 960, -1800 + 900, 320, -1800, 1.5) == (640, 600)


def test_sortie_dxcam_retrouvee_par_nom():
    class Out:
        def __init__(self, name):
            self.devicename = name

    outputs = [[Out("\\\\.\\DISPLAY1"), Out("\\\\.\\DISPLAY2\x00")]]
    assert find_dxcam_output(outputs, "\\\\.\\display2") == (0, 1)
    assert find_dxcam_output(outputs, "\\\\.\\DISPLAY9") is None


def test_capture_avec_dxcam_simule(monkeypatch):
    """ScreenCapture choisit la bonne sortie dxcam pour chaque écran (dxcam simulé)."""
    import sys
    import types

    import numpy as np

    import couchdive.perception.monitors as mons

    class Out:
        def __init__(self, name):
            self.devicename = name

    class Cam:
        def __init__(self, w, h):
            self.w, self.h = w, h

        def grab(self):
            return np.zeros((self.h, self.w, 3), dtype=np.uint8)

    created = []
    # Ordre DXGI volontairement différent de l'ordre CouchDive
    outs = [[Out(r"\\.\DISPLAY2"), Out(r"\\.\DISPLAY1")]]
    sizes = {(0, 0): (1920, 1080), (0, 1): (2560, 1440)}

    def create(device_idx, output_idx, output_color):
        created.append((device_idx, output_idx))
        return Cam(*sizes[(device_idx, output_idx)])

    fake = types.ModuleType("dxcam")
    fake.create = create
    setattr(fake, "__factory", types.SimpleNamespace(outputs=outs))
    monkeypatch.setitem(sys.modules, "dxcam", fake)
    two = order_monitors([PRINCIPAL, GAUCHE])
    monkeypatch.setattr(mons, "list_monitors", lambda: two)
    monkeypatch.setattr(mons, "active_monitor", lambda ms: ms[1])   # écran de gauche

    from couchdive.perception.screen import ScreenCapture

    cap = ScreenCapture("all", max_width=1280, multi_max_width=1024)
    snap = cap.grab()
    assert [f.monitor.index for f in snap.frames] == [2, 1]
    assert created == [(0, 0), (0, 1)]
    assert [(f.img_w, f.img_h, f.screen_w) for f in snap.frames] == [
        (1024, 576, 1920), (1024, 576, 2560)]
    assert snap.frames[0].to_desktop(0, 0, "norm1000") == (-1920, 360)
    from couchdive.perception.settle import SettleParams

    ref = cap.reference(snap)
    assert ref.shape == (2, 2, 96, 96)      # 2 miniatures x 2 écrans
    res = cap.settle(snap, ref, SettleParams(min_s=0, max_s=0.3, change_wait_s=0, poll_s=0.01))
    assert res.settled and res.changed_frac == 0 and not res.changed

    one = ScreenCapture("active", max_width=1280).grab()
    assert len(one.frames) == 1 and one.frames[0].img_w == 1280


def test_cible_executor_sur_ecran_secondaire():
    from couchdive.agent.actions import Click
    from couchdive.control.executor import Executor
    from couchdive.perception.uia import UIElement

    ex = Executor.__new__(Executor)        # sans pynput
    ex.coord_mode = "norm1000"
    snap = snap_of([by_dev(2), ECRANS[0]], by_dev(2).index)
    assert ex.target(Click(type="click", x=1000, y=0), snap, []) == (-1, 360)
    assert ex.target(Click(type="click", x=0, y=0, screen=1), snap, []) == (0, 0)
    el = [UIElement(0, "OK", "Button", -100, 400)]
    assert ex.target(Click(type="click", element_id=0), snap, el) == (-100, 400)
