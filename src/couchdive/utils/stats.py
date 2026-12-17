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


def summarize(tasks: list[dict], steps: list[dict]) -> dict:
    """Chiffres clés (pur, testé)."""
    actions = [t for t in tasks if t.get("outcome") != "say"]   # les réponses ne comptent pas
    outcomes = Counter(t.get("outcome") or "?" for t in tasks)
    done = sum(1 for t in actions if t.get("outcome") == "done")
    per_action: dict[str, dict] = {}
    groups: dict[str, list[dict]] = defaultdict(list)
    for s in steps:
        groups[s.get("action") or "?"].append(s)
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
    }


def main() -> None:
    from couchdive.config import load_config

    ap = argparse.ArgumentParser(description="Résumé de logs/tasks.csv et logs/steps.csv")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()
    cfg = load_config(args.config)
    r = summarize(_read(Path(cfg.metrics.tasks_csv_path)), _read(Path(cfg.metrics.csv_path)))
    rate = "—" if r["success_rate"] is None else f"{r['success_rate']:.0%}"
    print(f"Tâches : {r['tasks']} (dont {r['action_tasks']} avec actions) ; "
          f"terminées par done : {rate}")
    print("Issues : " + ", ".join(f"{k} {v}" for k, v in sorted(r["outcomes"].items())))
    print("\nAction          n    ok   total_s  model_s  settle_s  (médianes)")
    for name, a in r["per_action"].items():
        print(f"{name:<14}{a['n']:>4}{a['ok']:>6}{a['total_s'] or 0:>10}"
              f"{a['model_s'] or 0:>9}{a['settle_s'] or 0:>10}")
    if r["observed"]:
        print("\nRésultat observé après les actions : "
              + ", ".join(f"{k} {v}" for k, v in sorted(r["observed"].items())))


if __name__ == "__main__":
    main()
