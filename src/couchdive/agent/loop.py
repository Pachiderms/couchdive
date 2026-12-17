"""Boucle principale de l'agent : percevoir -> décider -> vérifier -> agir -> attendre.

Points clés :
- Une capture par écran envoyé (un seul par défaut : l'écran actif) ; l'historique
  est gardé en texte (économise la VRAM).
- Une nouvelle phrase de l'utilisateur pendant une tâche la corrige ou l'arrête.
- Toute action sensible passe par une confirmation explicite.
- Après chaque action : attente que l'écran réagisse puis se stabilise
  (`perception/settle.py`), et le résultat observé va dans l'historique.
"""

from __future__ import annotations

import queue
import re
import threading
import time
import unicodedata
import uuid

from dataclasses import dataclass

from couchdive.agent.actions import (
    Click, DoubleClick, Done, Hotkey, MediaAction, OpenFolder, ParseError, Point, Say, Step,
    WindowAction,
    parse_step,
)
from couchdive.agent.intent import (
    acts_on_machine, answer_kind, classify, is_correction, is_noise, response_format,
    wants_to_open,
)
from couchdive.agent.grounding import (
    element_under,
    refine_with_zoom,
    screen_to_image,
    snap_to_element,
)
from couchdive.agent.prompts import build_messages
from couchdive.config import Config
from couchdive.control.coords import model_to_screen
from couchdive.control.safety import Decision
from couchdive.perception.settle import SettleParams, SettleResult, describe

STOP_WORDS = ("stop", "arrête", "arrete", "annule", "stoppe")
MAX_PARSE_RETRIES = 2     # réponses illisibles tolérées d'affilée avant d'abandonner
MAX_REPEATS = 3           # même action renvoyée N fois d'affilée : l'agent tourne en rond
MAX_DUP_RETRIES = 1       # clic aux mêmes coordonnées pour une autre cible : réessais
MAX_TOGGLE_RETRIES = 1    # même clic juste après un changement visible : redemandes
MAX_NOEFFECT_RETRIES = 1  # même clic juste après un clic sans effet : redemandes
MAX_UNPROVEN_DONE = 1     # ordre déclaré « déjà fait » sans aucune action : redemandes
MAX_MISMATCH_RETRIES = 2  # point qui tombe sur un autre élément que la cible annoncée
MAX_CONTRADICTIONS = 2    # réponse contredite par la liste des fenêtres : redemandes

# Applications citées dans une réponse -> processus attendu dans la liste des fenêtres
APP_PROCESSES = {
    "explorateur": "explorer.exe", "firefox": "firefox.exe", "chrome": "chrome.exe",
    "edge": "msedge.exe", "bloc-notes": "notepad.exe", "bloc notes": "notepad.exe",
    "word": "winword.exe", "excel": "excel.exe", "spotify": "spotify.exe",
    "paint": "mspaint.exe", "calculatrice": "calculatorapp.exe",
}
OPEN_CLAIMS = ("deja ouvert", "est ouvert", "au premier plan", "deja affiche", "on se trouve",
               "on est dans", "est affiche", "deja lance")


def loop_message(history: list[str]) -> str:
    """Fin « je tourne en rond », avec le dernier blocage s'il y en a un (constaté le
    17/12 : trois fins de ce genre sans savoir pourquoi)."""
    msg = "Je tourne en rond : j'arrête cette tâche."
    for line in reversed(history[-3:]):
        for mark in ("non exécuté : ", "impossible : ", "échec de l'action (", "non accepté : "):
            if mark in line:
                why = line.split(mark, 1)[1].split(". ")[0].rstrip(".)")
                return f"{msg} Bloqué : {why[:120]}."
    return msg + " Peux-tu reformuler ou préciser ?"


def claims_absent_window(text: str, wins: list) -> str:
    """Raison si `text` dit qu'une application est ouverte alors que la liste des
    fenêtres n'en a aucune, sinon ""."""
    t = unicodedata.normalize("NFD", (text or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    if not any(c in t for c in OPEN_CLAIMS):
        return ""
    procs = {(getattr(w, "process", "") or "").lower() for w in wins}
    for name, proc in APP_PROCESSES.items():
        if re.search(rf"\b{re.escape(name)}", t) and proc not in procs:
            return (f"tu dis que « {name} » est ouvert, mais la liste des fenêtres n'a aucune "
                    f"fenêtre {proc}")
    return ""
# Raccourcis qui basculent un état (lecture/pause, son) : les refaire annule l'effet.
TOGGLE_KEYS = {"space", "k", "m", "media_play_pause", "media_volume_mute"}


def is_toggle_candidate(a) -> bool:
    """Action qui, répétée juste après avoir marché, annulerait son propre effet."""
    if isinstance(a, Click):
        return True
    if isinstance(a, Hotkey):
        return len(a.keys) == 1 and a.keys[0].lower() in TOGGLE_KEYS
    return False


def target_mismatch(target: str, hit) -> bool:
    """La cible annoncée par le modèle et l'élément sous le point n'ont aucun mot en
    commun (« dossier Téléchargements » / « Envoyer des commentaires »)."""
    name = getattr(hit, "name", "") if hit is not None else ""
    if not (target or "").strip() or not name.strip():
        return False

    def words(t: str) -> set[str]:
        t = unicodedata.normalize("NFD", t.lower())
        t = "".join(c for c in t if unicodedata.category(c) != "Mn")
        return {w for w in re.findall(r"[a-z0-9]+", t) if len(w) >= 4}

    a, b = words(target), words(name)
    if not a or not b:
        return False
    return not any(x.startswith(y[:5]) or y.startswith(x[:5]) for x in a for y in b)


@dataclass
class Target:
    pos: tuple[int, int] | None          # pixels physiques du bureau virtuel
    hit: object | None                   # élément UIA sous la cible (garde-fous)
    zoom_s: float = 0.0
    source: str = ""                     # uia, modele, zoom, modele+uia, zoom+uia


class Agent:
    def __init__(self, cfg: Config, model, capture, uia, executor, safety,
                 overlay, speaker, metrics, user_inputs: queue.Queue,
                 stop_event: threading.Event, speech_started: threading.Event | None,
                 windows=None, media=None, folders=None):
        self.cfg = cfg
        self.model, self.capture, self.uia = model, capture, uia
        self.executor, self.safety = executor, safety
        self.overlay, self.speaker, self.metrics = overlay, speaker, metrics
        self.user_inputs = user_inputs
        self.stop_event = stop_event
        self.speech_started = speech_started
        self.windows = windows            # control.windows.WindowManager (ou None)
        self.media = media                # perception.media.MediaReader (ou None)
        self.folders = folders            # control.folders.FolderOpener (ou None)
        self._task: dict = {}
        # Dernier échange, pour comprendre un « oui » après « Veux-tu que je le fasse ? »
        self._goal = ""
        self._last_goal = ""
        self._last_reply = ""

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
            # Mots entiers ; une réponse qui n'est ni oui ni non vaut refus.
            return answer_kind(answer) == "oui"
        return False

    def _complete(self, messages, response_format: dict | None = None
                  ) -> tuple[str, float] | None:
        """Appel au modèle dans un thread : l'arrêt d'urgence n'attend pas la réponse.

        Renvoie None si l'arrêt a été demandé pendant l'appel.
        """
        box: dict = {}

        def call() -> None:
            try:
                if response_format is not None:
                    box["out"] = self.model.complete(messages, response_format=response_format)
                else:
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
        self._task = {"task_id": task_id, "goal": goal[:200], "t0": time.perf_counter(),
                      "steps": 0, "actions": 0, "failed_actions": 0,
                      "closes": 0}
        history: list[str] = []
        parse_failures = 0
        last_action, repeats = "", 0
        last_click: tuple[int, int, str] | None = None   # x, y, cible du dernier clic
        dup_retries = 0
        intent_retries = 0
        toggle_retries = 0
        noeffect_retries = 0
        unproven_done = 0
        contradiction_retries = 0
        mismatch_retries = 0
        last_unchanged = ""          # dernière action exécutée sans aucun effet visible
        last_exec: tuple[str, bool] | None = None   # (action, écran changé) de la dernière exécution
        previous = ""
        if self._last_reply:
            previous = f"l'utilisateur a dit « {self._last_goal} », tu as répondu « {self._last_reply} »"
        self._goal = goal

        # Mot isolé hors consigne connue (« Allait. ») : transcription ratée probable ;
        # ni tâche, ni réponse inventée par le modèle.
        if is_noise(goal):
            self._goal = self._last_goal      # garde l'échange précédent pour un « oui »
            return self._finish("Je n'ai pas compris. Peux-tu répéter ?", "incompris",
                                keep_last=True)
        asked = self._last_reply.rstrip().endswith("?")
        if asked and answer_kind(goal) == "non" and not is_correction(goal):
            return self._finish("D'accord, je ne fais rien.", "say")
        corrected = False
        if self._last_goal and self._last_reply and is_correction(goal):
            # « Non, on ne se trouve pas dans les téléchargements » : la réponse d'avant
            # était fausse ; on reprend la demande d'avant en le disant au modèle.
            goal = (f"{self._last_goal}\n(Tu as répondu « {self._last_reply} », mais "
                    f"l'utilisateur te corrige : « {goal} ». Ta réponse était fausse : vérifie "
                    "avec l'état lu par Windows et la liste des éléments, puis fais la demande.)")
            previous = ""
            corrected = True

        # Répondre ou agir ? Pré-filtre sans modèle pour les cas évidents.
        verdict, why = (classify(goal) if self.cfg.agent.intent_prefilter
                        else ("incertain", "pré-filtre désactivé"))
        if asked and answer_kind(goal) == "oui" and len(goal.split()) <= 4:
            # « oui » à une proposition : on reprend la demande précédente.
            goal = (f"{self._last_goal}\n(Tu as proposé : « {self._last_reply} » ; "
                    f"l'utilisateur a répondu « {goal} » : fais-le.)")
            verdict, why = "agir", "accord à une proposition"
        if corrected:
            verdict, why = "agir", "correction de la réponse précédente"
        reply_only = verdict == "repondre"
        act_first = verdict == "agir"       # ordre clair : la 1re étape doit agir
        structured = self.cfg.model.structured_output
        self.overlay.set_status.emit(f"Tâche : {goal}")

        for i in range(self.cfg.agent.max_steps):
            # 1. Interruptions : arrêt d'urgence, ou nouvelle consigne vocale
            if self.stop_event.is_set():
                return self._finish("Arrêté.", "stop")
            self._task["steps"] = i + 1
            if self.speech_started is not None and self.speech_started.is_set():
                self.overlay.set_status.emit("Je t'écoute…")
            new = self._poll_user()
            if new:
                if any(w in new.lower() for w in STOP_WORDS):
                    return self._finish("D'accord, j'arrête.", "stop")
                goal = f"{goal}\nConsigne ajoutée par l'utilisateur : {new}"
                history.append(f"(l'utilisateur a précisé : {new})")

            t = Timer()
            # 2. Percevoir
            snap = self.capture.grab()
            capture_s = t.lap()
            wins = self._list_windows()
            win_s = t.lap()
            # Fenêtre lue par UIA : la fenêtre active, sauf si c'est le terminal de
            # l'agent (commande tapée) : alors la plus haute des autres fenêtres.
            target = self._target_window(wins)
            if not self.uia:
                elements = []
            elif target is not None:
                elements = self.uia.snapshot(target.hwnd)
            else:
                elements = self.uia.snapshot()
            uia_info = {"uia_n": len(elements),
                        "uia_status": getattr(self.uia, "last_status", "") if self.uia else ""}
            uia_s = t.lap()
            media = self._read_media()
            media_s = t.lap()

            # 3. Décider
            messages = build_messages(goal, history, snap, elements,
                                      self.cfg.model.coord_mode, self.cfg.agent.history_steps,
                                      self.cfg.perception.jpeg_quality,
                                      reply_only=reply_only, previous=previous,
                                      act_only=act_first and i == 0,
                                      windows=wins, foreground=target, media=media)
            fmt = (response_format(reply_only, act_first and i == 0) if structured else None)
            out = self._complete(messages, fmt)
            if out is None:
                return self._finish("Arrêté.", "stop")
            raw, model_s = out
            t.lap()
            if self.cfg.debug.save_steps:
                self._save_exchange(messages, fmt, raw, i)
            try:
                step: Step = parse_step(raw)
            except ParseError as e:
                parse_failures += 1
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="parse_error", ok=False)
                if parse_failures > MAX_PARSE_RETRIES:
                    return self._finish(self._unparsed_reply(raw), "parse")
                history.append(f"{i}: réponse invalide ({e}). Réponds UNIQUEMENT avec le JSON "
                               "demandé ; pour parler à l'utilisateur, utilise l'action say.")
                continue
            parse_failures = 0

            a = step.action
            self.overlay.set_status.emit(step.thought[:110] or a.type)

            # 4. Réponses sans effet sur la machine : elles terminent la tâche
            #    (réponse, question ou information pour l'utilisateur, qui répondra
            #    par une nouvelle consigne).
            # Réponse qui contredit la liste des fenêtres (constaté le 17/12 :
            # « l'Explorateur est déjà ouvert et au premier plan » sans aucune fenêtre
            # explorer.exe) : refusée, avec la contradiction, quel que soit le moment.
            if (isinstance(a, (Done, Say)) and not reply_only and self.windows is not None
                    and contradiction_retries < MAX_CONTRADICTIONS):
                text = a.summary if isinstance(a, Done) else a.text
                wrong = claims_absent_window(text, wins)
                if wrong:
                    contradiction_retries += 1
                    history.append(f"{i}: non accepté : {wrong}. Fais l'action demandée "
                                   "(open_folder pour un dossier ou l'Explorateur).")
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3),
                                     action="contradiction", ok=False, media_s=media_s,
                                     error=wrong[:200])
                    continue
            if isinstance(a, Done):
                # Ordre déclaré « déjà fait » sans rien avoir fait (constaté le 17/12 :
                # « on se trouve dans Téléchargements » alors que l'Explorateur était sur
                # Accueil) : on demande une fois une preuve ou l'action.
                if (self.cfg.agent.done_needs_proof and act_first and i == 0
                        and unproven_done < MAX_UNPROVEN_DONE):
                    unproven_done += 1
                    history.append(
                        f"{i}: non accepté : tu dis « {(a.summary or 'c est fait')[:80]} » sans "
                        "avoir rien fait. Ce n'est accepté que si l'état lu par Windows ou un "
                        "élément de la liste le prouve : cite cette preuve dans summary. Sinon, "
                        "fais l'action demandée.")
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3),
                                     action="done_sans_preuve", ok=False, media_s=media_s)
                    continue
                return self._finish(a.summary or "C'est fait.", "done")
            if isinstance(a, Say):
                return self._finish(a.text, "say")

            # Le modèle a dit « repondre » (ou le pré-filtre l'a décidé) mais propose
            # une action sur la machine : on ne l'exécute pas.
            if acts_on_machine(a) and (reply_only or step.intent == "repondre"):
                intent_retries += 1
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="intent_mismatch", ok=False)
                if intent_retries > 1:
                    return self._finish("Je ne suis pas sûr de devoir agir. "
                                        "Veux-tu que je le fasse ?", "intent")
                history.append(f"{i}: tu as choisi de répondre : utilise l'action say, "
                               "sans toucher à l'ordinateur.")
                continue

            # Même action renvoyée plusieurs fois d'affilée : on arrête de tourner en rond.
            key = a.model_dump_json(exclude_none=True)
            repeats = repeats + 1 if key == last_action else 1
            last_action = key
            if repeats >= MAX_REPEATS:
                return self._finish(loop_message(history), "loop")

            # Même action que celle qui vient de changer l'écran (lecture/pause, case à
            # cocher…) : la refaire l'annulerait. On redemande une fois au modèle.
            # Même clic qu'à l'étape d'avant, qui n'avait rien changé : il retomberait
            # au même endroit. On demande une autre cible plutôt que de tourner en rond.
            if (isinstance(a, Click) and key == last_unchanged
                    and noeffect_retries < MAX_NOEFFECT_RETRIES):
                noeffect_retries += 1
                repeats -= 1
                history.append(
                    f"{i}: non exécuté : ce même clic n'a rien changé à l'étape d'avant, il "
                    "tomberait au même endroit. Vise autrement : element_id de la liste, "
                    "autre point (centre de la cible), raccourci clavier ou action window.")
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="noeffect_guard", ok=False)
                continue

            if (self.cfg.agent.toggle_guard and last_exec is not None
                    and last_exec == (key, True) and is_toggle_candidate(a)
                    and toggle_retries < MAX_TOGGLE_RETRIES):
                toggle_retries += 1
                repeats -= 1                 # la redemande ne compte pas comme répétition
                history.append(
                    f"{i}: non exécuté : tu viens de faire exactement cette action et l'écran "
                    "a changé. Si c'est une bascule (lecture/pause, case à cocher…), la refaire "
                    "l'annulerait. Regarde la capture : si l'objectif est atteint, réponds done ; "
                    "sinon renvoie-la si elle est vraiment nécessaire.")
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="toggle_guard", ok=False)
                continue

            # Mêmes coordonnées que le clic précédent pour une autre cible : réponse
            # dupliquée du modèle (constaté au calibrage). On redemande une fois.
            if isinstance(a, Click) and a.x is not None and a.y is not None:
                here = (round(a.x), round(a.y), (a.target or "").strip().lower())
                if (last_click is not None and here[:2] == last_click[:2]
                        and here[2] and last_click[2] and here[2] != last_click[2]
                        and dup_retries < MAX_DUP_RETRIES):
                    dup_retries += 1
                    history.append(
                        f"{i}: tu as donné les mêmes coordonnées ({here[0]}, {here[1]}) que "
                        f"pour « {last_click[2]} », alors que tu vises « {here[2]} ». "
                        "Regarde à nouveau la capture et vise le centre de la bonne cible.")
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3),
                                     action="duplicate", ok=False)
                    continue
                last_click = here
            dup_retries = 0

            if self.stop_event.is_set():
                return self._finish("Arrêté.", "stop")

            # Action fenêtre : la fenêtre est choisie avant les garde-fous (titre ambigu
            # -> confirmation), puis l'API Windows agit, sans viser au pixel.
            choice = None
            if isinstance(a, WindowAction):
                choice = self._choose_window(a, wins)
                choice.prior_closes = self._task.get("closes", 0)
                if choice.win is None:
                    listed = "voir la liste des fenêtres" if wins else "liste des fenêtres indisponible"
                    history.append(f"{i}: action window impossible : {choice.error} ({listed}).")
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3),
                                     action="window", ok=False, observed="introuvable",
                                     error=choice.error[:200])
                    continue

            # Action média : session choisie dans l'état lu par Windows. Déjà dans l'état
            # demandé (pause sur une musique en pause) : rien à faire, et on le dit.
            # Dossier à ouvrir : résolu avant les garde-fous (nom connu ou chemin).
            folder = None
            if isinstance(a, OpenFolder):
                from couchdive.control.folders import resolve_folder

                target_path, label, err = resolve_folder(a.folder)
                if err or self.folders is None:
                    history.append(f"{i}: open_folder impossible : "
                                   f"{err or 'ouverture de dossier indisponible'}.")
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3),
                                     action="open_folder", ok=False, observed="introuvable",
                                     error=(err or "indisponible")[:200], media_s=media_s)
                    continue
                folder = (target_path, label)
            msel = None
            if isinstance(a, MediaAction):
                from couchdive.perception.media import already_done, choose_session

                if self.media is None:
                    history.append(f"{i}: action media indisponible : utilise le bouton du "
                                   "lecteur ou la touche.")
                    continue
                msel = choose_session(media or [], a.app, a.op)
                if msel is None:
                    history.append(f"{i}: action media impossible : aucun lecteur signalé "
                                   "à Windows. Cherche le lecteur à l'écran.")
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3), action="media",
                                     ok=False, observed="introuvable", media_s=media_s)
                    continue
                already = already_done(a.op, msel)
                if already:
                    self.metrics.log(task_id=task_id, step=i, capture_s=capture_s,
                                     uia_s=uia_s, model_s=round(model_s, 3), action="media",
                                     ok=True, observed="deja", media_s=media_s)
                    return self._finish(already[0].upper() + already[1:] + ".", "done")

            # 5. Cible précise (zoom, aimantation UIA) puis garde-fous : le garde-fou
            #    voit l'élément réellement visé, même pour un clic par coordonnées.
            try:
                tgt = self._resolve_target(a, step, snap, elements)
            except ValueError as e:      # écran absent, element_id hors liste sans x/y
                history.append(f"{i}: cible invalide ({e}).")
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action=a.type, ok=False,
                                 observed="sans_cible", error=str(e)[:200], **uia_info)
                continue
            if tgt is None:
                return self._finish("Arrêté.", "stop")

            # Fichier de l'Explorateur ou du bureau que le modèle veut « ouvrir » par un
            # clic simple (qui ne ferait que le sélectionner) : double-clic.
            promoted = False
            if (self.cfg.agent.auto_double_click and type(a) is Click and a.button == "left"
                    and not a.double and tgt.hit is not None and getattr(tgt.hit, "hint", "")
                    and wants_to_open(step.thought, a.target, goal)):
                a = DoubleClick(**a.model_dump(exclude={"type"}), type="double_click")
                step = step.model_copy(update={"action": a})
                promoted = True

            extra = {"window": choice} if choice is not None else {}
            decision, reason = self.safety.check(step, elements, hit=tgt.hit, **extra)
            # Clic à confirmer qui tombe sur un autre élément que la cible annoncée
            # (constaté : « Envoyer des commentaires » au lieu de Téléchargements) : on ne
            # dérange pas l'utilisateur pour une erreur de visée, on corrige le modèle.
            # Rien n'est exécuté : le garde-fou n'est pas affaibli.
            if (decision == Decision.CONFIRM and isinstance(a, Click)
                    and target_mismatch(getattr(a, "target", ""), tgt.hit)
                    and mismatch_retries < MAX_MISMATCH_RETRIES):
                mismatch_retries += 1
                repeats -= 1
                history.append(
                    f"{i}: non exécuté : tu vises « {a.target[:50]} » mais le point tombe sur "
                    f"« {tgt.hit.name[:50]} ». Prends l'element_id de la cible dans la liste, "
                    "un raccourci clavier, ou vise son centre.")
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="cible_differente",
                                 ok=False, hit=tgt.hit.name[:60], media_s=media_s,
                                 **uia_info)
                continue
            if (decision == Decision.CONFIRM and isinstance(a, Click)
                    and target_mismatch(getattr(a, "target", ""), tgt.hit)):
                reason = f"{reason} (je vise : « {a.target[:50]} »)"

            if decision == Decision.BLOCK:
                history.append(f"{i}: action bloquée ({reason}).")
                self.speaker.say(f"Action bloquée : {reason}.")
                return self._finish("Tâche interrompue par sécurité.", "blocked")
            if decision == Decision.CONFIRM and not self.ask_confirmation(reason):
                if self.stop_event.is_set():
                    return self._finish("Arrêté.", "stop")
                hint = (" Ne la ferme pas. Si l'utilisateur a demandé une autre fenêtre, "
                        "donne son numéro ET son titre exact copiés de la liste."
                        if choice is not None else "")
                history.append(f"{i}: l'utilisateur a refusé : {reason}.{hint}")
                self.speaker.say("D'accord, je ne le fais pas.")
                continue

            # 6. Montrer puis agir
            pos = tgt.pos
            if pos:
                label = a.label if isinstance(a, Point) else a.type
                self.overlay.show_target.emit(pos[0], pos[1], label)
            if self.stop_event.is_set():
                return self._finish("Arrêté.", "stop")
            ok, error = True, ""
            media_after = None
            t.lap()   # ne pas compter le temps de confirmation dans exec_s
            ref = self._reference(snap)          # écran juste avant d'agir
            focused = self._focus_target_for_keys(a, target)
            # Jamais de frappe dans le terminal de l'agent, ni de clic dessus : les touches
            # (ctrl+l, shell:downloads…) y deviendraient des commandes.
            blocked = self._agent_window_in_the_way(a, pos)
            if blocked:
                history.append(f"{i}: non exécuté : {blocked}. Mets d'abord la bonne fenêtre "
                               "au premier plan (action window focus) ou ouvre-la ; pour un "
                               "dossier, utilise open_folder (sans clavier).")
                self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                                 model_s=round(model_s, 3), action="terminal_agent",
                                 ok=False, error=blocked[:200], media_s=media_s, **uia_info)
                continue
            try:
                if choice is not None:
                    self.windows.apply(a.op, choice.win)
                elif folder is not None:
                    self.folders.open(folder[0], [w.hwnd for w in wins
                                                  if (w.process or "") == "explorer.exe"])
                elif msel is not None:
                    media_after = self.media.apply(a.op, msel)
                else:
                    self.executor.execute(a, snap, elements, pos=pos)
            except Exception as e:
                ok = False
                error = f"{type(e).__name__}: {e}"[:200]
                history.append(f"{i}: échec de l'action ({e}).")
            exec_s = t.lap()
            self._task["actions"] += 1

            # 7. Attendre que l'écran réagisse puis se stabilise ; le résultat observé
            #    va dans l'historique (la capture suivante sert de vérification).
            res = self._settle(snap, ref)
            settle_s = t.lap()
            if res.stopped or self.stop_event.is_set():
                return self._finish("Arrêté.", "stop")
            label = ""
            if snap.multi and res.region_frame < len(snap.frames):
                m = snap.frames[res.region_frame].monitor
                label = m.label().lower() if m is not None else ""
            observed = describe(res, label)
            changes = ""
            if self.windows is not None:
                # Fenêtres apparues ou fermées : le signe le plus sûr qu'un fichier
                # s'est ouvert ou qu'une fenêtre s'est fermée.
                from couchdive.control.windows import diff_windows

                changes = diff_windows(wins, self._list_windows())
                if changes:
                    observed = f"{changes} ; {observed}"
            if choice is not None and ok:
                done_ok, text = self._window_outcome(a.op, choice.win)
                if a.op == "close" and done_ok:
                    self._task["closes"] = self._task.get("closes", 0) + 1
                observed = f"{text} ; {observed}"
                ok = ok and done_ok
                if not done_ok:
                    error = text
            if folder is not None and ok:
                from couchdive.control.folders import folder_outcome

                done_ok, text = folder_outcome(folder[1], self._list_windows())
                for _ in range(10):          # l'Explorateur peut mettre ~1 s à s'afficher
                    if done_ok or self.stop_event.wait(0.2):
                        break
                    done_ok, text = folder_outcome(folder[1], self._list_windows())
                observed = f"{text} ; {observed}"
                ok = done_ok
                if not done_ok:
                    error = text
                    history.append(f"{i}: open_folder sans l'effet attendu : {text}")
            if msel is not None and ok:
                from couchdive.perception.media import check_outcome as media_outcome

                done_ok, text = media_outcome(a.op, msel, media_after)
                observed = f"{text} ; {observed}"
                ok = ok and done_ok
                if not done_ok:
                    error = text
                    history.append(f"{i}: action media sans l'effet attendu : {text}")
            if promoted:
                observed = "clic simple changé en double-clic (ouvrir) ; " + observed
            if focused:
                observed = f"« {focused} » mise au premier plan avant la frappe ; " + observed

            if ok:
                history.append(f"{i}: {step.thought[:80]} -> "
                               f"{a.model_dump_json(exclude_none=True)} => résultat observé : "
                               f"{observed}")
            else:
                self._task["failed_actions"] += 1
                if choice is not None:
                    history.append(f"{i}: action window sans l'effet attendu : {observed}")
            if last_exec is None or last_exec[0] != key:
                toggle_retries = 0           # nouvelle action : la redemande est rechargée
                noeffect_retries = 0
            last_unchanged = key if ok and not res.changed and not changes else ""
            # Bascule possible seulement après un vrai changement : un simple survol
            # (« petit ») ou une vidéo qui tourne (« bouge ») ne bloque pas un nouvel essai
            # du même clic, souvent nécessaire quand le premier est tombé à côté.
            last_exec = (key, res.substantial or bool(changes)) if ok else None
            self.metrics.log(task_id=task_id, step=i, capture_s=capture_s, uia_s=uia_s,
                             model_s=round(model_s, 3), exec_s=exec_s, settle_s=settle_s,
                             total_s=round(capture_s + uia_s + win_s + model_s + tgt.zoom_s
                                           + exec_s + settle_s, 3),
                             action=a.type, decision=decision.value, ok=ok,
                             screens=len(snap.frames), zoom_s=tgt.zoom_s,
                             target_source=tgt.source,
                             win_s=win_s, observed=res.code, media_s=media_s,
                             hit=(getattr(tgt.hit, "name", "") or "")[:60] if tgt.hit else "",
                             **uia_info,
                             changed_frac=res.changed_frac, settled=res.settled,
                             error=error)

        return self._finish("J'ai atteint le nombre maximum d'étapes sans finir.", "max_steps")

    # --- fenêtres et stabilité -------------------------------------------------------
    def _list_windows(self) -> list:
        if self.windows is None:
            return []
        try:
            return self.windows.list()
        except Exception:
            return []

    def _read_media(self) -> list | None:
        """Sessions média lues par Windows ; None si la lecture est désactivée."""
        if self.media is None:
            return None
        try:
            return self.media.sessions()
        except Exception:
            return None

    def _save_exchange(self, messages, fmt, raw: str, step: int) -> None:
        try:
            from couchdive.utils.replay import save_exchange

            save_exchange(self.cfg.debug.dir, self._task.get("task_id", "x"), step,
                          messages, fmt, raw, goal=self._goal,
                          keep=self.cfg.debug.keep_steps)
        except Exception as e:          # le débogage ne doit jamais casser l'agent
            print(f"[debug] échange non enregistré : {e}", flush=True)

    def _own_foreground(self) -> bool:
        check = getattr(self.windows, "foreground_is_own", None)
        try:
            return bool(check()) if check else False
        except Exception:
            return False

    def _target_window(self, wins: list):
        """Fenêtre sur laquelle l'agent travaille : l'active, ou la plus haute des
        autres quand le premier plan est le terminal de l'agent (exclu de la liste)."""
        if not wins:
            return None
        active = next((w for w in wins if w.active), None)
        if active is not None:
            return active
        return wins[0] if self._own_foreground() else None

    def _focus_target_for_keys(self, a, target) -> str:
        """Frappe ou raccourci alors que le terminal de l'agent a le focus (commande
        tapée) : les touches iraient dans le terminal. On met d'abord la fenêtre
        cible au premier plan. Renvoie son titre, ou "" si rien n'a été fait."""
        from couchdive.agent.actions import Hotkey, TypeText

        if (not isinstance(a, (TypeText, Hotkey)) or target is None or target.active
                or not self._own_foreground()):
            return ""
        try:
            self.windows.apply("focus", target)
            self.stop_event.wait(0.15)       # le temps que Windows change le focus
            return target.title[:60]
        except Exception as e:
            print(f"[fenêtres] premier plan impossible avant la frappe : {e}", flush=True)
            return ""

    def _agent_window_in_the_way(self, a, pos) -> str:
        """Raison de ne pas exécuter, ou "" : frappe alors que le terminal de l'agent est
        toujours au premier plan (même après la mise au premier plan de la cible), ou
        clic sur sa fenêtre. Les raccourcis avec la touche Windows vont au bureau."""
        from couchdive.agent.actions import Hotkey, TypeText

        if self.windows is None:
            return ""
        try:
            if isinstance(a, (TypeText, Hotkey)):
                if isinstance(a, Hotkey) and any(k.lower() in ("win", "cmd", "super")
                                                  for k in a.keys):
                    return ""
                if self._own_foreground():
                    return ("le terminal de l'agent est au premier plan : les touches "
                            "n'ont pas été envoyées")
            elif isinstance(a, Click) and pos is not None:
                at = getattr(self.windows, "own_window_at", None)
                if at is not None and at(*pos):
                    return "le point tombe sur le terminal de l'agent"
        except Exception:
            return ""
        return ""

    def _choose_window(self, a: WindowAction, wins: list):
        from couchdive.control.windows import WindowChoice, resolve_window

        if self.windows is None:
            return WindowChoice(None, error="gestion des fenêtres désactivée")
        return resolve_window(a.window, a.title, wins)

    def _window_outcome(self, op: str, win) -> tuple[bool, str]:
        from couchdive.control.windows import check_outcome

        try:
            return check_outcome(op, *self.windows.state(win.hwnd))
        except Exception as e:
            return True, f"état de la fenêtre illisible ({e})"

    def _settle_params(self) -> SettleParams:
        ag = self.cfg.agent
        return SettleParams(min_s=ag.settle_min_s, max_s=ag.settle_timeout_s,
                            change_wait_s=ag.settle_change_wait_s, poll_s=ag.settle_poll_s,
                            stable_polls=ag.settle_stable_polls, size=ag.settle_thumb_px,
                            pixel_delta=ag.settle_pixel_delta)

    def _reference(self, snap):
        try:
            return self.capture.reference(snap, self._settle_params().size)
        except Exception as e:
            print(f"[stabilité] miniature de référence impossible : {e}", flush=True)
            return None

    def _settle(self, snap, ref) -> SettleResult:
        p = self._settle_params()
        if ref is not None:
            try:
                return self.capture.settle(snap, ref, p, stop_event=self.stop_event)
            except Exception as e:
                print(f"[stabilité] attente impossible : {e}", flush=True)
        # Sans miniatures : attente fixe, résultat inconnu.
        stopped = self.stop_event.wait(max(p.min_s, p.change_wait_s))
        return SettleResult(seconds=max(p.min_s, p.change_wait_s), stopped=stopped)

    # --- précision des clics -----------------------------------------------------
    def _resolve_target(self, a, step: Step, snap, elements) -> "Target | None":
        """Point visé (bureau virtuel) après zoom et aimantation UIA.

        Renvoie None si l'arrêt a été demandé pendant le zoom.
        """
        ag = self.cfg.agent
        eid = getattr(a, "element_id", None)
        if eid is not None and 0 <= eid < len(elements):
            e = elements[eid]
            return Target((e.cx, e.cy), e, source="uia")
        x, y = getattr(a, "x", None), getattr(a, "y", None)
        if x is None or y is None:
            if eid is not None and isinstance(a, Click):
                # Numéro inventé ou repris d'une étape précédente : sans x et y, le clic
                # n'aurait aucune cible (avant : « Click sans cible » à l'exécution).
                listed = (f"la liste va de 0 à {len(elements) - 1}" if elements
                          else "la liste des éléments est vide")
                raise ValueError(f"element_id {eid} absent ({listed}) ; donne x et y "
                                 "sur la capture")
            return Target(None, None, source="")
        frame = snap.frame_for(getattr(a, "screen", None))
        mode = self.cfg.model.coord_mode
        model_local = model_to_screen(x, y, mode, frame.img_w, frame.img_h,
                                      frame.screen_w, frame.screen_h)
        local, source, zoom_s, box = model_local, "modele", 0.0, None
        if ag.zoom and isinstance(a, (Click, Point)):
            desc = (getattr(a, "target", "") or getattr(a, "label", "")
                    or step.thought or "la cible de l'action")
            stopped = {"v": False}

            def complete(msgs):
                out = self._complete(msgs)
                if out is None:
                    stopped["v"] = True
                return out

            z = refine_with_zoom(complete, frame, model_local, desc[:160], mode,
                                 ag.zoom_crop_px, self.cfg.perception.align,
                                 self.cfg.perception.jpeg_quality)
            if stopped["v"]:
                return None
            zoom_s, box = round(z.seconds, 3), z.box
            if z.moved:
                local, source = z.local, "zoom"
        desk = (frame.left + local[0], frame.top + local[1])
        hit = element_under(desk[0], desk[1], elements)
        if ag.snap_to_uia and isinstance(a, Click):
            e = snap_to_element(desk[0], desk[1], elements, ag.snap_radius_px)
            if e is not None:
                desk, hit, source = (e.cx, e.cy), e, source + "+uia"
        if self.cfg.debug.save_clicks:
            self._save_debug(frame, model_local, local, desk, box, a.type)
        return Target(desk, hit, zoom_s, source)

    def _save_debug(self, frame, model_local, zoom_local, desk, box, kind) -> None:
        try:
            from couchdive.utils.debug import annotate, save_image

            def img_xy(lx, ly):
                return screen_to_image(lx, ly, frame)

            marks = [(*img_xy(*model_local), "modele")]
            if zoom_local != model_local:
                marks.append((*img_xy(*zoom_local), "zoom"))
            marks.append((*img_xy(desk[0] - frame.left, desk[1] - frame.top), "clic"))
            boxes = []
            if box is not None:
                l, t, w, h = box
                boxes.append((*img_xy(l, t), *img_xy(l + w, t + h)))
            save_image(annotate(frame.image, marks, boxes), self.cfg.debug.dir, kind)
        except Exception as e:          # le débogage ne doit jamais casser l'agent
            print(f"[debug] image non enregistrée : {e}", flush=True)

    @staticmethod
    def _unparsed_reply(raw: str) -> str:
        """Message de fin quand le modèle ne renvoie pas de JSON valide."""
        text = (raw or "").strip()
        if text and "{" not in text:
            # Le modèle a répondu en langage naturel : on le lui laisse dire, une fois.
            return text[:400]
        return "Je n'ai pas compris la réponse du modèle. Peux-tu reformuler ?"

    def _finish(self, message: str, outcome: str = "", keep_last: bool = False) -> str:
        if not keep_last:
            self._last_goal, self._last_reply = self._goal, message
        task = self._task
        log_task = getattr(self.metrics, "log_task", None)
        if task and log_task is not None:
            try:
                log_task(task_id=task["task_id"], goal=task["goal"], outcome=outcome,
                         steps=task["steps"], actions=task["actions"],
                         failed_actions=task["failed_actions"],
                         total_s=round(time.perf_counter() - task["t0"], 3),
                         message=message[:200])
            except Exception as e:      # le journal ne doit jamais casser l'agent
                print(f"[mesures] tâche non journalisée : {e}", flush=True)
        self._task = {}
        self.speaker.say(message)
        self.overlay.clear.emit()
        self.overlay.set_status.emit(f"Prêt — {message}")
        return message
