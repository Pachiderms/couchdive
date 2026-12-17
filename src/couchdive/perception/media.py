"""État de la lecture audio/vidéo lu par Windows, et commandes lecture/pause.

Windows connaît l'état de chaque lecteur (Spotify, navigateur avec YouTube, lecteur
multimédia…) : ce sont les « sessions média » qui alimentent le panneau du volume.
Cet état ne dépend ni de la capture (réduite, un seul écran) ni d'un bouton visible.

Constaté le 17/12 : à « mets la musique en pause », l'agent répondait « déjà en
pause » alors que la musique jouait (lecteur sur l'autre écran ou bouton « Pause »
mal lu : ce bouton s'affiche justement PENDANT la lecture). Avec l'état lu ici, le
modèle n'a plus à deviner, et `pause` ne relance jamais une lecture (contrairement
à la touche lecture/pause ou à un clic sur le bouton, qui basculent).

La logique (choix de la session, décision) est pure et testée sous Linux ; la
lecture passe par l'API WinRT (paquet `winrt-Windows.Media.Control`, Windows
uniquement), importée dans les méthodes.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from dataclasses import dataclass

# GlobalSystemMediaTransportControlsSessionPlaybackStatus
STATUS = {0: "fermé", 1: "ouvert", 2: "changement", 3: "arrêté", 4: "lecture", 5: "pause"}
PLAYING, PAUSED = "lecture", "pause"

OPS = ("pause", "play", "next", "previous")
OPS_FR = {"pause": "mettre en pause", "play": "lancer la lecture",
          "next": "passer au suivant", "previous": "revenir au précédent"}
CALLS = {"pause": "try_pause_async", "play": "try_play_async",
         "next": "try_skip_next_async", "previous": "try_skip_previous_async"}

# Identifiants d'application connus -> nom lisible (le reste : nettoyé par app_label)
KNOWN_APPS = {"chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
              "308046b0af4a39cb": "Firefox", "spotify": "Spotify", "vlc": "VLC",
              "zunemusic": "Lecteur multimédia", "zunevideo": "Films et TV",
              "opera": "Opera", "brave": "Brave", "deezer": "Deezer"}


@dataclass
class MediaSession:
    app: str                 # nom lisible (Spotify, Chrome…)
    status: str              # lecture, pause, arrêté…
    title: str = ""
    artist: str = ""
    current: bool = False    # session que Windows considère comme principale
    key: str = ""            # identifiant d'application brut (pour retrouver la session)


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn").strip()


def app_label(aumid: str) -> str:
    """« Spotify.exe » -> Spotify ; « Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic »
    -> Lecteur multimédia ; « Chrome » -> Chrome."""
    raw = (aumid or "").strip()
    if not raw:
        return "inconnu"
    part = raw.split("!")[-1]
    part = re.sub(r"\.exe$", "", part, flags=re.I)
    part = part.split("_")[0].split(".")[-1]
    return KNOWN_APPS.get(part.lower(), part or raw)


def format_media(sessions: list[MediaSession]) -> str:
    """Une ligne par session, pour le modèle."""
    lines = []
    for s in sessions:
        what = " — ".join(x for x in (s.title, s.artist) if x)
        what = f" « {what[:70]} »" if what else ""
        state = {"lecture": "EN LECTURE", "pause": "EN PAUSE"}.get(s.status, s.status)
        main = " (principale)" if s.current and len(sessions) > 1 else ""
        lines.append(f"- {s.app}{what} : {state}{main}")
    return "\n".join(lines)


def choose_session(sessions: list[MediaSession], app: str = "",
                   op: str = "pause") -> MediaSession | None:
    """Session visée : celle dont le nom contient `app` ; sinon, pour une pause, celle
    qui joue (la principale d'abord) ; sinon la principale ; sinon la première."""
    if not sessions:
        return None
    if app.strip():
        want = _norm(app)
        named = [s for s in sessions if want in _norm(s.app) or want in _norm(s.key)
                 or (s.title and want in _norm(s.title))]
        if named:
            return next((s for s in named if s.current), named[0])
    if op == "pause":
        playing = [s for s in sessions if s.status == PLAYING]
        if playing:
            return next((s for s in playing if s.current), playing[0])
    if op == "play":
        paused = [s for s in sessions if s.status == PAUSED]
        if paused:
            return next((s for s in paused if s.current), paused[0])
    return next((s for s in sessions if s.current), sessions[0])


def already_done(op: str, session: MediaSession) -> str:
    """Message si l'état lu par Windows montre que c'est déjà fait, sinon ""."""
    if op == "pause" and session.status in (PAUSED, "arrêté"):
        return f"{session.app} est déjà {session.status} (état lu par Windows)"
    if op == "play" and session.status == PLAYING:
        return f"{session.app} est déjà en lecture (état lu par Windows)"
    return ""


def check_outcome(op: str, before: MediaSession, after: MediaSession | None) -> tuple[bool, str]:
    """Effet constaté après la commande (état relu)."""
    if after is None:
        return False, f"session {before.app} introuvable après la commande"
    if op == "pause":
        ok = after.status != PLAYING
    elif op == "play":
        ok = after.status == PLAYING
    else:                          # suivant / précédent : le titre doit changer
        ok = (after.title, after.artist) != (before.title, before.artist)
    state = f"{after.app} : {after.status}" + (f", « {after.title[:50]} »" if after.title else "")
    return ok, ("média " if ok else "média sans l'effet attendu, ") + state


class MediaReader:
    """Lit les sessions média et envoie pause/lecture/suivant (WinRT, Windows)."""

    def __init__(self, timeout_s: float = 0.5):
        self.timeout_s = timeout_s
        self.last_error = ""

    async def _manager(self):
        from winrt.windows.media.control import (  # Windows uniquement
            GlobalSystemMediaTransportControlsSessionManager as Manager,
        )

        return await Manager.request_async()

    async def _read(self):
        mgr = await self._manager()
        cur = mgr.get_current_session()
        cur_id = cur.source_app_user_model_id if cur is not None else ""
        out = []
        for s in mgr.get_sessions():
            key = s.source_app_user_model_id or ""
            info = s.get_playback_info()
            status = STATUS.get(int(info.playback_status), "inconnu") if info else "inconnu"
            title = artist = ""
            try:
                props = await asyncio.wait_for(s.try_get_media_properties_async(),
                                               self.timeout_s)
                title, artist = props.title or "", props.artist or ""
            except Exception:
                pass
            out.append((s, MediaSession(app_label(key), status, title, artist,
                                        current=bool(cur_id) and key == cur_id, key=key)))
        return out

    def _run(self, coro):
        return asyncio.run(asyncio.wait_for(coro, self.timeout_s * 4))

    def sessions(self) -> list[MediaSession]:
        """Sessions ouvertes ; [] si l'API est absente ou en erreur (voir last_error)."""
        try:
            out = [m for _, m in self._run(self._read())]
            self.last_error = ""
            return out
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:120]
            return []

    def apply(self, op: str, target: MediaSession) -> MediaSession | None:
        """Envoie la commande à la session `target`, puis relit son état."""
        async def go():
            for s, m in await self._read():
                if m.key == target.key:
                    ok = await getattr(s, CALLS[op])()
                    if not ok:
                        raise RuntimeError(f"{target.app} a refusé : {OPS_FR[op]}")
                    return
            raise RuntimeError(f"session {target.app} introuvable")

        self._run(go())
        for _ in range(10):        # l'état met quelques dizaines de ms à suivre
            time.sleep(0.05)
            after = next((m for m in self.sessions() if m.key == target.key), None)
            if after is not None and check_outcome(op, target, after)[0]:
                return after
        return next((m for m in self.sessions() if m.key == target.key), None)
