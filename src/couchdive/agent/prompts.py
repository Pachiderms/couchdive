"""Construction des messages envoyés au modèle vision-langage."""

from __future__ import annotations

from couchdive.perception.screen import Frame
from couchdive.perception.uia import UIElement, format_elements

SYSTEM_PROMPT = """Tu es un agent qui pilote un ordinateur Windows à la place de l'utilisateur.
À chaque étape tu reçois : l'objectif, l'historique des actions, une capture d'écran
et (si disponible) la liste numérotée des éléments cliquables.

Réponds UNIQUEMENT par un objet JSON, sans texte autour :
{"thought": "<raisonnement court>", "risky": <true|false>, "action": {...}}

Actions possibles :
- {"type":"click","element_id":N}  ou  {"type":"click","x":X,"y":Y}  (+ "button":"right", "double":true)
- {"type":"type","text":"...","submit":false}
- {"type":"hotkey","keys":["ctrl","l"]}
- {"type":"scroll","dy":-5}
- {"type":"point","x":X,"y":Y,"label":"..."}   (montrer sans agir)
- {"type":"wait","seconds":1}
- {"type":"say","text":"..."}                   (réponse, question ou info pour l'utilisateur ; termine la tâche)
- {"type":"done","summary":"..."}               (tâche accomplie ; termine la tâche)

Règles :
- Préfère element_id quand l'élément est dans la liste : c'est plus précis.
- Coordonnées : {coord_hint}
- Mets "risky": true pour toute action qui envoie, publie, supprime, paie ou modifie un réglage.
- Ne saisis jamais de mot de passe ni de numéro de carte : utilise "say" pour demander à l'utilisateur de le faire.
- Une seule action par réponse. Vérifie sur la capture suivante que l'action a marché.
- Si l'utilisateur pose une question ou te salue sans rien demander de faire, réponds
  une seule fois avec "say" : la tâche s'arrête et il te répondra.
"""

COORD_HINTS = {
    "norm1000": "x et y entre 0 et 1000, relatifs à la largeur et la hauteur de la capture.",
    "pixel": "x et y en pixels de la capture fournie.",
}


def build_messages(
    goal: str,
    history: list[str],
    frame: Frame,
    elements: list[UIElement],
    coord_mode: str,
    history_steps: int,
    jpeg_quality: int = 85,
) -> list[dict]:
    system = SYSTEM_PROMPT.replace("{coord_hint}", COORD_HINTS[coord_mode])
    hist = "\n".join(history[-history_steps:]) or "(aucune)"
    text = (
        f"Objectif : {goal}\n\n"
        f"Historique :\n{hist}\n\n"
        f"Capture : {frame.img_w}x{frame.img_h} px.\n"
    )
    if elements:
        text += f"\nÉléments cliquables (fenêtre active) :\n{format_elements(elements)}\n"
    text += "\nQuelle est la prochaine action ?"

    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": frame.to_data_url(jpeg_quality)}},
            ],
        },
    ]
