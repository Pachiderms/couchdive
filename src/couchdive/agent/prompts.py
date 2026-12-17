"""Construction des messages envoyés au modèle vision-langage."""

from __future__ import annotations

from couchdive.perception.monitors import describe_layout
from couchdive.perception.screen import Snapshot
from couchdive.perception.uia import UIElement, format_elements

SYSTEM_PROMPT = """Tu es un agent qui pilote un ordinateur Windows à la place de l'utilisateur.
À chaque étape tu reçois : l'objectif, l'historique des actions, une capture d'écran
et (si disponible) la liste numérotée des éléments cliquables.

Réponds UNIQUEMENT par un objet JSON, sans texte autour :
{"thought": "<raisonnement court>", "risky": <true|false>, "action": {...}}

Actions possibles :
- {"type":"click","element_id":N}  ou  {"type":"click","x":X,"y":Y,"target":"bouton Enregistrer"}
  (+ "button":"right", "double":true ; "target" décrit en quelques mots ce que tu vises)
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
- Une seule action par réponse. Vérifie sur la capture suivante que l'action a marché.
- Si l'utilisateur pose une question ou te salue sans rien demander de faire, réponds
  une seule fois avec "say" : la tâche s'arrête et il te répondra.
"""

COORD_HINTS = {
    "norm1000": "x et y entre 0 et 1000, relatifs à la largeur et la hauteur de la capture.",
    "pixel": "x et y en pixels de la capture fournie.",
}


SCREENS_HINT = """- Plusieurs captures (une par écran) : ajoute "screen": N à click, scroll et point
  avec x et y, où N est le numéro de l'écran ; x et y sont relatifs à la capture de
  CET écran. Sans "screen", l'action vise la première capture (écran actif).
"""


def build_messages(
    goal: str,
    history: list[str],
    snap: Snapshot,
    elements: list[UIElement],
    coord_mode: str,
    history_steps: int,
    jpeg_quality: int = 85,
) -> list[dict]:
    system = (SYSTEM_PROMPT.replace("{coord_hint}", COORD_HINTS[coord_mode])
              .replace("{screens_hint}", SCREENS_HINT if snap.multi else ""))
    hist = "\n".join(history[-history_steps:]) or "(aucune)"
    text = f"Objectif : {goal}\n\nHistorique :\n{hist}\n\n"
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
    if elements:
        text += f"\nÉléments cliquables (fenêtre active) :\n{format_elements(elements)}\n"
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
