"""Répondre ou agir ? Pré-filtre sans modèle et schéma de sortie contraint.

Trois étages, du moins cher au plus cher :

1. `classify()` : règles sur la phrase, sans modèle (< 1 ms). Elle ne tranche que
   les cas évidents : salutation, remerciement, question sans verbe d'action
   (« que vois-tu ? », « quelle heure est-il ? »). Verdict « repondre » : l'agent
   n'a alors droit qu'à `say`, la machine ne peut pas bouger. Ordre explicite
   (« ouvre… », « peux-tu fermer… ») : « agir », et la première étape doit être
   une action. Le reste : « incertain », le modèle décide.
2. Le modèle commence sa réponse par `"intent": "repondre" | "agir"` (imposé par
   le schéma JSON, voir `step_schema()`), avant de choisir l'action : il se
   prononce d'abord, dans le même appel.
3. Garde-fou de cohérence dans la boucle : « repondre » suivi d'une action qui
   touche la machine n'est pas exécuté.

« Répondre dans le doute » ne vaut que pour les phrases vraiment ambiguës
(« Spotify », « le Wi-Fi ne marche plus ») : un ordre clair mène toujours à agir.
"""

from __future__ import annotations

import re
import unicodedata

from couchdive.agent import actions as A

# --- pré-filtre -------------------------------------------------------------------

def _norm(text: str) -> str:
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = t.replace("’", "'")
    t = re.sub(r"[,;:«»\"()]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


GREETINGS = ("bonjour", "bonsoir", "salut", "coucou", "hello", "hey", "yo", "merci",
             "bonne nuit", "au revoir", "a plus", "ca va", "comment ca va", "comment vas-tu",
             "comment vas tu", "bien joue", "super", "parfait", "genial", "d'accord",
             "ok merci", "c'est bon")

# Verbes qui demandent de faire quelque chose sur l'ordinateur (formes sans accents :
# impératif, infinitif, 2e personne). Liste volontairement large : un faux « agir »
# ne fait que laisser le modèle décider ; un faux « repondre » l'empêcherait d'agir.
ACTION_STEMS = (
    "ouvr", "ferm", "cliqu", "lanc", "demarr", "tap", "ecri", "saisi", "cherch",
    "recherch", "trouv", "va ", "vas ", "aller", "allez", "met", "mets", "envoi",
    "envoy", "supprim", "efface", "copi", "coll", "coupe", "enregistr", "sauvegard",
    "telecharg", "install", "desinstall", "affich", "montr", "fai", "fais", "active",
    "desactiv", "regl", "mont", "baiss", "jou", "met en pause", "pause", "reduis",
    "redui", "agrandi", "deplac", "selectionn", "fais defiler", "defil", "scroll",
    "rempli", "ajout", "cree", "creer", "renomm", "imprim", "etein", "redemarr",
    "connect", "deconnect", "navigu", "retourn", "reviens", "revien", "quitt",
    "minimis", "maximis", "zoom", "change", "modifi", "rafraichi", "actualis",
    "valid", "annul", "coch", "decoch", "glisse", "lis-moi", "lis moi", "pointe",
    "remplace", "trie", "range", "partag", "reponds a", "repond a", "transfer",
    "colle", "monte le son", "baisse le son", "coupe le son", "joue", "ecoute",
)

POLITE_REQUEST = re.compile(
    r"^(est-ce que |est ce que )?(tu peux|peux-tu|peux tu|pourrais-tu|pourrais tu|"
    r"tu pourrais|pouvez-vous|pouvez vous|j'aimerais que tu|je voudrais que tu|"
    r"je veux que tu|il faut|faudrait|merci de|stp|s'il te plait)\b")

QUESTION_START = re.compile(
    r"^(que |qu'|quel|quelle|quels|quelles|qui |quoi|pourquoi|comment |combien|ou |"
    r"quand |est-ce|est ce|tu vois|vois-tu|vois tu|tu sais|sais-tu|sais tu|"
    r"c'est quoi|explique|dis-moi|dis moi|raconte|a quoi|y a-t-il|y a t il|il y a)")

# Questions d'information pure : ce qui suit est l'objet de la question, même s'il
# contient un mot comme « Enregistrer » (« tu vois le bouton Enregistrer ? »).
INFO_QUESTION = re.compile(
    r"^(tu vois|vois-tu|vois tu|est-ce que tu vois|il y a|y a-t-il|y a t il|quel |quelle |"
    r"quels |quelles |quel'|combien|qui |qu'est-ce qui|c'est quoi|pourquoi|ou est|ou sont|"
    r"a quoi sert|que vois|qu'y a-t-il|qu'est-ce que c'est)")

# Questions sur la façon de faire : « comment ouvrir X ? » demande une explication.
HOW_TO = re.compile(r"^(comment (on |je |faire|fait-on|fait on|est-ce qu'on|puis-je)|"
                    r"comment [a-z'-]+(er|ir|re|oir)\b|c'est comment)")

# Demande polie d'information : « peux-tu me dire / m'expliquer… »
INFO_REQUEST = re.compile(r"\b(me dire|m'expliquer|me rappeler|m'indiquer|me decrire|"
                          r"me raconter|me donner l'heure)\b")


def _has_action_verb(t: str) -> bool:
    words = t.split()
    head = " ".join(words[:6]) + " "
    return any(re.search(rf"(^|\s|'){re.escape(stem)}", head) for stem in ACTION_STEMS)


def classify(text: str) -> tuple[str, str]:
    """(« repondre » | « agir » | « incertain », raison courte). Sans modèle."""
    t = _norm(text)
    if not t:
        return "repondre", "vide"
    core = t.rstrip(" ?!.")
    if core in GREETINGS or any(core.startswith(g + " ") and len(core) <= len(g) + 12
                                for g in GREETINGS if g not in ("super", "parfait", "ok merci")):
        return "repondre", "salutation"
    # Plusieurs phrases dont une suivante commence par un ordre (« … ? Ferme-la ») :
    # on laisse le modèle juger l'ensemble.
    parts = [p.strip() for p in re.split(r"[?.!]+", t) if p.strip()]
    if len(parts) > 1 and any(_has_action_verb(p) and not QUESTION_START.match(p)
                              for p in parts[1:]):
        return "incertain", "question suivie d'un ordre"
    if POLITE_REQUEST.match(t):
        if INFO_REQUEST.search(t[:60]):
            return "repondre", "demande d'information"
        return ("agir", "demande polie") if _has_action_verb(t[:80]) else ("incertain", "demande")
    if HOW_TO.match(t):
        return "repondre", "question « comment faire »"
    if INFO_QUESTION.match(t):
        return "repondre", "question d'information"
    if QUESTION_START.match(t) or t.endswith("?"):
        # « Qu'est-ce que tu attends pour ouvrir… ? » reste ambigu : on laisse le modèle.
        rest = re.sub(QUESTION_START, "", t, count=1)
        if _has_action_verb(rest[:60]) and not rest.startswith(("tu vois", "on voit")):
            return "incertain", "question avec verbe d'action"
        return "repondre", "question"
    if _has_action_verb(t):
        return "agir", "verbe d'action"
    return "incertain", "aucune règle"


# --- schéma JSON contraint (llama-server : response_format json_schema) -----------

def _action_models() -> dict:
    """Toutes les actions de `actions.Action`, lues dans le schéma lui-même : une
    action ajoutée là (fenêtres, double-clic…) est prise en compte ici sans retouche."""
    from typing import get_args

    union = get_args(A.Action)[0]               # Annotated[Union[...], Field]
    out = {}
    for model in get_args(union):
        out[model.model_fields["type"].annotation.__args__[0]] = model
    return out


ACTION_MODELS = _action_models()
REPLY_TYPES = ("say", "done")
MACHINE_TYPES = tuple(k for k in ACTION_MODELS if k not in REPLY_TYPES)


def _clean(schema):
    """Retire titres et valeurs par défaut (inutiles pour la grammaire).

    Les noms de champs (clés de « properties ») sont gardés : l'action window a un
    champ qui s'appelle justement « title »."""
    if isinstance(schema, dict):
        return {k: ({name: _clean(sub) for name, sub in v.items()}
                    if k == "properties" and isinstance(v, dict) else _clean(v))
                for k, v in schema.items() if k not in ("title", "default")}
    if isinstance(schema, list):
        return [_clean(v) for v in schema]
    return schema


def step_schema(reply_only: bool = False, act_only: bool = False) -> dict:
    """Schéma d'une réponse : intent en premier, puis thought, risky, action.

    `reply_only` : seule l'action `say` est permise (le pré-filtre a vu une simple
    question) : la machine ne peut pas bouger, quoi que réponde le modèle.
    `act_only` : ordre explicite (« ferme cette fenêtre ») : intent « agir » et une
    action sur la machine (ou `done` si c'est déjà fait). Mesure du 17/12 : laissé
    libre, Qwen3-VL-8B répondait au lieu d'agir sur 12 ordres sur 15.
    """
    if reply_only:
        types, intents = ("say",), ["repondre"]
    elif act_only:
        # pas de « wait » : attendre n'est pas commencer la tâche
        types = tuple(t for t in MACHINE_TYPES if t != "wait") + ("done",)
        intents = ["agir"]
    else:
        types, intents = tuple(ACTION_MODELS), ["repondre", "agir"]
    variants = [_clean(ACTION_MODELS[t].model_json_schema()) for t in types]
    action = variants[0] if len(variants) == 1 else {"anyOf": variants}
    return {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "enum": intents},
            "thought": {"type": "string"},
            "risky": {"type": "boolean"},
            "action": action,
        },
        "required": ["intent", "thought", "risky", "action"],
        "additionalProperties": False,
    }


def response_format(reply_only: bool = False, act_only: bool = False) -> dict:
    """Paramètre `response_format` de l'API compatible OpenAI (llama-server)."""
    return {"type": "json_schema",
            "json_schema": {"name": "etape", "strict": True,
                            "schema": step_schema(reply_only, act_only)}}


def acts_on_machine(action) -> bool:
    return getattr(action, "type", "") in MACHINE_TYPES


# --- ouvrir un fichier ------------------------------------------------------------

OPEN_STEMS = ("ouvr", "ouvert", "lanc", "demarr", "execut", "open", "launch")


def wants_to_open(*texts: str) -> bool:
    """Le modèle dit vouloir ouvrir ou lancer quelque chose (thought, target…).

    Sert à changer un simple clic en double-clic sur un fichier de l'Explorateur :
    le modèle oublie souvent qu'un simple clic ne fait que sélectionner.
    """
    t = _norm(" ".join(x for x in texts if x))
    return any(re.search(rf"(^|\s|'){stem}", t) for stem in OPEN_STEMS)


# --- oui / non, corrections, bruit ------------------------------------------------

YES_PHRASES = ("oui", "ouais", "vas-y", "vas y", "ok", "okay", "confirme", "je confirme",
               "d'accord", "daccord", "yes", "bien sur", "fais-le", "fais le", "c'est bon")
NO_PHRASES = ("non", "nan", "no", "annule", "pas maintenant", "laisse tomber", "surtout pas",
              "ne le fais pas", "arrete")
CORRECTION_START = re.compile(
    r"^(non|mais non|nan|pas du tout|c'est faux|faux|tu te trompes|ce n'est pas|c'est pas|"
    r"on (ne )?(se trouve|est) pas|ca n'a pas|ca a pas|rien n'a|il ne s'est rien)\b")
# Mots seuls qui sont de vraies consignes ou réponses (le reste, seul, est du bruit)
SHORT_COMMANDS = {"pause", "lecture", "play", "suivant", "precedent", "stop", "arrete",
                  "aide", "continue", "reprends", "annule", "plus", "moins", "silence"}


def _has_phrase(t: str, phrases) -> bool:
    return any(re.search(rf"(^|[\s,.!?]){re.escape(p)}($|[\s,.!?])", t) for p in phrases)


def answer_kind(text: str) -> str:
    """Réponse à une confirmation : « oui », « non » ou « autre ».

    Par mots entiers : avant, « ok » était cherché comme sous-chaîne. Une phrase qui
    n'est ni oui ni non vaut refus (la sécurité d'abord)."""
    t = _norm(text).strip(" .!?")
    if not t:
        return "autre"
    if _has_phrase(t, NO_PHRASES) or t.startswith("ne ") or " pas " in f" {t} ":
        return "non"
    if _has_phrase(t, YES_PHRASES):
        return "oui"
    return "autre"


def is_correction(text: str) -> bool:
    """« Non, on ne se trouve pas dans les téléchargements » : l'utilisateur conteste
    la réponse précédente (et n'a pas seulement dit « non »)."""
    t = _norm(text).strip(" .!?")
    return bool(CORRECTION_START.match(t)) and len(t.split()) >= 3


def is_noise(text: str) -> bool:
    """Phrase d'un seul mot hors des consignes connues (« Allait. ») : souvent une
    transcription ratée ; elle ne doit ni lancer une tâche ni valoir réponse."""
    t = _norm(text).strip(" .!?,")
    words = t.split()
    if len(words) != 1:
        return False
    w = words[0]
    if w in SHORT_COMMANDS or w in GREETINGS or _has_phrase(t, YES_PHRASES + NO_PHRASES):
        return False
    return not _has_action_verb(t)
