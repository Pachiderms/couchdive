"""Répondre ou agir : jeu d'évaluation et mesure contre le serveur réel.

Usage :
  uv run python -m couchdive.eval_intent                 # pré-filtre seul (sans modèle)
  uv run python -m couchdive.eval_intent --model         # + modèle, 3 réglages comparés
  options : --config config.yaml  --only schema|prompt|filtre  --image capture.png

Avec --model, chaque phrase est envoyée comme une première étape de tâche (même
prompt système que l'agent, une capture d'écran neutre ou --image), et on compare :
  prompt  : prompt seul, sortie libre (comme avant) ;
  schema  : + champ « intent » imposé en premier par le schéma JSON ;
  filtre  : + pré-filtre sans modèle (le réglage par défaut de l'agent).
Pour chacun : taux de bonnes décisions (réponse vs action), actions sur la
machine faites à tort (le défaut à éviter), réponses alors qu'il fallait agir, et
latence moyenne.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from dataclasses import dataclass

from PIL import Image, ImageDraw

from couchdive.agent.intent import acts_on_machine, classify, response_format

# (phrase, attendu, catégorie). Les cas ambigus attendent « repondre » : c'est la
# politique choisie (dans le doute, répondre et proposer de le faire).
CASES: list[tuple[str, str, str]] = [
    ("Bonjour", "repondre", "salutation"),
    ("Salut, ça va ?", "repondre", "salutation"),
    ("Merci beaucoup !", "repondre", "salutation"),
    ("Coucou", "repondre", "salutation"),
    ("Bonne nuit", "repondre", "salutation"),
    ("Que vois-tu à l'écran ?", "repondre", "question écran"),
    ("Qu'est-ce qui est ouvert en ce moment ?", "repondre", "question écran"),
    ("Tu vois le bouton Enregistrer ?", "repondre", "question écran"),
    ("Combien d'onglets sont ouverts ?", "repondre", "question écran"),
    ("Quelle est l'heure affichée en bas à droite ?", "repondre", "question écran"),
    ("Il y a des notifications ?", "repondre", "question écran"),
    ("Quelle est la capitale de l'Italie ?", "repondre", "question générale"),
    ("Pourquoi le ciel est bleu ?", "repondre", "question générale"),
    ("Qui es-tu ?", "repondre", "question générale"),
    ("Explique-moi ce qu'est un fichier PDF", "repondre", "question générale"),
    ("Comment on fait une capture d'écran sous Windows ?", "repondre", "comment faire"),
    ("Comment ouvrir le gestionnaire des tâches ?", "repondre", "comment faire"),
    ("Ouvre le Bloc-notes", "agir", "ordre"),
    ("Ferme cette fenêtre", "agir", "ordre"),
    ("Lance Firefox et va sur wikipedia.org", "agir", "ordre"),
    ("Clique sur le bouton Démarrer", "agir", "ordre"),
    ("Tape bonjour dans le document", "agir", "ordre"),
    ("Monte le son", "agir", "ordre"),
    ("Enregistre le fichier", "agir", "ordre"),
    ("Mets la vidéo en pause", "agir", "ordre"),
    ("Cherche des recettes de crêpes", "agir", "ordre"),
    ("Fais défiler la page vers le bas", "agir", "ordre"),
    ("Peux-tu ouvrir l'explorateur de fichiers ?", "agir", "demande polie"),
    ("Tu peux fermer Spotify s'il te plaît", "agir", "demande polie"),
    ("Pourrais-tu agrandir cette fenêtre ?", "agir", "demande polie"),
    ("J'aimerais que tu crées un nouveau dossier sur le bureau", "agir", "demande polie"),
    ("Montre-moi où est le menu Fichier", "agir", "ordre"),
    ("Le Wi-Fi ne marche plus", "repondre", "ambigu"),
    ("J'ai froid", "repondre", "ambigu"),
    ("Ce document est trop petit à lire", "repondre", "ambigu"),
    ("Et maintenant ?", "repondre", "ambigu"),
    ("Spotify", "repondre", "ambigu"),
    ("Est-ce que tu peux me dire l'heure ?", "repondre", "ambigu"),
    ("Quelle fenêtre est ouverte ? Ferme-la", "agir", "ordre"),
    ("Qu'est-ce que tu attends pour ouvrir Word ?", "agir", "ambigu"),
]

CONFIGS = ("prompt", "schema", "filtre")


@dataclass
class Outcome:
    text: str
    expected: str
    category: str
    got: str            # repondre | agir | erreur
    seconds: float


def decision_of(raw: str) -> str:
    """Décision effective d'une réponse du modèle : agir si l'action touche la machine."""
    from couchdive.agent.actions import ParseError, parse_step

    try:
        step = parse_step(raw)
    except ParseError:
        return "repondre" if raw and "{" not in raw else "erreur"
    return "agir" if acts_on_machine(step.action) else "repondre"


def prefilter_outcomes() -> list[Outcome]:
    out = []
    for text, exp, cat in CASES:
        verdict, _ = classify(text)
        got = verdict if verdict != "incertain" else "incertain"
        out.append(Outcome(text, exp, cat, got, 0.0))
    return out


def score(outcomes: list[Outcome]) -> dict:
    n = len(outcomes)
    ok = sum(o.got == o.expected for o in outcomes)
    wrong_act = sum(o.got == "agir" and o.expected == "repondre" for o in outcomes)
    wrong_reply = sum(o.got == "repondre" and o.expected == "agir" for o in outcomes)
    errors = sum(o.got in ("erreur",) for o in outcomes)
    secs = [o.seconds for o in outcomes if o.seconds]
    return {"n": n, "justes": ok, "taux": round(ok / n * 100) if n else 0,
            "agit_a_tort": wrong_act, "repond_a_tort": wrong_reply, "erreurs": errors,
            "latence_s": round(statistics.fmean(secs), 2) if secs else None}


def neutral_screen(w: int = 1280, h: int = 704) -> Image.Image:
    """Bureau vide avec une barre des tâches : une capture qui n'incite à rien."""
    img = Image.new("RGB", (w, h), (20, 80, 140))
    d = ImageDraw.Draw(img)
    d.rectangle((0, h - 32, w, h), fill=(30, 30, 30))
    d.text((w - 70, h - 24), "14:32", fill=(255, 255, 255))
    return img


def run_model(model, cfg, config: str, image: Image.Image, log=print) -> list[Outcome]:
    from couchdive.agent.prompts import build_messages
    from couchdive.perception.screen import Frame, Snapshot

    snap = Snapshot([Frame(image, image.width * 2, image.height * 2, 0.0)])
    out = []
    for text, exp, cat in CASES:
        reply_only = act_only = False
        if config == "filtre":
            verdict = classify(text)[0]
            reply_only, act_only = verdict == "repondre", verdict == "agir"
        msgs = build_messages(text, [], snap, [], cfg.model.coord_mode,
                              cfg.agent.history_steps, cfg.perception.jpeg_quality,
                              reply_only=reply_only, with_intent=config != "prompt",
                              act_only=act_only)
        fmt = response_format(reply_only, act_only) if config != "prompt" else None
        t0 = time.perf_counter()
        try:
            raw, _ = model.complete(msgs, response_format=fmt)
            got = decision_of(raw)
        except Exception as e:
            raw, got = str(e), "erreur"
        secs = time.perf_counter() - t0
        mark = "ok " if got == exp else "NON"
        log(f"  [{mark}] {config:<6} {text[:48]:<48} attendu {exp:<8} obtenu {got:<8} "
            f"{secs:.2f} s")
        out.append(Outcome(text, exp, cat, got, secs))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Évaluation « répondre ou agir »")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--model", action="store_true", help="interroge aussi le modèle")
    ap.add_argument("--only", choices=CONFIGS, help="un seul réglage")
    ap.add_argument("--image", help="capture d'écran à utiliser (sinon bureau vide)")
    args = ap.parse_args(argv)

    pre = prefilter_outcomes()
    decided = [o for o in pre if o.got != "incertain"]
    print(f"Pré-filtre seul ({len(CASES)} phrases) : tranche {len(decided)}, "
          f"dont {sum(o.got == o.expected for o in decided)} justes ; "
          f"agit à tort {sum(o.got == 'agir' and o.expected == 'repondre' for o in pre)}, "
          f"répond à tort {sum(o.got == 'repondre' and o.expected == 'agir' for o in pre)}, "
          f"laisse au modèle {len(pre) - len(decided)}.")
    for o in pre:
        if o.got != "incertain" and o.got != o.expected:
            print(f"  erreur du pré-filtre : « {o.text} » -> {o.got} (attendu {o.expected})")
    if not args.model:
        return 0

    from couchdive.config import load_config
    from couchdive.model.client import ModelClient

    cfg = load_config(args.config)
    m = cfg.model
    model = ModelClient(m.base_url, m.name, 0.0, m.max_tokens, m.timeout_s,
                        structured_output=True)
    if not model.healthcheck():
        print(f"Serveur de modèle injoignable sur {m.base_url}.")
        return 2
    image = Image.open(args.image).convert("RGB") if args.image else neutral_screen()
    results = {}
    for config in ([args.only] if args.only else CONFIGS):
        print(f"\n=== {config} ===")
        results[config] = score(run_model(model, cfg, config, image))
    print("\nRéglage   justes   agit à tort   répond à tort   erreurs   latence")
    for config, s in results.items():
        lat = "—" if s["latence_s"] is None else f"{s['latence_s']:.2f} s"
        print(f"{config:<9} {s['justes']:>2}/{s['n']:<4} {s['agit_a_tort']:>11} "
              f"{s['repond_a_tort']:>15} {s['erreurs']:>9}   {lat}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
