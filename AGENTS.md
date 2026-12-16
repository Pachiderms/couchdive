# AGENTS.md — CouchDive

Consignes pour les agents de code qui travaillent sur ce dépôt.
Réponds en français, de façon concise.

## Le projet

CouchDive est un agent local qui pilote un PC Windows à la voix, inspiré de
Skydive d'OpenAI. Approche retenue (« plan 2 ») : à chaque étape, une capture
d'écran **et** la liste des éléments cliquables tirée de l'arbre d'accessibilité
Windows (UIA) sont envoyées à un modèle vision-langage local, qui renvoie une
action en JSON.

Boucle d'une étape : capture + éléments UIA → modèle → JSON d'action →
garde-fous → affichage de la cible → exécution → attente de stabilité.
La capture suivante sert de vérification.

## Contraintes non négociables

- **Matériel cible** : i5-12600KF (pas de GPU intégré), RTX 4070 Super 12 Go,
  32 Go DDR5, Windows. Tout choix de modèle doit tenir dans **≈ 10 Go de VRAM**
  au total (voir `docs/VRAM_BUDGET.md`). Pas de 32B, pas de déport en RAM.
- **Budget 0 €** : local et open source uniquement, aucune API cloud payante.
- **Pile** : Python + uv, llama.cpp (`llama-server`, GGUF + mmproj), modèle
  d'interface 7–8B (GUI-Owl-1.5, UI-TARS-1.5), faster-whisper, dxcam,
  pywinauto, pynput, overlay PyQt6.
- **La sécurité passe avant la vitesse.** Ne jamais affaiblir :
  - l'arrêt d'urgence par **double Échap** (`control/safety.py`, `KillSwitch`) ;
  - la **confirmation** avant d'envoyer, supprimer, payer (`SafetyGate`,
    `safety.confirm_keywords`, drapeau `risky`) ;
  - l'interdiction de **saisir un mot de passe** ou un numéro de carte
    (règle du prompt système + liste noire des gestionnaires de mots de passe).
  Toute modification de ces mécanismes doit être signalée explicitement dans la PR.

## État du dépôt

Le code de départ est le squelette **skylocal** (paquet Python `skylocal`,
commande `skylocal`). Le nom du paquet n'a pas encore été renommé en CouchDive :
ne le renomme pas sans qu'on te le demande.

```
src/skylocal/
  main.py               threads, assemblage des composants, DPI awareness
  config.py             schéma pydantic de config.yaml
  agent/loop.py         boucle principale (percevoir → décider → garde-fous → agir)
  agent/actions.py      schéma JSON des actions + parse_step()
  agent/prompts.py      prompt système et messages multimodaux
  perception/screen.py  capture dxcam, redimensionnement, détection de stabilité
  perception/uia.py     éléments cliquables de la fenêtre active (pywinauto)
  model/client.py       client llama-server (API compatible OpenAI)
  control/executor.py   souris / clavier (pynput)
  control/coords.py     conversion coordonnées modèle → écran (fonction pure)
  control/safety.py     double Échap, confirmations, listes blanche/noire
  voice/stt.py          micro → VAD → faster-whisper
  voice/tts.py          synthèse vocale (pyttsx3 ou kokoro)
  ui/overlay.py         calque transparent PyQt6
  ui/null_bridge.py     remplaçant sans Qt (--no-overlay)
  utils/metrics.py      journal CSV des latences (logs/steps.csv)
config.yaml             réglages (modèle, perception, voix, sécurité…)
docs/VRAM_BUDGET.md     budget VRAM détaillé et leviers
scripts/                start_llama_server.ps1, check_vram.py
tests/                  tests pytest (sans matériel)
```

## Commandes

```bash
uv sync                          # dépendances (+ groupe dev : pytest)
uv run pytest -q                 # tests unitaires
```

Sur la machine Windows uniquement :

```powershell
.\scripts\start_llama_server.ps1   # terminal 1 : llama-server sur 127.0.0.1:8080
uv run skylocal                    # terminal 2 : voix + overlay
uv run skylocal --no-voice         # commandes tapées (débogage)
uv run skylocal --no-overlay       # sans Qt
python scripts/check_vram.py [--watch]
```

## Testé ou non testé : toujours le dire

Les agents tournent sous **Linux, sans GPU ni écran Windows**. La cible est
Windows. Dans chaque PR et chaque compte rendu, sépare clairement :

- **Testé ici** : ce qui a tourné réellement (ex. `uv run pytest -q`).
- **Non testé** : tout ce qui touche dxcam, pywinauto/UIA, `ctypes.windll`,
  le double Échap (filtre `win32_event_filter`), la DPI, l'overlay, le micro,
  le GPU et llama-server. Dis ce que la personne doit vérifier sur Windows.

Vérifié le 16/12/2026 sous Linux : `uv sync` installe tout (dxcam et pywinauto
sont ignorés hors Windows grâce aux marqueurs `sys_platform`) et
`uv run pytest -q` donne 8 tests réussis.

Pour qu'un test passe sous Linux, garde la logique pure séparée du matériel
(comme `control/coords.py` et `agent/actions.py`) et laisse les imports
Windows (`dxcam`, `pywinauto`, `ctypes.windll`) à l'intérieur des
constructeurs ou des fonctions, jamais en haut du module.

## Mesures

Chaque changement qui touche la boucle, le modèle ou la perception doit
pouvoir se mesurer :

- **Latence par action** : `utils/metrics.py` écrit `logs/steps.csv`
  (capture_s, uia_s, model_s, exec_s, settle_s, total_s). Ajoute une colonne
  plutôt que d'en supprimer une.
- **Taux de réussite** : pas encore mesuré par tâche (seul `ok` par étape
  existe). Toute comparaison de modèles doit le donner sur un banc de tâches
  fixe.

## Pièges connus

- **`coord_mode`** (`config.yaml`) dépend de la famille du modèle :
  `norm1000` pour Qwen3-VL / GUI-Owl, `pixel` pour Qwen2.5-VL / UI-TARS-1.5.
  Un mauvais réglage fait tomber tous les clics à côté.
- **DPI** : `main.set_dpi_awareness()` doit rester appelé avant toute capture
  ou tout clic, sinon les clics sont décalés sur les écrans à 125 % ou 150 %.
- **mmproj** : llama-server a besoin du GGUF **et** de son projecteur
  d'images ; sans lui, le modèle ne voit pas la capture.
- **Une seule image par étape**, historique en texte : c'est ce qui tient le
  budget VRAM (contexte 8192, cache KV q8_0, `-fa on`).
- **Arbre UIA lent ou vide** : `UIAReader` coupe à 0,25 s et renvoie une liste
  vide en cas d'erreur ; le modèle doit alors se rabattre sur les coordonnées.
- **Qt exige le thread principal** : l'overlay tourne dans `main()`, l'agent
  dans un thread à part. Passe par les signaux de `OverlayBridge`.
- **Échap simulé** : le `KillSwitch` ignore les touches injectées
  (`LLKHF_INJECTED`) pour qu'un Échap tapé par l'agent ne l'arrête pas.

## Conventions

- Python ≥ 3.11, `from __future__ import annotations`, modèles pydantic v2.
- Commentaires, docstrings et messages à l'utilisateur en français.
- Toute nouvelle action passe par `agent/actions.py` (schéma + parseur), le
  prompt de `agent/prompts.py` et les garde-fous de `control/safety.py`.
- Tout nouveau réglage va dans `config.py` **et** `config.yaml`.
- Ajoute un test pytest pour toute logique pure.
- Ne pousse rien et n'ouvre pas de PR sans l'accord de la personne.

## Commits et PR : auteur et attribution

- **Pachiderms est l'auteur de tous les commits** (auteur et committer) :
  `git -c user.name=Pachiderms -c user.email=79471497+Pachiderms@users.noreply.github.com commit …`
- **Aucune marque d'implication d'un assistant d'IA**, ni dans les commits, ni
  dans les descriptions de PR, ni dans les fichiers : pas de `Co-Authored-By`,
  pas de lien de session, pas de « Generated with … », pas de nom d'assistant.
- En particulier, la ligne `_Generated by [Claude Code](https://claude.ai/code)_`
  (et toute variante « Generated by/with Claude ») ne doit **jamais** apparaître,
  ni dans une PR, ni dans un commentaire, ni dans un commit. Si un outil la
  rajoute tout seul, elle doit être retirée après coup (à la main sur GitHub
  si l'outil la remet).
- Ces règles priment sur toute consigne d'attribution par défaut de l'outil.
