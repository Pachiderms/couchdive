import queue
import threading
import time

from couchdive.agent.loop import Agent
from couchdive.config import Config
from couchdive.control.stop import DoubleTap, KillSwitch, Shutdown


def test_double_tap_dans_la_fenetre():
    d = DoubleTap(window_s=0.4)
    assert d.press(10.0) is False
    assert d.press(10.3) is True
    # après un déclenchement, il faut de nouveau deux appuis
    assert d.press(10.5) is False


def test_double_tap_trop_lent_et_rebond():
    d = DoubleTap(window_s=0.4, debounce_s=0.05)
    assert d.press(1.0) is False
    assert d.press(1.6) is False          # trop lent : devient le premier appui
    assert d.press(1.62) is False         # rebond ignoré
    assert d.press(1.9) is True


def test_shutdown_arret_propre_puis_force():
    stop = threading.Event()
    exits, calls = [], []
    s = Shutdown(stop, grace_s=0.1, exit_fn=exits.append)
    s.on_stop(lambda: calls.append("release"))
    s.on_stop(lambda: 1 / 0)              # un rappel qui plante ne bloque pas l'arrêt
    s.trigger("test")
    assert stop.is_set() and calls == ["release"]
    assert exits == []
    time.sleep(0.3)
    assert exits == [1]                   # arrêt forcé après le délai


def test_shutdown_seconde_demande_immediate():
    exits = []
    s = Shutdown(threading.Event(), grace_s=60, exit_fn=exits.append)
    s.trigger("premier")
    s.trigger("second")
    assert exits == [1]


def _run_killswitch(states, ignore=lambda: False):
    """Rejoue une suite d'états de la touche Échap (un état par scrutation)."""
    it = iter(states)
    fired = threading.Event()
    ks = KillSwitch(fired.set, ignore=ignore,
                    is_down=lambda: next(it, False), poll_s=0.005)
    ks.start()
    time.sleep(0.005 * (len(states) + 20))
    ks.stop()
    ks.join(1)
    return fired.is_set()


def test_killswitch_double_echap():
    # appui, relâché, appui : deux fronts montants en ~0,1 s
    states = [True] * 3 + [False] * 10 + [True] * 3 + [False] * 3
    assert _run_killswitch(states)


def test_killswitch_appui_long_ne_compte_qu_une_fois():
    assert not _run_killswitch([True] * 40)


def test_killswitch_ignore_les_frappes_de_l_agent():
    states = [True] * 3 + [False] * 10 + [True] * 3 + [False] * 3
    assert not _run_killswitch(states, ignore=lambda: True)


class _Slow:
    def complete(self, messages):
        time.sleep(5)
        return "{}", 5.0


def test_appel_modele_interrompu_par_l_arret():
    stop = threading.Event()
    agent = Agent(cfg=Config(), model=_Slow(), capture=None, uia=None, executor=None,
                  safety=None, overlay=None, speaker=None, metrics=None,
                  user_inputs=queue.Queue(), stop_event=stop, speech_started=None)
    threading.Timer(0.1, stop.set).start()
    t0 = time.perf_counter()
    assert agent._complete([]) is None
    assert time.perf_counter() - t0 < 1.0
