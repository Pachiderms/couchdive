# Meet Couchdive

Agent local qui pilote Windows à la voix, inspiré de Skydive d'OpenAI.
100 % local et gratuit : un modèle vision-langage 7–8B servi par llama.cpp,
Whisper pour la voix, pynput pour la souris et le clavier.

Cible matérielle : i5-12600KF, RTX 4070 Super 12 Go, 32 Go DDR5.
Voir [docs/VRAM_BUDGET.md](docs/VRAM_BUDGET.md).

## Fonctionnement

```
 micro ──► VAD + Whisper ──┐                    ┌──► overlay (cible, statut)
                           ▼                    │
 clavier ───────────► user_inputs ──► Agent ────┼──► garde-fous ──► souris / clavier
                                       ▲  │     │
            capture (dxcam) ───────────┤  │     └──► synthèse vocale
            arbre UIA (pywinauto) ─────┘  ▼
                                   llama-server (VLM 8B)
```

À chaque étape : **capture + éléments cliquables → modèle → JSON d'action →
garde-fous → affichage de la cible → exécution → attente de stabilité**.
La capture suivante sert de vérification.

## Installation

> **Non testé sous Windows.** Ces étapes ont été rédigées depuis Linux, à partir
> des docs officielles. Seuls `uv sync` et `uv run pytest -q` ont été vérifiés
> (sous Linux).

### 0. Où tourne quoi

L'agent **doit tourner sous Windows natif** : la capture d'écran (dxcam), l'arbre
d'accessibilité (pywinauto/UIA), la souris et le clavier (pynput) et le double
Échap ne fonctionnent pas depuis WSL2, qui ne voit pas le bureau Windows.

Seul le serveur de modèle peut tourner au choix sous Windows ou dans WSL2
(voir l'étape 3). Les commandes ci-dessous sont à taper dans **PowerShell**,
sauf mention contraire.

### 1. Outils de base (sans winget ni compte Microsoft)

```powershell
# uv (installe aussi Python au besoin) — https://docs.astral.sh/uv/getting-started/installation/
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# Ferme et rouvre PowerShell, puis :
uv --version
```

Git for Windows, si `git` n'est pas déjà installé : télécharge l'installateur sur
https://git-scm.com/download/win.

### 2. Code et dépendances Python

```powershell
git clone https://github.com/Pachiderms/couchdive.git
cd couchdive
uv sync
uv run pytest -q      # aucun test ne doit échouer
```

`uv sync` installe et utilise automatiquement **Python 3.14**, fixé par le
fichier `.python-version` (versions acceptées : 3.12 à 3.14). Python 3.15 n'est
pas encore pris en charge par toutes les dépendances (onnxruntime). Si un
premier `uv sync` a échoué avec une autre version, supprime le dossier `.venv`
puis relance `uv sync`.

Clone le dépôt sur le disque Windows (par exemple `C:\dev\couchdive`), pas dans
le système de fichiers de WSL2.

### 3. Serveur de modèle (llama.cpp)

L'agent parle au serveur via `model.base_url` dans `config.yaml`
(par défaut `http://127.0.0.1:8080/v1`). Deux options :

**Option A — llama-server.exe sous Windows (recommandée)**

1. Sur https://github.com/ggml-org/llama.cpp/releases, télécharge l'archive
   Windows CUDA de la dernière version (nom du type
   `llama-bXXXX-bin-win-cuda-12.4-x64.zip`). Si la page propose aussi une
   archive `cudart-…` correspondante, prends-la et décompresse-la dans le même
   dossier.
2. Décompresse dans un dossier (par exemple `C:\llama.cpp`) et ajoute-le au
   `PATH`, ou lance `llama-server.exe` depuis ce dossier.
3. Lance `.\scripts\start_llama_server.ps1` (voir « Lancement »).
   Si PowerShell refuse d'exécuter le script (stratégie d'exécution), lance-le
   avec `powershell -ExecutionPolicy Bypass -File .\scripts\start_llama_server.ps1`.

Rien à changer dans `config.yaml`.

**Option B — llama.cpp compilé avec CUDA dans WSL2**

Le script `.ps1` ne sert pas ici : dans WSL2, lance directement
`llama-server` avec les mêmes options que `scripts/start_llama_server.ps1` :

```bash
# dans WSL2
llama-server -m models/GUI-Owl-1.5-8B-Q4_K_M.gguf \
  --mmproj models/mmproj-GUI-Owl-1.5-8B-f16.gguf \
  -ngl 99 -c 8192 -fa on --cache-type-k q8_0 --cache-type-v q8_0 \
  --host 127.0.0.1 --port 8080
```

Dans le mode réseau par défaut de WSL2, Windows atteint un serveur WSL2 via
`localhost` ([doc Microsoft](https://learn.microsoft.com/windows/wsl/networking)),
donc `base_url` reste `http://127.0.0.1:8080/v1`. Si ça ne répond pas, lance le
serveur avec `--host 0.0.0.0` et mets l'adresse IP de WSL2 (`hostname -I` dans
WSL2) dans `model.base_url`. Le GPU est partagé : le budget de 10 Go de VRAM
s'applique pareil.

### 4. Modèle : GGUF + mmproj

Il faut **deux fichiers** dans `models/` : les poids GGUF (Q4_K_M) **et** le
projecteur d'images `mmproj`. Sans le mmproj, le modèle ne voit pas la capture.

- Cherche sur https://huggingface.co un dépôt GGUF du modèle choisi
  (GUI-Owl-1.5-8B, UI-TARS-1.5-7B, ou à défaut Qwen3-VL-8B-Instruct) qui fournit
  les deux fichiers.
- Télécharge-les depuis la page « Files », ou en ligne de commande :

```powershell
uvx --from huggingface_hub hf download <dépôt> <fichier.gguf> --local-dir models
uvx --from huggingface_hub hf download <dépôt> <mmproj.gguf> --local-dir models
```

- Si les noms diffèrent de ceux par défaut, passe-les au script :
  `.\scripts\start_llama_server.ps1 -Model models\X.gguf -Mmproj models\Y.gguf`.
- Règle `model.coord_mode` dans `config.yaml` selon la famille du modèle :
  `norm1000` (Qwen3-VL / GUI-Owl) ou `pixel` (Qwen2.5-VL / UI-TARS-1.5).

Contrôle la VRAM avec `uv run python scripts/check_vram.py`
(voir [docs/VRAM_BUDGET.md](docs/VRAM_BUDGET.md)).

### 5. Premier essai, sans voix, dans le Bloc-notes

1. Ouvre le Bloc-notes.
2. Terminal 1 : lance le serveur (étape 3).
3. Terminal 2 : `uv run couchdive --no-voice`.
4. Tape une consigne simple, par exemple
   `écris bonjour dans le Bloc-notes`, puis remets le Bloc-notes au premier plan.
5. **Double Échap** ou **Ctrl+C** dans le terminal arrête l'agent à tout moment.
6. Les latences de chaque étape sont dans `logs/steps.csv`.

## Raccourcis : `tasks.ps1` et `Makefile`

Sous Windows (PowerShell, rien à installer) :

```powershell
.\tasks.ps1              # liste des tâches
.\tasks.ps1 sync         # uv sync (+ cuBLAS pour Whisper sur GPU)
.\tasks.ps1 server       # llama-server dans WSL2 (~/llama.cpp, Qwen3-VL-8B, port 8080)
.\tasks.ps1 run          # agent sans voix ; run-voice : avec voix et overlay
.\tasks.ps1 test
```

**L'agent ne t'entend pas ?** Lance `.\tasks.ps1 mic` : la commande liste les micros
avec leur numéro, enregistre 5 s, affiche le niveau et dit si c'est silencieux.
Essaie un autre micro avec `.\tasks.ps1 mic -Device 1`, puis mets le bon numéro (ou
une partie du nom) dans `voice.input_device` de `config.yaml`. En mode voix, les
lignes `[voix]` montrent le micro utilisé, le niveau, la parole détectée et le texte
compris. `mic` conseille aussi le seuil `voice.min_speech_dbfs` pour ton micro.

**L'agent comprend mal ?** `.\tasks.ps1 stt-test` enregistre 14 phrases types puis
compare small, medium et large-v3-turbo (texte, latence, mots corrects, VRAM).
`cublas64_12.dll` introuvable : relance `.\tasks.ps1 sync`. Détails : `docs/VOIX.md`.

**Plusieurs écrans ?** `.\tasks.ps1 monitors` liste les écrans avec leur numéro,
leur taille, leur position et leur échelle. Par défaut, l'agent ne regarde que
l'écran actif (celui de la fenêtre au premier plan, sinon celui du curseur) : une
seule image, le plus rapide et le plus précis. Pour qu'il voie tous les écrans, mets
`perception.monitors: all` dans `config.yaml` (ou une liste, ex. `[1, 2]`) : il
reçoit alors une image par écran et précise l'écran visé dans ses clics. Coût en
VRAM et en latence : `docs/VRAM_BUDGET.md`.

**L'agent clique à côté ?** `.\tasks.ps1 calibrate` mesure l'erreur en pixels sur une
mire (ou sur la fenêtre au premier plan avec `-Screen`) et dit si elle vient de la
chaîne de coordonnées ou du modèle. `debug.save_clicks: true` enregistre chaque clic
dans `logs/debug/`. Détails et choix du modèle : `docs/PRECISION.md`.

**L'agent agit alors qu'il fallait juste répondre ?** Le modèle décide d'abord
« répondre » ou « agir » (champ imposé dans sa réponse), et les salutations et
questions évidentes ne peuvent recevoir qu'une réponse. `.\tasks.ps1 eval-intent -Model`
mesure le taux de bonnes décisions sur 40 phrases, avec trois réglages comparés.

Les réglages se changent en paramètres, par exemple
`.\tasks.ps1 server -Port 8081 -HfModel <dépôt:quant> -LlamaDir ~/llama.cpp`.
Si PowerShell refuse le script : `powershell -ExecutionPolicy Bypass -File .\tasks.ps1 run`.

Le `Makefile` propose les mêmes cibles (`make server`, `make run`, `make test`…),
avec des variables surchargeables (`make server PORT=8081 LLAMA_DIR=~/llama.cpp`).
`make server` se lance dans WSL2 ; les cibles `run*` doivent tourner sous Windows
(Git Bash ou make pour Windows), pas dans WSL2.

`server` écoute sur `0.0.0.0` : en réseau WSL2 « mirrored », le serveur est alors
joignable depuis le réseau local. Mets `HOST=127.0.0.1` (ou `-BindHost 127.0.0.1`)
si `localhost` suffit.

## Lancement

```powershell
# Terminal 1
.\scripts\start_llama_server.ps1

# Terminal 2
uv run couchdive                 # voix + overlay
uv run couchdive --no-voice      # commandes tapées seulement (pour déboguer)
```

**Double Échap** ou **Ctrl+C** (dans le terminal) arrête tout l'agent, même pendant
qu'il attend le modèle ; s'il ne s'arrête pas en 2 s, il est tué. Dire « stop » ou
« arrête » n'arrête que la tâche en cours.
Parler pendant une tâche ajoute une consigne (« non, plutôt dans le dossier Documents »).

## Structure

```
src/couchdive/
  main.py               threads, assemblage des composants
  config.py             schéma de config.yaml
  agent/loop.py         ★ boucle principale
  agent/actions.py      schéma JSON des actions + parseur
  agent/prompts.py      prompt système et messages multimodaux
  agent/grounding.py    précision des clics (zoom, aimantation UIA)
  agent/intent.py       répondre ou agir (pré-filtre, schéma imposé)
  calibrate.py          mesure de la précision des clics
  perception/screen.py  capture dxcam par écran, redimensionnement, stabilité
  perception/monitors.py écrans et bureau virtuel (tasks.ps1 monitors)
  perception/uia.py     éléments cliquables de la fenêtre active
  model/client.py       client llama-server (API OpenAI)
  control/executor.py   souris / clavier
  control/coords.py     conversion coordonnées modèle -> écran
  control/safety.py     arrêt d'urgence, confirmations, listes blanche/noire
  voice/stt.py          micro -> texte, détection de début de parole
  voice/tts.py          synthèse vocale
  ui/overlay.py         calques transparents, un par écran (Qt)
  ui/null_bridge.py     remplaçant sans Qt (--no-overlay)
  utils/metrics.py      journal CSV des latences
scripts/                lancement du serveur, contrôle VRAM
tests/                  tests unitaires (pytest)
```

## Feuille de route

- [ ] **S1** — `--no-voice` : vérifier la chaîne capture → modèle → action sur 5 tâches simples (Bloc-notes, Explorateur).
- [ ] **S1** — Régler `coord_mode` selon le modèle, vérifier la précision des clics (DPI !).
- [ ] **S2** — Activer voix et overlay, mesurer la latence de bout en bout dans `logs/steps.csv`.
- [ ] **S3** — Banc de 20 tâches perso : comparer GUI-Owl-1.5-8B / UI-TARS-1.5-7B / Holo2-4B (taux de réussite, s/étape).
- [ ] **S4** — Adaptateur vers le format d'action natif du modèle retenu (souvent plus fiable que le JSON générique).
- [ ] **S5** — Reprise sur erreur : détecter « rien n'a changé » et faire réessayer autrement.
- [ ] **S6** — Optimisations : `max_width`, cache de l'arbre UIA, Whisper en streaming, éventuel essai vLLM.

## Sécurité

- Teste d'abord dans une session Windows dédiée ou Windows Sandbox.
- L'agent ne saisit jamais de mot de passe ; les gestionnaires de mots de passe sont en liste noire.
- Les clics sur « Envoyer », « Supprimer », « Payer »… et les actions marquées `risky` demandent une confirmation vocale.

## Licence

Copyright (C) 2026 Pachiderms

CouchDive est un logiciel libre distribué sous licence
**GNU GPL v3 ou toute version ultérieure** (`GPL-3.0-or-later`) : voir
[LICENSE](LICENSE). Tu peux l'utiliser, le modifier et le redistribuer, mais
toute version modifiée que tu distribues doit rester sous GPL, avec son code
source.

Les modèles (GGUF, mmproj, Whisper…) ne font pas partie du dépôt et restent sous
leur propre licence : vérifie-la avant de les utiliser ou de les redistribuer.
