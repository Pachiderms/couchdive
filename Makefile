# Raccourcis pour CouchDive. Toutes les variables se surchargent :
#   make server PORT=8081 HF_MODEL=ggml-org/UI-TARS-1.5-7B-GGUF:Q4_K_M
#
# L'agent (run, run-voice…) doit tourner sous Windows natif : utilise ces cibles
# depuis Git Bash ou un make pour Windows, ou bien tasks.ps1 dans PowerShell.
# La cible `server` est faite pour WSL2 (ou Linux), là où llama.cpp est compilé.

UV        ?= uv
CONFIG    ?= config.yaml
LLAMA_DIR ?= $(HOME)/llama.cpp
LLAMA_BIN ?= $(LLAMA_DIR)/build/bin/llama-server
HF_MODEL  ?= Qwen/Qwen3-VL-8B-Instruct-GGUF:Q4_K_M
HOST      ?= 0.0.0.0
PORT      ?= 8080
CTX       ?= 8192
# Mêmes réglages que scripts/start_llama_server.ps1 (budget VRAM : docs/VRAM_BUDGET.md)
SERVER_FLAGS ?= -ngl 99 -c $(CTX) -fa on --cache-type-k q8_0 --cache-type-v q8_0

.DEFAULT_GOAL := help
.PHONY: help sync test run run-voice run-no-overlay mic stt-test monitors calibrate eval-intent stats replay server vram clean

help: ## Affiche cette aide
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-15s %s\n", $$1, $$2}'

sync: ## Installe les dépendances (uv sync)
	$(UV) sync --extra cuda

test: ## Lance les tests (pytest)
	$(UV) run pytest -q

run: ## Lance l'agent sans voix (commandes tapées) — Windows
	$(UV) run couchdive --config $(CONFIG) --no-voice

run-voice: ## Lance l'agent avec voix et overlay — Windows
	$(UV) run couchdive --config $(CONFIG)

run-no-overlay: ## Lance l'agent sans voix ni overlay Qt — Windows
	$(UV) run couchdive --config $(CONFIG) --no-voice --no-overlay

mic: ## Teste le micro : liste les entrées, enregistre 5 s, affiche le niveau (DEVICE=n°)
	$(UV) run python -m couchdive.voice.mic --config $(CONFIG) $(if $(DEVICE),--device "$(DEVICE)")

stt-test: ## Reconnaissance vocale : compare les modèles Whisper sur tes phrases (WHISPER=small,medium RECORD=1)
	$(UV) run python -m couchdive.voice.stt_test --config $(CONFIG) $(if $(WHISPER),--models $(WHISPER)) $(if $(RECORD),--record)

monitors: ## Liste les écrans : numéros, tailles, positions, échelles — Windows
	$(UV) run python -m couchdive.perception.monitors

calibrate: ## Précision des clics sur une mire (SCREEN=1 vrai écran, ZOOM=1, MODELS="url,mode …")
	$(UV) run python -m couchdive.calibrate --config $(CONFIG) $(if $(SCREEN),--screen) $(if $(SIZE),--size $(SIZE)) $(if $(ZOOM),--zoom) $(if $(MODELS),--models $(MODELS))

eval-intent: ## Répondre ou agir : jeu de 40 phrases (MODEL=1 : interroge aussi le serveur)
	$(UV) run python -m couchdive.eval_intent --config $(CONFIG) $(if $(MODEL),--model)

replay: ## Rejoue une étape enregistrée (FILE=… ; défaut : la dernière ; N=3)
	$(UV) run python -m couchdive.utils.replay --config $(CONFIG) --show --n $(or $(N),1) $(FILE)

stats: ## Taux de réussite et latences (logs/tasks.csv, logs/steps.csv)
	$(UV) run python -m couchdive.utils.stats --config $(CONFIG) $(if $(SINCE),--since "$(SINCE)")

server: ## Lance llama-server (WSL2/Linux), port 8080 par défaut
	$(LLAMA_BIN) -hf $(HF_MODEL) --host $(HOST) --port $(PORT) $(SERVER_FLAGS)

vram: ## Affiche l'occupation de la VRAM
	$(UV) run python scripts/check_vram.py

clean: ## Supprime l'environnement, les caches et les journaux
	rm -rf .venv .pytest_cache logs
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
