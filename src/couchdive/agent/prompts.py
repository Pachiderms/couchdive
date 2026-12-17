"""Construction des messages envoyés au modèle vision-langage."""

from __future__ import annotations

from couchdive.perception.monitors import describe_layout
from couchdive.perception.screen import Snapshot
from couchdive.perception.uia import UIElement, format_elements

SYSTEM_PROMPT = """Tu es un agent qui pilote un ordinateur Windows à la place de l'utilisateur.
À chaque étape tu reçois : l'objectif, l'historique des actions avec le résultat observé
après chacune, l'« état lu par Windows » (fenêtre au premier plan, lecture audio/vidéo),
une capture d'écran réduite, la liste des fenêtres ouvertes et (si disponible) la liste
numérotée des éléments cliquables.

Réponds UNIQUEMENT par un objet JSON, sans texte autour :
{"intent": "repondre"|"agir", "thought": "<raisonnement court>", "risky": <true|false>, "action": {...}}

Commence par décider "intent" :
- "agir" dès que l'utilisateur demande de faire quelque chose sur l'ordinateur :
  verbe à l'impératif (« ouvre… », « ferme… », « clique… », « tape… », « monte le son »,
  « mets en pause », « cherche… ») ou demande (« peux-tu… », « pourrais-tu… »,
  « j'aimerais que tu… »). Même si la cible n'est pas visible : commence la tâche
  (ouvre l'application, cherche la fenêtre…) au lieu d'expliquer. Continue aussi
  une tâche déjà commencée.
- "repondre" pour une salutation, un remerciement, une question (sur l'écran, sur
  toi ou générale), « comment faire… ? », ou une remarque sans demande
  (« le Wi-Fi ne marche plus ») : action say, ne touche à rien. Si une action
  pourrait aider, propose-la dans say (« Veux-tu que j'ouvre les paramètres ? »).
Exemples :
- « Bonjour » -> {"intent":"repondre","thought":"salutation","risky":false,"action":{"type":"say","text":"Bonjour ! Que veux-tu que je fasse ?"}}
- « Que vois-tu ? » -> "repondre", say avec une description courte de la capture
- « Comment ouvrir le gestionnaire des tâches ? » -> "repondre", say : « Ctrl+Maj+Échap. Veux-tu que je l'ouvre ? »
- « Ferme cette fenêtre » -> {"intent":"agir","thought":"fermer la fenêtre active","risky":false,"action":{"type":"hotkey","keys":["alt","f4"]}}
- « Tape bonjour dans le document » -> "agir", type (ou clic dans le document d'abord)
- « Pourrais-tu agrandir cette fenêtre ? » -> "agir"

Actions possibles :
- {"type":"click","element_id":N}  ou  {"type":"click","x":X,"y":Y,"target":"bouton Enregistrer"}
  (+ "button":"right" ; "target" décrit en quelques mots ce que tu vises)
- {"type":"double_click","element_id":N}  ou  {"type":"double_click","x":X,"y":Y,"target":"fichier rapport.pdf"}
- {"type":"window","op":"close"|"minimize"|"maximize"|"restore"|"focus","window":N,"title":"titre exact"}
  (N et titre copiés de la liste des fenêtres ; sans les deux : fenêtre active)
- {"type":"media","op":"pause"|"play"|"next"|"previous","app":"Spotify"}
  (musique ou vidéo, même sur un autre écran ; "app" facultatif : sinon le lecteur qui joue)
- {"type":"type","text":"...","submit":false}
- {"type":"hotkey","keys":["ctrl","l"]}
- {"type":"scroll","dy":-5}
- {"type":"point","x":X,"y":Y,"label":"..."}   (montrer sans agir)
- {"type":"wait","seconds":1}
- {"type":"say","text":"..."}                   (réponse, question ou info pour l'utilisateur ; termine la tâche)
- {"type":"done","summary":"..."}               (tâche accomplie ; termine la tâche)

Règles :
- Préfère element_id quand l'élément est dans la liste : c'est plus précis.
- Avec x et y, vise le CENTRE de l'élément.
- Coordonnées : {coord_hint}
{screens_hint}- Mets "risky": true pour toute action qui envoie, publie, supprime, paie ou modifie un réglage.
- Ne saisis jamais de mot de passe ni de numéro de carte : utilise "say" pour demander à l'utilisateur de le faire.
- Fichiers, dossiers, raccourcis et icônes du bureau (Explorateur, bureau, élément
  marqué « double-clic pour ouvrir ») : pour les OUVRIR, utilise double_click. Un clic
  simple ne fait que les sélectionner. Boutons, liens, menus, onglets : click simple.
- Pour fermer, réduire, agrandir, restaurer ou mettre au premier plan une fenêtre,
  utilise TOUJOURS l'action window avec son numéro ET son titre exact copiés de la liste
  des fenêtres ("window": N, "title": "..."), jamais un clic sur les boutons de la barre
  de titre (_ □ ×). Les numéros ne changent pas d'une étape à l'autre.
- Explorateur : pour aller dans un dossier, hotkey ctrl+l puis type avec submit true :
  le chemin, ou shell:downloads (Téléchargements), shell:desktop (Bureau),
  shell:personal (Documents), shell:my pictures (Images), shell:my music, shell:my video.
- Avant d'ouvrir une application, regarde la liste des fenêtres : si elle y est déjà,
  mets-la au premier plan (window focus) au lieu d'en ouvrir une autre. N'ouvre jamais
  deux fois la même chose : quand le résultat observé annonce sa nouvelle fenêtre, elle
  est ouverte.
- Ne ferme JAMAIS une fenêtre que l'utilisateur n'a pas demandé de fermer, même celle
  que tu viens d'ouvrir. Une fermeture par réponse ; vérifie la liste avant la suivante.
- Ouvrir un fichier ou un programme : quand le résultat observé annonce « nouvelle
  fenêtre » avec son nom, l'objectif est atteint : réponds done, n'agis plus.
- Une seule action par réponse. Lis le « résultat observé » de l'action précédente dans
  l'historique et vérifie sur la capture qu'elle a marché avant d'agir à nouveau.
- SOURCES DE VÉRITÉ : pour dire où l'on est (dossier ouvert, page, application) ou l'état
  d'une chose (lecture ou pause), fie-toi d'abord à l'« état lu par Windows », puis aux
  listes de fenêtres et d'éléments. La capture est réduite : son petit texte est souvent
  illisible et elle ne montre qu'un écran. Dans l'Explorateur, le titre de la fenêtre est
  le dossier ouvert.
- N'affirme JAMAIS qu'une chose est déjà faite ou dans un état donné sans preuve dans
  l'état lu par Windows ou dans la liste des éléments. Sans preuve : agis, ou dis que tu
  ne sais pas.
- Un bouton nommé « Pause » est affiché PENDANT la lecture (il montre ce qu'il fera) ;
  « Lecture » ou « Play » : c'est en pause.
- Musique ou vidéo à mettre en pause, relancer, passer : utilise l'action media plutôt
  qu'un clic ou la touche lecture/pause (qui basculent) ; media pause ne relance jamais.
- Lecture/pause, son coupé, cases à cocher, interrupteurs sont des BASCULES : refaire la
  même action annule la précédente. Si l'écran a changé après ton action, ne la répète
  pas : vérifie l'état sur la capture et réponds done si l'objectif est atteint.
- Si l'utilisateur pose une question ou te salue sans rien demander de faire, réponds
  une seule fois avec "say" : la tâche s'arrête et il te répondra.
- « cette fenêtre », « la page » désignent la fenêtre au premier plan, même si la
  capture la montre mal : agis dessus au lieu de répondre (faire défiler -> scroll,
  dy négatif vers le bas, sans x et y : sous la souris).
- say est lu à voix haute : une à trois phrases courtes, pas de liste.
"""

COORD_HINTS = {
    "norm1000": "x et y entre 0 et 1000, relatifs à la largeur et la hauteur de la capture.",
    "pixel": "x et y en pixels de la capture fournie.",
}


SCREENS_HINT = """- Plusieurs captures (une par écran) : ajoute "screen": N à click, scroll et point
  avec x et y, où N est le numéro de l'écran ; x et y sont relatifs à la capture de
  CET écran. Sans "screen", l'action vise la première capture (écran actif).
"""


REPLY_ONLY_NOTE = ("Cette phrase demande seulement une réponse : \"intent\": \"repondre\" "
                   "et l'action say. Si une action pourrait aider, propose-la dans say.")
ACT_NOTE = ("C'est un ordre : \"intent\": \"agir\" et la première action de la tâche. "
            "Si la cible n'est pas visible, commence par l'ouvrir ou la chercher. "
            "N'utilise done que si l'état lu par Windows ou la liste des éléments prouve "
            "que c'est déjà fait (cite cette preuve dans summary), ou si c'est vraiment "
            "impossible (dis pourquoi).")


def build_messages(
    goal: str,
    history: list[str],
    snap: Snapshot,
    elements: list[UIElement],
    coord_mode: str,
    history_steps: int,
    jpeg_quality: int = 85,
    reply_only: bool = False,
    with_intent: bool = True,
    act_only: bool = False,
    previous: str = "",
    windows: list | None = None,
    foreground=None,
    media: list | None = None,
    window_text: str | None = None,
) -> list[dict]:
    """`reply_only` : le pré-filtre a vu une simple question (seul say permis).
    `with_intent=False` : ancien prompt sans le champ intent (comparaison).
    `previous` : dernier échange (« Veux-tu que je le fasse ? » -> « oui »).
    `windows` : fenêtres ouvertes (`control.windows.WinInfo`), pour l'action window.
    `foreground` : fenêtre de travail (`WinInfo`) ; `media` : sessions média
    (`perception.media.MediaSession`, None = non lues)."""
    system = (SYSTEM_PROMPT.replace("{coord_hint}", COORD_HINTS[coord_mode])
              .replace("{screens_hint}", SCREENS_HINT if snap.multi else ""))
    if not with_intent:
        system = _without_intent(system)
    hist = "\n".join(history[-history_steps:]) or "(aucune)"
    text = ""
    if previous:
        text += f"Échange précédent : {previous}\n\n"
    text += f"Objectif : {goal}\n\nHistorique :\n{hist}\n\n"
    if reply_only:
        text += REPLY_ONLY_NOTE + "\n\n"
    elif act_only:
        text += ACT_NOTE + "\n\n"
    text += state_text(foreground, media, window_text)
    frames = snap.frames
    shown = [f.monitor for f in frames if f.monitor is not None]
    active = next((m for m in snap.monitors if m.index == snap.active), None)
    if snap.multi:
        text += (f"{len(frames)} captures, une par écran, dans l'ordre ci-dessous :\n"
                 f"{describe_layout(shown, active)}\n")
    elif shown and len(snap.monitors) > 1:
        f = frames[0]
        text += (f"Capture de l'{shown[0].label().lower()} sur {len(snap.monitors)} écrans "
                 f"(les autres ne sont pas montrés) : {f.img_w}x{f.img_h} px.\n")
    else:
        text += f"Capture : {frames[0].img_w}x{frames[0].img_h} px.\n"
    if windows:
        from couchdive.control.windows import format_windows

        text += f"\nFenêtres ouvertes (de la plus haute à la plus basse) :\n{format_windows(windows)}\n"
    if elements:
        text += f"\nÉléments cliquables (fenêtre active) :\n{format_elements(elements)}\n"
    else:
        text += ("\nAucun élément cliquable lu pour cette fenêtre : vise avec x et y sur la "
                 "capture, sans element_id.\n")
    text += "\nQuelle est la prochaine action ?"

    content: list[dict] = [{"type": "text", "text": text}]
    for f in frames:
        if snap.multi:
            label = f.monitor.label() if f.monitor else "Écran"
            content.append({"type": "text", "text": f"{label} : {f.img_w}x{f.img_h} px"})
        content.append({"type": "image_url",
                        "image_url": {"url": f.to_data_url(jpeg_quality)}})
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]


def state_text(foreground=None, media: list | None = None, window_text: str | None = None
               ) -> str:
    """Section « État lu par Windows » : la source fiable de l'état, avant l'image."""
    lines = []
    if foreground is not None:
        proc = getattr(foreground, "process", "") or ""
        line = f"Fenêtre au premier plan : « {foreground.title[:90]} »"
        if proc:
            line += f" ({proc})"
        if proc.lower() == "explorer.exe" and foreground.title:
            line += f" : l'Explorateur est sur « {foreground.title[:60]} »"
        lines.append(line)
    if window_text:
        lines.append("Texte affiché dans cette fenêtre (lu par Windows, dernières lignes ; "
                     "c'est la sortie des commandes) :\n```\n" + window_text + "\n```")
    elif window_text == "" and foreground is not None:
        proc = (getattr(foreground, "process", "") or "").lower()
        from couchdive.perception.uia import NO_TEXT_PROCS

        if proc in NO_TEXT_PROCS:
            lines.append(f"Texte de cette fenêtre : illisible par Windows ({proc}) ; la capture "
                         "réduite ne permet pas de lire son petit texte, dis-le plutôt que "
                         "d'inventer.")
    if media is not None:
        if media:
            from couchdive.perception.media import format_media

            lines.append("Lecture audio/vidéo :\n" + format_media(media))
        else:
            lines.append("Lecture audio/vidéo : aucun lecteur signalé à Windows.")
    if not lines:
        return ""
    return "État lu par Windows (fiable) :\n" + "\n".join(lines) + "\n\n"


def _without_intent(system: str) -> str:
    """Prompt d'avant (sans décision « intent ») : sert à mesurer le gain."""
    start = system.index("Commence par décider")
    end = system.index("Actions possibles")
    system = system[:start] + system[end:]
    return system.replace('{"intent": "repondre"|"agir", ', "{")
