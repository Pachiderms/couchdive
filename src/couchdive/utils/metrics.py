"""Journal CSV des latences par étape — indispensable pour comparer modèles et réglages."""

from __future__ import annotations

import csv
import time
from pathlib import Path

FIELDS = ["ts", "task_id", "step", "capture_s", "uia_s", "model_s", "exec_s",
          "settle_s", "total_s", "action", "decision", "ok", "screens", "zoom_s",
          "target_source"]


class Metrics:
    def __init__(self, csv_path: str):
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


class Timer:
    def __init__(self):
        self.t = time.perf_counter()

    def lap(self) -> float:
        now = time.perf_counter()
        dt, self.t = now - self.t, now
        return round(dt, 3)
