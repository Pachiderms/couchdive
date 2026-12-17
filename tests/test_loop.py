"""Boucle de l'agent avec des composants simulés (aucun matériel, aucun modèle)."""

import json
import queue
import threading

from couchdive.agent.loop import MAX_PARSE_RETRIES, Agent
from couchdive.config import Config
from couchdive.control.safety import Decision
from couchdive.ui.null_bridge import NullBridge


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def complete(self, messages, response_format=None):
        self.calls += 1
        reply = self.replies[min(self.calls - 1, len(self.replies) - 1)]
        return reply, 0.01


class FakeCapture:
    def grab(self):
        from PIL import Image

        from couchdive.perception.screen import Frame, Snapshot

        return Snapshot([Frame(Image.new("RGB", (64, 36)), 2560, 1440, 0.0)])

    def reference(self, before, size=96):
        return 0

    def settle(self, before, ref, params, stop_event=None):
        from couchdive.perception.settle import SettleResult

        return SettleResult()


class FakeExecutor:
    def __init__(self):
        self.done = []

    def target(self, action, frame, elements):
        return None

    def execute(self, action, frame, elements, pos=None):
        self.done.append(action.type)


class AllowAll:
    def check(self, step, elements, hit=None):
        return Decision.ALLOW, ""


class FakeSpeaker:
    def __init__(self):
        self.said = []

    def say(self, text):
        self.said.append(text)


class FakeMetrics:
    def log(self, **row):
        pass


def make_agent(replies):
    model, speaker, executor = FakeModel(replies), FakeSpeaker(), FakeExecutor()
    agent = Agent(cfg=Config(), model=model, capture=FakeCapture(), uia=None,
                  executor=executor, safety=AllowAll(), overlay=NullBridge(),
                  speaker=speaker, metrics=FakeMetrics(), user_inputs=queue.Queue(),
                  stop_event=threading.Event(), speech_started=None)
    return agent, model, speaker, executor


def j(action, thought=""):
    return json.dumps({"thought": thought, "action": action})


def test_say_repond_une_seule_fois_et_termine():
    agent, model, speaker, _ = make_agent([j({"type": "say", "text": "Je vois un terminal."})])
    assert agent.run_task("Bonjour, que vois-tu ?") == "Je vois un terminal."
    assert model.calls == 1
    assert speaker.said == ["Je vois un terminal."]


def test_done_termine():
    agent, model, speaker, _ = make_agent([j({"type": "done", "summary": "Fini."})])
    assert agent.run_task("la suite") == "Fini."
    assert model.calls == 1


def test_texte_libre_reessaie_puis_le_dit_une_fois():
    agent, model, speaker, _ = make_agent(["Bonjour ! Je vois un éditeur de code."])
    out = agent.run_task("Bonjour")
    assert model.calls == MAX_PARSE_RETRIES + 1
    assert out == "Bonjour ! Je vois un éditeur de code."
    assert speaker.said == [out]


def test_json_casse_se_termine_avec_message_clair():
    agent, model, speaker, _ = make_agent(['{"action": {"type": "fly"}}'])
    out = agent.run_task("fais la tâche")
    assert model.calls == MAX_PARSE_RETRIES + 1
    assert "pas compris" in out


def test_reessai_reussi_apres_une_reponse_invalide():
    agent, model, speaker, _ = make_agent(["blabla", j({"type": "say", "text": "OK"})])
    assert agent.run_task("fais la tâche") == "OK"
    assert model.calls == 2


def test_action_repetee_arrete_la_tache():
    agent, model, speaker, executor = make_agent([j({"type": "scroll", "dy": -3})])
    out = agent.run_task("fais la tâche")
    assert "tourne en rond" in out
    assert model.calls == 3 and executor.done == ["scroll", "scroll"]


def test_plafond_d_etapes():
    actions = [j({"type": "scroll", "dy": d}) for d in range(1, 100)]
    agent, model, speaker, _ = make_agent(actions)
    out = agent.run_task("fais la tâche")
    assert model.calls == Config().agent.max_steps
    assert "maximum" in out
