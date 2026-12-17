"""Ouvrir un dossier dans l'Explorateur sans viser ni taper.

Constaté le 17/12 : pour « va dans les téléchargements », l'agent essayait ctrl+l puis
« shell:downloads » (touches perdues si le focus n'avait pas changé), Win+R, ou
cherchait « Téléchargements » dans la barre d'adresse de Firefox. L'action
`open_folder` ouvre le dossier directement : elle réutilise une fenêtre de
l'Explorateur déjà ouverte (Shell.Application, sans en ouvrir une 5e), sinon lance
`explorer.exe`. Elle n'ouvre que des DOSSIERS : jamais de fichier ni de programme.

La résolution du nom et la vérification sont pures (testées sous Linux) ; l'ouverture
passe par Windows (comtypes, déjà installé avec pywinauto).
"""

from __future__ import annotations

import os
import re
import unicodedata

# Dossiers connus : noms dits (sans accents, minuscules) -> (cible shell:, nom affiché
# par l'Explorateur en français)
KNOWN = {
    "telechargements": ("shell:Downloads", "Téléchargements"),
    "telechargement": ("shell:Downloads", "Téléchargements"),
    "downloads": ("shell:Downloads", "Téléchargements"),
    "documents": ("shell:Personal", "Documents"),
    "mes documents": ("shell:Personal", "Documents"),
    "bureau": ("shell:Desktop", "Bureau"),
    "desktop": ("shell:Desktop", "Bureau"),
    "images": ("shell:My Pictures", "Images"),
    "photos": ("shell:My Pictures", "Images"),
    "musique": ("shell:My Music", "Musique"),
    "videos": ("shell:My Video", "Vidéos"),
    "video": ("shell:My Video", "Vidéos"),
    "accueil": ("shell:::{f874310e-b6b7-47dc-bc84-b9e6b38f5903}", "Accueil"),
    "explorateur": ("shell:::{f874310e-b6b7-47dc-bc84-b9e6b38f5903}", "Accueil"),
    "explorateur de fichiers": ("shell:::{f874310e-b6b7-47dc-bc84-b9e6b38f5903}", "Accueil"),
    "ce pc": ("shell:MyComputerFolder", "Ce PC"),
    "poste de travail": ("shell:MyComputerFolder", "Ce PC"),
    "corbeille": ("shell:RecycleBinFolder", "Corbeille"),
}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFD", (text or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[«»\"'’]", " ", t)
    t = re.sub(r"^(le |la |les |l |dossier |mes |mon |ma )+", "", t.strip())
    return re.sub(r"\s+", " ", t).strip(" .")


def resolve_folder(name: str) -> tuple[str, str, str]:
    """(cible, nom affiché, erreur). Nom connu ou chemin absolu (vérifié à l'ouverture)."""
    raw = (name or "").strip().strip('"')
    if not raw:
        return "", "", "dossier non précisé"
    key = _norm(raw)
    if key in KNOWN:
        target, label = KNOWN[key]
        return target, label, ""
    for k, (target, label) in KNOWN.items():
        if re.search(rf"\b{re.escape(k)}\b", key):
            return target, label, ""
    if re.match(r"^[a-zA-Z]:[\\/]", raw) or raw.startswith("\\\\"):
        label = raw.rstrip("\\/").replace("/", "\\").split("\\")[-1] or raw
        return raw, label, ""
    return "", "", (f"dossier inconnu « {raw} » : donne un dossier connu (Téléchargements, "
                    "Documents, Bureau, Images, Musique, Vidéos) ou un chemin complet")


def folder_outcome(label: str, wins: list) -> tuple[bool, str]:
    """Vérifie dans la liste des fenêtres qu'un Explorateur montre le dossier."""
    want = _norm(label)
    for w in wins:
        if (getattr(w, "process", "") or "").lower() == "explorer.exe" and want in _norm(w.title):
            return True, f"Explorateur ouvert sur « {w.title[:60]} »"
    titles = ", ".join(f"« {w.title[:30]} »" for w in wins
                       if (getattr(w, "process", "") or "").lower() == "explorer.exe")
    return False, (f"aucun Explorateur sur « {label} »"
                   + (f" (Explorateur : {titles})" if titles else " (aucun Explorateur ouvert)"))


class FolderOpener:
    """Ouvre un dossier : fenêtre d'Explorateur existante d'abord, sinon explorer.exe."""

    def open(self, target: str, prefer_hwnds: list[int] | None = None) -> str:
        """Renvoie "navigue" (fenêtre réutilisée) ou "nouvelle" ; lève une erreur sinon."""
        if not target.startswith("shell:") and not os.path.isdir(target):
            raise ValueError(f"« {target} » n'est pas un dossier existant")
        hwnd = self._navigate_existing(target, prefer_hwnds or [])
        if hwnd:
            from couchdive.control.windows import WindowManager, WinInfo

            WindowManager().apply("focus", WinInfo(hwnd=hwnd, title=""))
            return "navigue"
        import subprocess

        subprocess.Popen(["explorer.exe", target])
        return "nouvelle"

    @staticmethod
    def _navigate_existing(target: str, prefer: list[int]) -> int:
        try:
            import comtypes.client  # Windows uniquement (installé avec pywinauto)

            shell = comtypes.client.CreateObject("Shell.Application")
            wins = shell.Windows()
            found = []
            for k in range(wins.Count):
                w = wins.Item(k)
                if w is None:
                    continue
                try:
                    if str(w.FullName).lower().endswith("explorer.exe"):
                        found.append((int(w.HWND), w))
                except Exception:
                    continue
            if not found:
                return 0
            rank = {h: i for i, h in enumerate(prefer)}
            found.sort(key=lambda hw: rank.get(hw[0], len(rank)))
            hwnd, w = found[0]
            dest = target
            try:            # chemin réel du dossier connu (Navigate2 le comprend toujours)
                ns = shell.Namespace(target)
                if ns is not None and ns.Self.Path and os.path.isdir(ns.Self.Path):
                    dest = ns.Self.Path
            except Exception:
                pass
            w.Navigate2(dest)
            return hwnd
        except Exception as e:
            print(f"[dossiers] fenêtre existante non réutilisée : {e}", flush=True)
            return 0
