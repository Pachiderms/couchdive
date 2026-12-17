"""Boucle principale de l'agent : percevoir -> décider -> vérifier -> agir -> attendre.

Points clés :
- Une capture par écran envoyé (un seul par défaut : l'écran actif) ; l'historique
  est gardé en texte (économise la VRAM).
- Une nouvelle phrase de l'utilisateur pendant une tâche la corrige ou l'arrête.
- Toute action sensible passe par une confirmation explicite.
"""

from __future__ import annotations

import queue
import threading
import time
import uuid

from couchdive.agent.actions import Done, ParseError, Point, Say, Step, parse_step
from couchdive.agent.prompts import build_messages
from couchdive.config import Config
from couchdive.control.safety import Decision

STOP_WORDS = ("stop", "arrête", "arrete", "annule", "stoppe")
YES_WORDS = ("oui", "vas-y", "vas y", "ok", "confirme", "d'accord", "yes")
MAX_PARSE_RETRIES = 2     # réponses illisibles tolérées d'affilée avant d'abandonner
MAX_REPEATS = 3           # même action renvoyée N fois d'affilée : l'agent tourne en rond


class Agent:
    def __init__(self, cfg: Config, model, capture, uia, executor, safety,
                 overlay, speaker, metrics, user_inputs: queue.Queue,
                 stop_event: threading.Event, speech_started: threading.Event | None):
        self.cfg = cfg
        self.model, self.capture, self.uia = model, capture, uia
        self.executor, self.safety = executor, safety
        self.overlay, self.speaker, self.metrics = overlay, speaker, metrics
        self.user_inputs = user_inputs
        self.stop_event = stop_event
        self.speech_started = speech_started

    # --- interactions utilisateur ----------------------------------------------
    def _poll_user(self) -> str | None:
        try:
            return self.user_inputs.get_nowait()
        except queue.Empty:
            return None

    def ask_confirmation(self, what: str) -> bool:
        self.speaker.say(f"Je m'apprête à faire : {what}. Je confirme ?")
        self.overlay.set_status.emit(f"Confirmation demandée : {what}  (dis « oui »)")
        deadline = time.perf_counter() + self.cfg.safety.confirm_timeout_s
        while time.perf_counter() < deadline:
            if self.stop_event.is_set():
                return False
            try:
                answer = self.user_inputs.get(timeout=0.2)
            except queue.Empty:
                continue
            return any(w in answer.lower() for w in YES_WORDS)
        return False

    def _complete(self, messages) -> tuple[str, float] | None:
        """Appel au modèle dans un thread : l'arrêt d'urgence n'attend pas la réponse.

        Renvoie None si l'arrêt a été demandé pendant l'appel.
        """
        box: dict = {}

        def call() -> None:
            try:
                box["out"] = self.model.complete(messages)
            except BaseException as e:      # remonté dans le thread de l'agent
                box["err"] = e

        th = threading.Thread(target=call, daemon=True, name="ModelCall")
        th.start()
        while th.is_alive():
            if self.stop_event.wait(0.05):
                return None
        if "err" in box:
            raise box["err"]
        return box["out"]

    # --- boucle -----------------------------------------------------------------
    def run_task(self, goal: str) -> str:
        from couchdive.utils.metrics import Timer

        task_id = uuid.uuid4().hex[:8]
        history: list[str] = []
        parse_failures = 0
        last_action, repeats = "", 0
        self.overlay.set_status.emit(f"Tâche : {goal}")

        for i in range(self.cfg.agent.max_steps):
            # 1. Interruptions : arrêt d'urgence, ou nouvelle consigne vocale
            if self.stop_event.is_set():
                return self._finish("Arrêté.")
            if self.speech_started is not None and self.speech_started.is_set():
                self.overlay.set_status.emit("Je t'écoute…")
            new = self._poll_user()
            if new:
                if any(w in new.lower() for w in STOP_WORDS):
                    return self._finish("D'accord, j'arrête.")
                goal = f"{goal}\nConsigne ajoutée par l'utilisateur : {new}"
                history.append(f"(l'utilisateur a précisé : {new})")

            t = Timer()
            # 2. Percevoir
            snap = self.capture.grab()
            capture_s = t.lap()
            elements = self.uia.snapshot() if self.uia else []
            uia_s = t.lap()

            # 3. Décider
            messages = build_messages(goal, history, snap, elements,
                                      self.cfg.model.coord_mode, self.cfg.agent.history_steps,
                                      self.cfg.perception.jpeg_quality)
            out = self._complete(messages)
            if out is None:
                return self._finish("Arrêté.")
            raw, model_s = out
            t.lap()
            try:
                step: Step = parse_step(raw)
            except ParseError as e:
                parse_failures += 1
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="parse_error", ok=False)
                if parse_failures > MAX_PARSE_RETRIES:
                    return self._finish(self._unparsed_reply(raw))
                history.append(f"{i}: réponse invalide ({e}). Réponds UNIQUEMENT avec le JSON "
                               "demandé ; pour parler à l'utilisateur, utilise l'action say.")
                continue
            parse_failures = 0

            a = step.action
            self.overlay.set_status.emit(step.thought[:110] or a.type)

            # 4. Réponses sans effet sur la machine : elles terminent la tâche
            #    (réponse, question ou information pour l'utilisateur, qui répondra
            #    par une nouvelle consigne).
            if isinstance(a, Done):
                return self._finish(a.summary or "C'est fait.")
            if isinstance(a, Say):
                return self._finish(a.text)

            # Même action renvoyée plusieurs fois d'affilée : on arrête de tourner en rond.
            key = a.model_dump_json(exclude_none=True)
            repeats = repeats + 1 if key == last_action else 1
            last_action = key
            if repeats >= MAX_REPEATS:
                return self._finish("Je tourne en rond : j'arrête cette tâche. "
                                    "Peux-tu reformuler ou préciser ?")

            if self.stop_event.is_set():
                return self._finish("Arrêté.")

            # 5. Garde-fous
            decision, reason = self.safety.check(step, elements)
            if decision == Decision.BLOCK:
                history.append(f"{i}: action bloquée ({reason}).")
                self.speaker.say(f"Action bloquée : {reason}.")
                return self._finish("Tâche interrompue par sécurité.")
            if decision == Decision.CONFIRM and not self.ask_confirmation(reason):
                if self.stop_event.is_set():
                    return self._finish("Arrêté.")
                history.append(f"{i}: l'utilisateur a refusé : {reason}.")
                self.speaker.say("D'accord, je ne le fais pas.")
                continue

            # 6. Montrer puis agir
            try:
                pos = self.executor.target(a, snap, elements)
            except ValueError as e:      # écran absent des captures
                history.append(f"{i}: cible invalide ({e}).")
                continue
            if pos:
                label = a.label if isinstance(a, Point) else a.type
                self.overlay.show_target.emit(pos[0], pos[1], label)
            if self.stop_event.is_set():
                return self._finish("Arrêté.")
            ok = True
            t.lap()   # ne pas compter le temps de confirmation dans exec_s
            try:
                self.executor.execute(a, snap, elements)
            except Exception as e:
                ok = False
                history.append(f"{i}: échec de l'action ({e}).")
            exec_s = t.lap()

            # 7. Attendre que l'écran se stabilise (la vérification se fait à l'étape suivante)
            self.capture.wait_until_settled(snap, self.cfg.agent.settle_timeout_s,
                                            stop_event=self.stop_event)
            settle_s = t.lap()

            if ok:
                history.append(f"{i}: {step.thought[:80]} -> {a.model_dump_json(exclude_none=True)}")
            self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                             model_s=round(model_s, 3), exec_s=exec_s, settle_s=settle_s,
                             total_s=round(capture_s + uia_s + model_s + exec_s + settle_s, 3),
                             action=a.type, decision=decision.value, ok=ok,
                             screens=len(snap.frames))

        return self._finish("J'ai atteint le nombre maximum d'étapes sans finir.")

    @staticmethod
    def _unparsed_reply(raw: str) -> str:
        """Message de fin quand le modèle ne renvoie pas de JSON valide."""
        text = (raw or "").strip()
        if text and "{" not in text:
            # Le modèle a répondu en langage naturel : on le lui laisse dire, une fois.
            return text[:400]
        return "Je n'ai pas compris la réponse du modèle. Peux-tu reformuler ?"

    def _finish(self, message: str) -> str:
        self.speaker.say(message)
        self.overlay.clear.emit()
        self.overlay.set_status.emit(f"Prêt — {message}")
        return message
