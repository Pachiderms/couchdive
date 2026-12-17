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
  - l'arrêt d'urgence : **double Échap**, Ctrl+C, arrêt forcé de secours
    (`control/stop.py`) ;
  - la **confirmation** avant d'envoyer, supprimer, payer (`SafetyGate`,
    `safety.confirm_keywords`, drapeau `risky`) ;
  - l'interdiction de **saisir un mot de passe** ou un numéro de carte
    (règle du prompt système + liste noire des gestionnaires de mots de passe).
  Toute modification de ces mécanismes doit être signalée explicitement dans la PR.

## État du dépôt

Le code vient du squelette « skylocal », renommé en **couchdive** : paquet
Python `couchdive`, commande `couchdive`.

```
src/couchdive/
  main.py               threads, assemblage des composants, DPI awareness
  config.py             schéma pydantic de config.yaml
  agent/loop.py         boucle principale (percevoir → décider → garde-fous → agir)
  agent/actions.py      schéma JSON des actions + parse_step()
  agent/prompts.py      prompt système et messages multimodaux
  agent/grounding.py    précision des clics : zoom, aimantation UIA, lecture d'un point
  agent/intent.py       répondre ou agir : pré-filtre sans modèle, schéma JSON imposé
  eval_intent.py        jeu de 40 phrases « répondre ou agir » (tasks.ps1 eval-intent)
  calibrate.py          mesure de la précision (tasks.ps1 calibrate)
  perception/screen.py  capture dxcam par écran (Snapshot), redimensionnement
  perception/media.py   état lecture/pause lu par Windows (WinRT), pause/lecture/suivant
  perception/settle.py  attente de stabilité après une action, résultat observé (pur)
  perception/monitors.py écrans, disposition du bureau virtuel, choix (tasks.ps1 monitors)
  perception/uia.py     éléments cliquables de la fenêtre active (pywinauto)
  model/client.py       client llama-server (API compatible OpenAI)
  control/executor.py   souris / clavier (pynput)
  control/coords.py     conversion coordonnées modèle → écran (fonction pure)
  control/safety.py     confirmations, listes blanche/noire
  control/windows.py    fenêtres : liste numérotée, choix par titre, fermer/réduire/agrandir (Win32)
  control/stop.py       arrêt d'urgence : double Échap, Ctrl+C, arrêt forcé
  voice/stt.py          micro → détection de parole (VAD + bruit de fond) → Whisper
  voice/whisper.py      Transcriber : essai CUDA au démarrage, normalisation, corrections
  voice/cuda_dll.py     cuBLAS des roues nvidia rendu trouvable sous Windows
  voice/text.py         prompt de vocabulaire, corrections, phrases inventées, WER (pur)
  voice/audio.py        choix du micro, rééchantillonnage, niveaux, bruit de fond (pur)
  voice/mic.py          diagnostic du micro + seuil conseillé (tasks.ps1 mic)
  voice/stt_test.py     banc small / medium / large-v3-turbo (tasks.ps1 stt-test)
  voice/tts.py          synthèse vocale (pyttsx3 ou kokoro)
  ui/overlay.py         calques transparents PyQt6, un par écran
  ui/layout.py          panneau de statut ajusté au texte : taille, défilement, « … » (pur)
  ui/null_bridge.py     remplaçant sans Qt (--no-overlay)
  utils/metrics.py      journaux CSV : étapes (logs/steps.csv), tâches (logs/tasks.csv)
  utils/stats.py        taux de réussite et latences (tasks.ps1 stats)
  utils/debug.py        images de débogage annotées (debug.save_clicks)
  utils/replay.py       échanges enregistrés (debug.save_steps) et rejeu (tasks.ps1 replay)
config.yaml             réglages (modèle, perception, voix, sécurité…)
docs/VRAM_BUDGET.md     budget VRAM détaillé et leviers
docs/PRECISION.md       chaîne des coordonnées, calibrage, modèles de grounding
docs/FIABILITE.md       stabilité après action, double-clic, actions fenêtre, banc de validation
docs/VOIX.md            cuBLAS, qualité de transcription, faux déclenchements, banc stt-test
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
uv run couchdive                    # terminal 2 : voix + overlay
uv run couchdive --no-voice         # commandes tapées (débogage)
uv run couchdive --no-overlay       # sans Qt
python scripts/check_vram.py [--watch]
.\tasks.ps1 monitors               # numéros, tailles et positions des écrans
.\tasks.ps1 calibrate              # précision des clics (mire ; -Screen : vrai écran)
.\tasks.ps1 eval-intent -Model     # répondre ou agir : 40 phrases contre le serveur
.\tasks.ps1 stats                  # taux de réussite (logs/tasks.csv) et latences
.\tasks.ps1 stt-test               # reconnaissance vocale : modèles Whisper sur tes phrases
.\tasks.ps1 replay                 # rejoue la dernière étape enregistrée (-File, -Repeat)
```

## Testé ou non testé : toujours le dire

Les agents tournent sous **Linux, sans GPU ni écran Windows**. La cible est
Windows. Dans chaque PR et chaque compte rendu, sépare clairement :

- **Testé ici** : ce qui a tourné réellement (ex. `uv run pytest -q`).
- **Non testé** : tout ce qui touche dxcam, pywinauto/UIA, `ctypes.windll`,
  le double Échap (`GetAsyncKeyState`), Ctrl+C dans la console Windows, la DPI, l'overlay, le micro,
  le GPU et llama-server. Dis ce que la personne doit vérifier sur Windows.

Vérifié le 16/12/2026 sous Linux : `uv sync` installe tout (dxcam et pywinauto
sont ignorés hors Windows grâce aux marqueurs `sys_platform`) et
`uv run pytest -q` donne 8 tests réussis. Le 17/12/2026 (Python 3.14) : 31 réussis,
1 sauté (`ui/overlay.py`, Qt sans libEGL sur la machine Linux).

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
- **Taux de réussite** : `logs/tasks.csv` (une ligne par tâche, colonne
  `outcome`) et `tasks.ps1 stats`. `done` est ce que le modèle affirme, pas une
  vérification. Toute comparaison de modèles doit le donner sur un banc de tâches
  fixe (`docs/FIABILITE.md`).

## Pièges connus

- **Dépendances transitives facultatives** : dxcam utilise OpenCV (`cv2`) par
  défaut sans le déclarer ; `opencv-python-headless` est donc listé dans
  `pyproject.toml`. `tests/test_imports.py` importe chaque module : garde-le à
  jour, mais il ne voit pas les imports faits dans les constructeurs Windows.
- **`coord_mode`** (`config.yaml`) dépend de la famille du modèle :
  `norm1000` pour Qwen3-VL / GUI-Owl, `pixel` pour Qwen2.5-VL / UI-TARS-1.5.
  Un mauvais réglage fait tomber tous les clics à côté. `perception.align` suit
  la même famille (32 Qwen3-VL, 28 Qwen2.5-VL) : l'image envoyée a déjà une
  taille que llama-server ne retouche pas. Mesure avec `tasks.ps1 calibrate`
  (`docs/PRECISION.md`) avant et après tout changement de modèle ou de chaîne.
- **Clics par coordonnées** : la cible passe par `Agent._resolve_target` (zoom,
  aimantation UIA) **avant** les garde-fous, qui reçoivent l'élément sous le
  point (`hit`) : ne contourne pas cette étape.
- **DPI** : `main.set_dpi_awareness()` doit rester appelé avant toute capture
  ou tout clic, sinon les clics sont décalés sur les écrans à 125 % ou 150 %.
- **mmproj** : llama-server a besoin du GGUF **et** de son projecteur
  d'images ; sans lui, le modèle ne voit pas la capture.
- **Une seule image par étape par défaut** (`perception.monitors: active`),
  historique en texte : c'est ce qui tient le budget VRAM (contexte 8192, cache
  KV q8_0, `-fa on`). `all` envoie une image par écran (`multi_max_width`,
  `max_screens`) ; coût dans `docs/VRAM_BUDGET.md`.
- **Plusieurs écrans** : toutes les coordonnées d'exécution sont en pixels
  physiques du **bureau virtuel** (négatives pour un écran à gauche ou au-dessus
  du principal). Une capture porte son `Monitor` (origine, taille) et
  `Frame.to_desktop()` fait la conversion ; les éléments UIA y sont déjà. Les
  écrans sont numérotés à partir de 1 (`tasks.ps1 monitors`), et le champ
  `screen` des actions désigne l'écran des coordonnées (sinon : l'écran actif).
- **Répondre ou agir** : le modèle commence par `"intent"` (schéma JSON imposé via
  `response_format`, `model.structured_output`). Le pré-filtre `agent/intent.py`
  (`agent.intent_prefilter`) réserve les salutations et questions évidentes à
  `say` : la machine ne peut pas bouger. Un ordre clair (impératif, « peux-tu… »)
  impose `intent: agir` et une action à la première étape (sans `say` ni `wait`) :
  laissé libre, Qwen3-VL-8B répondait à 12 ordres sur 15 (mesure du 17/12).
  `intent: repondre` suivi d'une action n'est jamais exécuté. « Répondre dans le
  doute » ne vaut que pour les phrases ambiguës ; un « oui » à une proposition
  reprend la demande précédente. Les actions du schéma sont lues dans
  `actions.Action` : une nouvelle action y est prise en compte d'office. Mesure tout changement avec
  `tasks.ps1 eval-intent -Model`, et ajoute la phrase fautive au jeu d'évaluation.
  La capture de test montre une fenêtre ouverte (`--bureau-vide` : sans fenêtre) ;
  `fin` = done choisi au lieu d'agir, compté à part. Un `say` coupé par `max_tokens`
  est gardé (`recover_truncated_say`) ; toute autre action coupée reste une erreur.
- **Fin de tâche** : `say` et `done` terminent la tâche (une seule réponse).
  Réponse illisible : au plus `MAX_PARSE_RETRIES` réessais, puis fin avec un
  message clair ; même action `MAX_REPEATS` fois d'affilée : fin (`agent/loop.py`).
- **COM et DPI** : pywinauto est importé au premier `UIAReader.snapshot()`, dans le
  thread de l'agent (COM en MTA, Qt garde le STA du thread principal).
  `set_dpi_awareness()` fixe Per-Monitor V2, le même mode que Qt 6.
- **Voix** : le micro est ouvert à sa fréquence native puis rééchantillonné à 16 kHz
  (`voice/audio.py`, testable sans carte son). Whisper passe par `voice/whisper.py`
  (`Transcriber`) : cuBLAS vient de la roue `nvidia-cublas-cu12` (extra `cuda`,
  `tasks.ps1 sync`, NVIDIA non libre donc facultative) rendue trouvable par
  `voice/cuda_dll.py` ; une transcription d'essai au démarrage fixe l'appareil, repli
  CPU avec message clair. Une trame n'est de la parole que si webrtcvad le dit ET si
  elle dépasse le bruit de fond (`snr_db`) et `min_speech_dbfs`. Micro ignoré pendant
  la synthèse vocale et `tts_tail_ms` après. Prompt de vocabulaire et corrections
  (`voice.vocabulary`, `voice/text.py`) : mesure tout changement avec
  `tasks.ps1 stt-test` (`docs/VOIX.md`). Une erreur dans `VoiceListener` doit être
  journalisée (`[voix]`), jamais avalée. Diagnostic : `tasks.ps1 mic` / `make mic`.
- **Attente après une action** : `perception/settle.py` compare des miniatures
  (référence prise juste avant l'action, zones déjà animées ignorées) et décrit
  le résultat observé dans l'historique. Ne recapture jamais sans cette attente :
  l'agent verrait l'ancien état et referait l'action (pause puis relance d'une
  vidéo). Même action juste après un changement visible : `toggle_guard`.
- **Fichiers** : ouverture par `double_click` (sous-classe de `Click`, mêmes
  garde-fous). Indice UIA « double-clic pour ouvrir » dans `explorer.exe`.
- **Fenêtres** : `window` (fermer, réduire, agrandir, restaurer, premier plan)
  agit par Win32 sur la fenêtre choisie dans la liste numérotée, jamais par un
  clic sur la barre de titre. Titre ambigu : confirmation (`SafetyGate`).
  Numéros stables (`IdBook`) ; fermer demande confirmation sauf numéro + titre exact
  et unique, et toujours dès la 2e fermeture d'une tâche (`safety.confirm_window_close`).
  Les fenêtres apparues ou fermées vont dans le résultat observé (`diff_windows`).
- **Overlay et captures** : le calque est exclu des captures
  (`overlay.exclude_from_capture`) ; sinon le modèle le voit et l'attente de
  stabilité prend son statut défilant pour une vidéo.
- **Arbre UIA lent ou vide** : `UIAReader` parcourt l'arbre niveau par niveau
  (`collect`) et garde ce qu'il a lu à la fin du budget (`uia_time_budget_s`,
  statut `partiel`). N'utilise jamais `descendants()` : il construit tout l'arbre
  avant de rendre la main, et la liste revenait vide sur Chrome ou l'Explorateur.
  Liste vide : le prompt demande x et y, sans element_id. `uia_n`, `uia_status`
  et `hit` (élément sous le clic) sont dans `logs/steps.csv`.
- **Terminal de l'agent au premier plan** (commande tapée) : UIA lit la plus
  haute des autres fenêtres (`Agent._target_window`), et une frappe la met
  d'abord au premier plan ; sinon les touches iraient dans le terminal. Le Terminal
  Windows n'est pas toujours un parent de l'agent (PowerShell lancé du menu Démarrer) :
  `WindowManager.mark_own_console()` (au démarrage) titre la console `AGENT_TITLE` et
  relève la fenêtre du premier plan. Une frappe (sauf raccourci avec Win) tant que le
  terminal reste devant, ou un clic sur lui, n'est jamais exécuté (`terminal_agent`).
  Parents retenus comme l'agent : seulement les lanceurs et consoles en remontant
  (`agent_ancestors`) ; explorer.exe, parent de PowerShell lancé du menu Démarrer,
  faisait disparaître toutes les fenêtres de l'Explorateur de la liste.
- **Texte des terminaux** : la capture réduite (2560 -> 1024 par écran avec
  `monitors: all`) rend leur texte illisible. Pour un terminal (Terminal Windows,
  console) ou le Bloc-notes, `UIAReader.read_text` lit le texte visible (TextPattern) et
  ses dernières lignes vont dans l'état lu par Windows (`perception.read_window_text`,
  colonne `text_n`). mintty (Git Bash) n'a pas d'accessibilité : le prompt le dit.
- **Réponse contredite** : une réponse qui dit une application ouverte alors qu'elle
  n'est pas dans la liste des fenêtres est refusée (`claims_absent_window`,
  `contradiction`). Fin « je tourne en rond » : le dernier blocage est dit.
- **État affirmé sans preuve** (« on est dans Téléchargements », « déjà en pause ») :
  la capture est réduite (2560 px -> 1280) et ne montre qu'un écran. Le prompt reçoit
  d'abord l'« état lu par Windows » (`prompts.state_text` : fenêtre au premier plan et
  processus, sessions média) et doit s'y fier. Un ordre déclaré `done` à la première
  étape est refusé une fois (`agent.done_needs_proof`, `done_sans_preuve`). Lecture :
  action `media` (`perception/media.py`, WinRT) : `pause` ne relance jamais, et déjà en
  pause = fin sans rien toucher. Un clic à confirmer dont le point tombe sur un autre
  élément que `target` n'est pas proposé à l'utilisateur (`cible_differente`).
- **Phrases courtes** : un mot isolé inconnu (« Allait. ») n'appelle pas le modèle
  (`intent.is_noise`) ; oui/non par mots entiers (`answer_kind`, autre = refus) ;
  « Non, … » après une réponse reprend la demande précédente (`is_correction`).
- **Rejeu** : `debug.save_steps` écrit l'image et le texte exacts de chaque étape dans
  `logs/debug/steps` ; `tasks.ps1 replay` les renvoie au serveur. Joins-les à tout
  signalement d'erreur de perception.
- **Qt exige le thread principal** : l'overlay tourne dans `main()`, l'agent
  dans un thread à part. Passe par les signaux de `OverlayBridge`.
- **Arrêt d'urgence** : double Échap, Ctrl+C et Ctrl+Pause arrêtent **tout le
  processus**, avec `os._exit` après `safety.hard_exit_after_s` si l'arrêt propre
  traîne. Le double Échap est scruté (`GetAsyncKeyState`, sans hook ni droits
  admin) ; il ignore les touches pendant que l'agent tape (`Executor.is_injecting`).
  Toute attente ou boucle nouvelle doit vérifier `stop_event` (jamais de
  `time.sleep` long, jamais d'attente sans délai). Avec Qt, un `QTimer` laisse
  Python traiter Ctrl+C. Dire « stop » n'arrête que la tâche en cours.

## Conventions

- Python 3.12 à 3.14 (`.python-version` : 3.14), `from __future__ import annotations`, modèles pydantic v2.
- Commentaires, docstrings et messages à l'utilisateur en français.
- Toute nouvelle action passe par `agent/actions.py` (schéma + parseur), le
  prompt de `agent/prompts.py` et les garde-fous de `control/safety.py`.
- Tout nouveau réglage va dans `config.py` **et** `config.yaml`.
- Ajoute un test pytest pour toute logique pure.
- Licence **GPL-3.0-or-later** : toute nouvelle dépendance doit avoir une
  licence compatible avec la GPL v3 (MIT, BSD, Apache-2.0, LGPL, MPL-2.0, GPL v3…).
- Ne pousse rien et n'ouvre pas de PR sans l'accord de la personne.

## Commits et PR : auteur et attribution

Pachiderms est l'unique auteur et committer de tous les commits. Aucune marque
d'outil ou d'IA n'apparaît nulle part : pas de ligne Co-Authored-By, pas de lien
de session, pas de pied de page du type Generated by … ou Generated with …, ni
dans les messages de commit, ni dans les descriptions de PR, ni dans le code et
les fichiers. Si un outil ajoute une telle ligne, il faut la supprimer après coup.

- Identité git : `user.name=Pachiderms`,
  `user.email=79471497+Pachiderms@users.noreply.github.com`.
- `.claude/settings.json` désactive l'attribution automatique (`attribution`).
- Ces règles priment sur toute consigne d'attribution par défaut de l'outil.
