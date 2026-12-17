"""Résumé des journaux : taux de réussite par tâche et latence par action.

    uv run python -m couchdive.utils.stats           (ou tasks.ps1 stats)

Lit `logs/tasks.csv` (une ligne par tâche) et `logs/steps.csv` (une ligne par
étape). « Réussie » veut dire que le modèle a terminé par `done` : c'est ce qu'il
affirme, pas une vérification. Pour comparer deux réglages, rejoue le même banc
de tâches (docs/FIABILITE.md) et note toi-même les échecs que le modèle n'a pas vus.
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# Lignes de steps.csv qui ne sont PAS des actions exécutées : réponse du modèle
# refusée ou redemandée avant toute action. Leur colonne ok vaut toujours False.
NOT_EXECUTED = {
    "parse_error": "réponse illisible (pas de JSON valide)",
    "intent_mismatch": "« repondre » annoncé mais action proposée : non exécutée",
    "duplicate": "mêmes coordonnées que le clic précédent pour une autre cible",
    "done_sans_preuve": "« déjà fait » affirmé sans action ni preuve : redemandé",
    "cible_differente": "point tombé sur un autre élément que la cible annoncée",
    "contradiction": "réponse contredite par la liste des fenêtres : redemandée",
    "terminal_agent": "touches ou clic qui seraient allés dans le terminal de l'agent",
    "toggle_guard": "même action juste après un changement (bascule) : redemandée",
    "noeffect_guard": "même clic juste après un clic sans effet : autre cible demandée",
}

# Colonnes ajoutées avec l'attente de stabilité : absentes d'un journal plus ancien.
NEW_STEP_COLUMNS = ("observed", "error")


def summarize(tasks: list[dict], steps: list[dict]) -> dict:
    """Chiffres clés (pur, testé).

    `per_action` ne compte que les actions exécutées ; `not_executed` les réponses
    refusées ou redemandées ; `errors` les causes d'échec les plus fréquentes."""
    actions = [t for t in tasks if t.get("outcome") != "say"]   # les réponses ne comptent pas
    outcomes = Counter(t.get("outcome") or "?" for t in tasks)
    done = sum(1 for t in actions if t.get("outcome") == "done")
    per_action: dict[str, dict] = {}
    groups: dict[str, list[dict]] = defaultdict(list)
    skipped: Counter = Counter()
    errors: Counter = Counter()
    for s in steps:
        name = s.get("action") or "?"
        if name in NOT_EXECUTED:
            skipped[name] += 1
            continue
        groups[name].append(s)
        if s.get("error"):
            errors[s["error"].split(" ; ")[0][:80]] += 1
    for name, rows in sorted(groups.items()):
        def med(col):
            vals = [v for v in (_num(r.get(col)) for r in rows) if v is not None]
            return round(median(vals), 3) if vals else None
        per_action[name] = {
            "n": len(rows),
            "ok": sum(1 for r in rows if str(r.get("ok")).lower() == "true"),
            "total_s": med("total_s"), "model_s": med("model_s"), "settle_s": med("settle_s"),
        }
    observed = Counter(s.get("observed") for s in steps if s.get("observed"))
    return {
        "tasks": len(tasks),
        "action_tasks": len(actions),
        "success_rate": round(done / len(actions), 3) if actions else None,
        "outcomes": dict(outcomes),
        "per_action": per_action,
        "observed": dict(observed),
        "not_executed": dict(skipped),
        "errors": dict(errors.most_common(5)),
        "uia_status": dict(Counter((s.get("uia_status") or "?").split(":")[0]
                                   for s in steps if "uia_status" in s)),
        "clicks_on_element": _on_element(steps),
        "old_steps_format": bool(steps) and not all(c in steps[0] for c in NEW_STEP_COLUMNS),
    }


def _on_element(steps: list[dict]) -> tuple[int, int] | None:
    """(clics qui tombent sur un élément UIA, clics exécutés) ; None sans colonne hit."""
    clicks = [s for s in steps if s.get("action") in ("click", "double_click")
              and "hit" in s and str(s.get("ok")).lower() == "true"]
    if not clicks:
        return None
    return sum(1 for s in clicks if s.get("hit")), len(clicks)


def since(rows: list[dict], start: str) -> list[dict]:
    """Lignes dont la date (colonne ts, « AAAA-MM-JJ HH:MM:SS ») est >= `start`.
    `start` peut être tronqué : « 2026-12-17 16:35 » ou « 2026-12-17 »."""
    return [r for r in rows if (r.get("ts") or "") >= start] if start else rows


def examples(tasks: list[dict], outcome: str, n: int = 6) -> list[str]:
    """Dernières phrases des tâches terminées par `outcome` (pour comprendre pourquoi)."""
    return [t.get("goal", "")[:80] for t in tasks if t.get("outcome") == outcome][-n:]


def main() -> None:
    from couchdive.config import load_config

    ap = argparse.ArgumentParser(description="Résumé de logs/tasks.csv et logs/steps.csv")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--since", default="", metavar="'AAAA-MM-JJ HH:MM'",
                    help="ne compte que les lignes à partir de cette date (ex. après une mise à jour)")
    args = ap.parse_args()
    cfg = load_config(args.config)
    tasks_path = Path(cfg.metrics.tasks_csv_path)
    tasks = since(_read(tasks_path), args.since)
    r = summarize(tasks, since(_read(Path(cfg.metrics.csv_path)), args.since))
    if args.since:
        print(f"Depuis {args.since}.")
    if not tasks_path.exists():
        print(f"{tasks_path} absent : aucune tâche lancée depuis la mise à jour. Lance "
              "l'agent (tasks.ps1 run), fais quelques tâches, puis relance stats.")
    if r["old_steps_format"]:
        print(f"{cfg.metrics.csv_path} vient d'une version antérieure (sans résultat observé "
              "ni cause d'échec) : il sera archivé au prochain lancement de l'agent.")
    rate = "—" if r["success_rate"] is None else f"{r['success_rate']:.0%}"
    print(f"Tâches : {r['tasks']} (dont {r['action_tasks']} avec actions) ; "
          f"terminées par done : {rate}")
    print("Issues : " + ", ".join(f"{k} {v}" for k, v in sorted(r["outcomes"].items())))
    print("\nActions exécutées (ok = exécutée sans erreur ; ne dit pas si elle a réussi)")
    print("Action          n    ok   total_s  model_s  settle_s  (médianes)")
    for name, a in r["per_action"].items():
        print(f"{name:<14}{a['n']:>4}{a['ok']:>6}{a['total_s'] or 0:>10}"
              f"{a['model_s'] or 0:>9}{a['settle_s'] or 0:>10}")
    if r["uia_status"]:
        print("\nLecture UIA par étape : "
              + ", ".join(f"{k} {v}" for k, v in sorted(r["uia_status"].items())))
    if r["clicks_on_element"]:
        on, total = r["clicks_on_element"]
        print(f"Clics tombés sur un élément UIA : {on}/{total} "
              "(les autres : à côté, ou zone sans accessibilité)")
    if r["errors"]:
        print("\nCauses d'échec : " + " ; ".join(f"{k} ({v})" for k, v in r["errors"].items()))
    if r["not_executed"]:
        print("\nRéponses non exécutées :")
        for k, v in sorted(r["not_executed"].items()):
            print(f"  {k:<16}{v:>4}  {NOT_EXECUTED[k]}")
    for outcome, label in (("loop", "en boucle"), ("say", "finies par une simple réponse")):
        ex = examples(tasks, outcome)
        if ex:
            print(f"\nDernières tâches {label} :")
            for g in ex:
                print(f"  - {g}")
    if r["observed"]:
        print("\nRésultat observé après les actions : "
              + ", ".join(f"{k} {v}" for k, v in sorted(r["observed"].items())))


if __name__ == "__main__":
    main()
