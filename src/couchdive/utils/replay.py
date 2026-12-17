"""Échanges enregistrés avec le modèle, et rejeu contre le serveur.

Avec `debug.save_steps: true`, chaque étape écrit dans `debug.dir/steps/` :
- `<date>-<tâche>-e<étape>.json` : messages envoyés (prompt système, texte avec
  l'état lu par Windows, les fenêtres et les éléments UIA), schéma imposé, réponse
  brute du modèle et objectif ;
- `<date>-<tâche>-e<étape>-<n>.jpg` : l'image exacte envoyée (taille réduite).

Rejouer un cas (même image, même texte) contre le serveur, plusieurs fois :
    uv run python -m couchdive.utils.replay logs/debug/steps/<fichier>.json --n 3
    .\\tasks.ps1 replay -File logs\\debug\\steps\\<fichier>.json
Utile pour comparer un prompt ou un modèle sur un cas réel, sans refaire la scène.
"""

from __future__ import annotations

import argparse
import base64
import json
import time
from pathlib import Path

PREFIX = "data:image/jpeg;base64,"


def save_exchange(directory: str | Path, task_id: str, step: int, messages: list[dict],
                  response_format: dict | None, raw: str, goal: str = "",
                  keep: int = 200) -> Path:
    d = Path(directory) / "steps"
    d.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{task_id}-e{step}"
    out_msgs = []
    n = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                url = (part.get("image_url") or {}).get("url", "") if isinstance(part, dict) else ""
                if url.startswith("data:image"):
                    n += 1
                    name = f"{stem}-{n}.jpg"
                    (d / name).write_bytes(base64.b64decode(url.split(",", 1)[1]))
                    parts.append({"type": "image_url", "image_url": {"url": f"file:{name}"}})
                else:
                    parts.append(part)
            out_msgs.append({**m, "content": parts})
        else:
            out_msgs.append(m)
    path = d / f"{stem}.json"
    path.write_text(json.dumps({"goal": goal, "task_id": task_id, "step": step,
                                "response_format": response_format, "raw": raw,
                                "messages": out_msgs}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    prune(d, keep)
    return path


def prune(d: Path, keep: int) -> None:
    """Garde les `keep` derniers échanges (et leurs images)."""
    if keep <= 0:
        return
    files = sorted(d.glob("*.json"))
    for old in files[:-keep]:
        for f in d.glob(old.stem + "*"):
            f.unlink(missing_ok=True)


def load_exchange(path: str | Path) -> dict:
    """Relit un échange ; les images redeviennent des URL data: prêtes à renvoyer."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    for m in data["messages"]:
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = part["image_url"]["url"]
                    if url.startswith("file:"):
                        img = (path.parent / url[5:]).read_bytes()
                        part["image_url"]["url"] = PREFIX + base64.b64encode(img).decode()
    return data


def latest(directory: str | Path) -> str:
    files = sorted((Path(directory) / "steps").glob("*.json"))
    return str(files[-1]) if files else ""


def user_text(data: dict) -> str:
    """Texte envoyé au modèle (sans les images), pour le lire tel quel."""
    out = []
    for m in data["messages"]:
        c = m.get("content")
        if isinstance(c, str):
            out.append(f"[{m['role']}] {c[:300]}…" if m["role"] == "system" else c)
        else:
            out += [p["text"] for p in c if isinstance(p, dict) and p.get("type") == "text"]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Rejoue une étape enregistrée contre le serveur.")
    ap.add_argument("file", nargs="?", default="",
                    help="fichier .json de logs/debug/steps (défaut : le plus récent)")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--url", default="", help="serveur (défaut : model.base_url)")
    ap.add_argument("--n", type=int, default=1, help="nombre de rejeux")
    ap.add_argument("--show", action="store_true", help="affiche le texte envoyé")
    args = ap.parse_args(argv)

    from couchdive.config import load_config
    from couchdive.model.client import ModelClient

    cfg = load_config(args.config)
    path = args.file or latest(cfg.debug.dir)
    if not path:
        raise SystemExit(f"Aucun échange enregistré dans {cfg.debug.dir}/steps "
                         "(debug.save_steps: true dans config.yaml).")
    print(f"Fichier : {path}")
    data = load_exchange(path)
    if args.show:
        print(user_text(data), "\n")
    print(f"Objectif : {data.get('goal', '')}")
    print(f"Réponse enregistrée : {data.get('raw', '')}\n")
    m = cfg.model
    client = ModelClient(args.url or m.base_url, m.name, m.temperature, m.max_tokens,
                         m.timeout_s, m.structured_output)
    for k in range(args.n):
        raw, dt = client.complete(data["messages"], response_format=data.get("response_format"))
        print(f"Rejeu {k + 1} ({dt:.1f} s) : {raw}")


if __name__ == "__main__":
    main()
