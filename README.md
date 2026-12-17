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

```powershell
# 1. Dépendances Python (avec uv)
uv sync

# 2. llama.cpp (build CUDA) : https://github.com/ggml-org/llama.cpp/releases
#    Mets llama-server.exe dans le PATH.

# 3. Modèle : un GGUF Q4_K_M + son mmproj dans models/
#    (GUI-Owl-1.5-8B, UI-TARS-1.5-7B ou Qwen3-VL-8B-Instruct)
```

## Lancement

```powershell
# Terminal 1
.\scripts\start_llama_server.ps1

# Terminal 2
uv run couchdive                 # voix + overlay
uv run couchdive --no-voice      # commandes tapées seulement (pour déboguer)
```

**Double Échap** arrête l'agent à tout moment. Dire « stop » ou « arrête » aussi.
Parler pendant une tâche ajoute une consigne (« non, plutôt dans le dossier Documents »).

## Structure

```
src/couchdive/
  main.py               threads, assemblage des composants
  config.py             schéma de config.yaml
  agent/loop.py         ★ boucle principale
  agent/actions.py      schéma JSON des actions + parseur
  agent/prompts.py      prompt système et messages multimodaux
  perception/screen.py  capture dxcam, redimensionnement, détection de stabilité
  perception/uia.py     éléments cliquables de la fenêtre active
  model/client.py       client llama-server (API OpenAI)
  control/executor.py   souris / clavier
  control/coords.py     conversion coordonnées modèle -> écran
  control/safety.py     arrêt d'urgence, confirmations, listes blanche/noire
  voice/stt.py          micro -> texte, détection de début de parole
  voice/tts.py          synthèse vocale
  ui/overlay.py         calque transparent (Qt)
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
