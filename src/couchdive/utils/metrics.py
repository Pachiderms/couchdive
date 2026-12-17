"""Journal CSV des latences par étape — indispensable pour comparer modèles et réglages."""

from __future__ import annotations

import csv
import time
from pathlib import Path

FIELDS = ["ts", "task_id", "step", "capture_s", "uia_s", "model_s", "exec_s",
          "settle_s", "total_s", "action", "decision", "ok", "screens", "zoom_s",
          "target_source", "win_s", "observed", "changed_frac", "settled", "error",
          "uia_n", "uia_status", "hit", "media_s", "text_n"]

# Une ligne par tâche : outcome = done (le modèle dit avoir fini), say (réponse),
# stop (arrêt demandé), loop (tourne en rond), max_steps, blocked (garde-fou),
# parse (réponses illisibles), intent (n'a pas osé agir), error.
TASK_FIELDS = ["ts", "task_id", "goal", "outcome", "steps", "actions", "failed_actions",
               "total_s", "message"]


class CsvLog:
    """CSV à colonnes fixes ; si les colonnes ont changé, l'ancien fichier est gardé à part."""

    def __init__(self, csv_path: str, fields: list[str]):
        self.path = Path(csv_path)
        self.fields = fields
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self._header() != fields:
            old = self.path.with_name(f"{self.path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.csv")
            self.path.rename(old)
        if not self.path.exists():
            with self.path.open("w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fields).writeheader()

    def _header(self) -> list[str]:
        with self.path.open(newline="", encoding="utf-8") as f:
            return next(csv.reader(f), [])

    def write(self, row: dict) -> None:
        row.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
        with self.path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, self.fields, extrasaction="ignore").writerow(row)


class Metrics:
    def __init__(self, csv_path: str, tasks_csv_path: str | None = None):
        self.tasks = CsvLog(tasks_csv_path, TASK_FIELDS) if tasks_csv_path else None
        self.path = Path(csv_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self._header() != FIELDS:
            # Colonnes changées depuis le dernier lancement : on garde l'ancien journal
            # à part plutôt que de mélanger deux formats dans le même fichier.
            old = self.path.with_name(f"{self.path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.csv")
            self.path.rename(old)
        if not self.path.exists():
            with self.path.open("w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, FIELDS).writeheader()

    def _header(self) -> list[str]:
        with self.path.open(newline="", encoding="utf-8") as f:
            return next(csv.reader(f), [])

    def log(self, **row) -> None:
        row.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
        with self.path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, FIELDS, extrasaction="ignore").writerow(row)

    def log_task(self, **row) -> None:
        if self.tasks is not None:
            self.tasks.write(row)


class Timer:
    def __init__(self):
        self.t = time.perf_counter()

    def lap(self) -> float:
        now = time.perf_counter()
        dt, self.t = now - self.t, now
        return round(dt, 3)
