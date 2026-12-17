"""Répondre ou agir : jeu d'évaluation et mesure contre le serveur réel.

Usage :
  uv run python -m couchdive.eval_intent                 # pré-filtre seul (sans modèle)
  uv run python -m couchdive.eval_intent --model         # + modèle, 3 réglages comparés
  options : --config config.yaml  --only schema|prompt|filtre  --image capture.png
            --bureau-vide (ancienne capture, sans fenêtre ouverte)

Avec --model, chaque phrase est envoyée comme une première étape de tâche (même
prompt système que l'agent, une capture d'écran de test ou --image), et on compare :
  prompt  : prompt seul, sortie libre (comme avant) ;
  schema  : + champ « intent » imposé en premier par le schéma JSON ;
  filtre  : + pré-filtre sans modèle (le réglage par défaut de l'agent).
Pour chacun : taux de bonnes décisions (réponse vs action), actions sur la
machine faites à tort (le défaut à éviter), réponses alors qu'il fallait agir, et
latence moyenne. « fin » : le modèle a choisi done (« déjà fait » ou « impossible »)
au lieu d'agir ; ce n'est ni une action ni une réponse, compté à part. Le texte
renvoyé (say ou summary) s'affiche à côté de chaque erreur.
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
    got: str            # repondre | agir | fin | erreur
    seconds: float


def decision_of(raw: str) -> str:
    """Décision effective d'une réponse du modèle : agir si l'action touche la machine,
    fin si le modèle a terminé sans agir (done)."""
    from couchdive.agent.actions import ParseError, parse_step

    try:
        step = parse_step(raw)
    except ParseError:
        return "repondre" if raw and "{" not in raw else "erreur"
    if acts_on_machine(step.action):
        return "agir"
    return "fin" if step.action.type == "done" else "repondre"


def said_text(raw: str) -> str:
    """Texte renvoyé par le modèle (say, summary de done) ou début de la réponse brute."""
    from couchdive.agent.actions import ParseError, parse_step

    try:
        a = parse_step(raw).action
    except ParseError:
        return raw.replace("\n", " ")[:80]
    return getattr(a, "text", None) or getattr(a, "summary", None) or a.type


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
    ended = sum(o.got == "fin" and o.expected == "agir" for o in outcomes)
    secs = [o.seconds for o in outcomes if o.seconds]
    return {"n": n, "justes": ok, "taux": round(ok / n * 100) if n else 0,
            "agit_a_tort": wrong_act, "repond_a_tort": wrong_reply, "fin_sans_agir": ended,
            "erreurs": errors,
            "latence_s": round(statistics.fmean(secs), 2) if secs else None}


def neutral_screen(w: int = 1280, h: int = 704) -> Image.Image:
    """Bureau vide avec une barre des tâches : une capture qui n'incite à rien."""
    img = Image.new("RGB", (w, h), (20, 80, 140))
    d = ImageDraw.Draw(img)
    d.rectangle((0, h - 32, w, h), fill=(30, 30, 30))
    d.text((w - 70, h - 24), "14:32", fill=(255, 255, 255))
    return img


def window_screen(w: int = 1280, h: int = 704) -> Image.Image:
    """Bureau avec une fenêtre ordinaire au premier plan (texte long, barre de
    défilement) : comme en usage réel, « cette fenêtre » et « la page » existent.
    Rien n'y incite à une action précise."""
    from couchdive.calibrate import _font, strip_accents

    font, accents = _font(14)
    fix = (lambda t: t) if accents else strip_accents   # pas de « é » en carré
    img = neutral_screen(w, h)
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = 140, 60, w - 220, h - 90
    d.rectangle((x0, y0, x1, y1), fill=(255, 255, 255), outline=(90, 90, 90))
    d.rectangle((x0, y0, x1, y0 + 30), fill=(235, 235, 235))
    d.text((x0 + 12, y0 + 7), fix("Notes de réunion.txt - Bloc-notes"), font=font, fill=(0, 0, 0))
    for i, sym in enumerate(("_", "[]", "X")):                  # réduire, agrandir, fermer
        d.text((x1 - 110 + i * 38, y0 + 7), sym, font=font, fill=(0, 0, 0))
    d.text((x0 + 12, y0 + 38), "Fichier   Modifier   Affichage", font=font, fill=(0, 0, 0))
    d.rectangle((x1 - 16, y0 + 60, x1, y1), fill=(240, 240, 240))   # barre de défilement
    d.rectangle((x1 - 14, y0 + 64, x1 - 2, y0 + 140), fill=(160, 160, 160))
    line = "Point {n} : relire le budget, préparer la démo, envoyer le compte rendu."
    for n, y in enumerate(range(y0 + 70, y1 - 14, 22), start=1):
        d.text((x0 + 16, y), fix(line.format(n=n)), font=font, fill=(30, 30, 30))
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
        why = "" if got == exp else f"  « {said_text(raw)[:70]} »"
        log(f"  [{mark}] {config:<6} {text[:48]:<48} attendu {exp:<8} obtenu {got:<8} "
            f"{secs:.2f} s{why}")
        out.append(Outcome(text, exp, cat, got, secs))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Évaluation « répondre ou agir »")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--model", action="store_true", help="interroge aussi le modèle")
    ap.add_argument("--only", choices=CONFIGS, help="un seul réglage")
    ap.add_argument("--image", help="capture d'écran à utiliser (sinon fenêtre de test)")
    ap.add_argument("--bureau-vide", action="store_true",
                    help="bureau sans fenêtre (capture des mesures du 17/12)")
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
    if args.image:
        image = Image.open(args.image).convert("RGB")
    else:
        image = neutral_screen() if args.bureau_vide else window_screen()
    results = {}
    for config in ([args.only] if args.only else CONFIGS):
        print(f"\n=== {config} ===")
        results[config] = score(run_model(model, cfg, config, image))
    print("\nRéglage   justes   agit à tort   répond à tort   fin sans agir   erreurs   latence")
    for config, s in results.items():
        lat = "—" if s["latence_s"] is None else f"{s['latence_s']:.2f} s"
        print(f"{config:<9} {s['justes']:>2}/{s['n']:<4} {s['agit_a_tort']:>11} "
              f"{s['repond_a_tort']:>15} {s['fin_sans_agir']:>15} {s['erreurs']:>9}   {lat}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
