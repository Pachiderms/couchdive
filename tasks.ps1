<#
.SYNOPSIS
  Raccourcis pour CouchDive sous Windows (équivalent du Makefile, sans rien installer).

.EXAMPLE
  .\tasks.ps1 sync
  .\tasks.ps1 server            # lance llama-server dans WSL2
  .\tasks.ps1 run               # agent sans voix
  .\tasks.ps1 monitors          # liste les écrans
  .\tasks.ps1 calibrate         # précision des clics (mire) ; -Screen : vrai écran
  .\tasks.ps1 stt-test          # compare small / medium / large-v3-turbo sur tes phrases
  .\tasks.ps1 server -Port 8081 -HfModel ggml-org/UI-TARS-1.5-7B-GGUF:Q4_K_M

  Si PowerShell refuse le script :
  powershell -ExecutionPolicy Bypass -File .\tasks.ps1 run
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet("help", "sync", "test", "run", "run-voice", "run-no-overlay",
                 "mic", "stt-test", "monitors", "calibrate", "eval-intent", "stats", "replay", "server", "vram", "clean")]
    [string]$Task = "help",
    [string]$Config = "config.yaml",
    [string]$LlamaDir = "~/llama.cpp",          # chemin dans WSL2
    [string]$HfModel = "Qwen/Qwen3-VL-8B-Instruct-GGUF:Q4_K_M",
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 8080,
    [int]$Ctx = 8192,
    [string]$ServerFlags = "",                  # vide = réglages du budget VRAM
    [string]$Device = "",                       # tâche mic : numéro ou nom du micro
    [switch]$Screen,                            # tâche calibrate : vrai écran au lieu de la mire
    [string]$Size = "",                         # tâche calibrate : taille de la mire, ex. 1920x1080
    [switch]$Zoom,                              # tâche calibrate : mesure aussi le zoom
    [switch]$Model,                             # tâche eval-intent : interroge aussi le serveur
    [string]$File = "",                         # tâche replay : échange de logs\debug\steps (défaut : le dernier)
    [int]$Repeat = 1,                           # tâche replay : nombre de rejeux
    [string]$Since = "",                        # tâche stats : "2026-12-17 16:35" (lignes à partir de)
    [string]$Models = "",                       # tâche calibrate : "url,mode[,align] url,mode…" (séparés par des espaces)
    [string]$Whisper = "",                      # tâche stt-test : "small,medium,large-v3-turbo"
    [switch]$Record                             # tâche stt-test : réenregistre les phrases
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if (-not $ServerFlags) {
    # Mêmes réglages que scripts/start_llama_server.ps1 (voir docs/VRAM_BUDGET.md)
    $ServerFlags = "-ngl 99 -c $Ctx -fa on --cache-type-k q8_0 --cache-type-v q8_0"
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Task) {
    "help" {
        Write-Host "Tâches disponibles :"
        Write-Host "  sync            Installe les dépendances (uv sync, + cuBLAS pour Whisper sur GPU)"
        Write-Host "  test            Lance les tests (pytest)"
        Write-Host "  run             Lance l'agent sans voix (commandes tapées)"
        Write-Host "  run-voice       Lance l'agent avec voix et overlay"
        Write-Host "  run-no-overlay  Lance l'agent sans voix ni overlay Qt"
        Write-Host "  mic             Teste le micro (liste, enregistre 5 s, niveau) ; -Device n°"
        Write-Host "  stt-test        Reconnaissance vocale : enregistre 14 phrases, compare les modèles"
        Write-Host "                  Whisper (texte, latence, mots corrects, VRAM) ; -Record, -Whisper small,medium"
        Write-Host "  monitors        Liste les écrans (numéros, tailles, positions, échelles)"
        Write-Host "  calibrate       Précision des clics (mire) ; -Screen, -Zoom, -Models url,mode,..."
        Write-Host "  eval-intent     Répondre ou agir : 40 phrases ; -Model : avec le serveur"
        Write-Host "  stats           Taux de réussite et latences ; -Since 'AAAA-MM-JJ HH:MM'"
        Write-Host "  replay          Rejoue une étape enregistrée (image + texte) ; -File, -Repeat"
        Write-Host "  server          Lance llama-server dans WSL2 (port $Port)"
        Write-Host "  vram            Affiche l'occupation de la VRAM"
        Write-Host "  clean           Supprime .venv, caches et journaux"
    }
    "sync"           { Invoke-Checked "uv" @("sync", "--extra", "cuda") }
    "test"           { Invoke-Checked "uv" @("run", "pytest", "-q") }
    "run"            { Invoke-Checked "uv" @("run", "couchdive", "--config", $Config, "--no-voice") }
    "run-voice"      { Invoke-Checked "uv" @("run", "couchdive", "--config", $Config) }
    "run-no-overlay" { Invoke-Checked "uv" @("run", "couchdive", "--config", $Config, "--no-voice", "--no-overlay") }
    "mic" {
        $micArgs = @("run", "python", "-m", "couchdive.voice.mic", "--config", $Config)
        if ($Device) { $micArgs += @("--device", $Device) }
        Invoke-Checked "uv" $micArgs
    }
    "stt-test" {
        $sttArgs = @("run", "python", "-m", "couchdive.voice.stt_test", "--config", $Config)
        if ($Whisper) { $sttArgs += @("--models", $Whisper) }
        if ($Record) { $sttArgs += "--record" }
        Invoke-Checked "uv" $sttArgs
    }
    "monitors"       { Invoke-Checked "uv" @("run", "python", "-m", "couchdive.perception.monitors") }
    "stats" {
        $statArgs = @("run", "python", "-m", "couchdive.utils.stats", "--config", $Config)
        if ($Since) { $statArgs += @("--since", $Since) }
        Invoke-Checked "uv" $statArgs
    }
    "replay" {
        $repArgs = @("run", "python", "-m", "couchdive.utils.replay", "--config", $Config, "--show", "--n", "$Repeat")
        if ($File) { $repArgs += $File }
        Invoke-Checked "uv" $repArgs
    }
    "calibrate" {
        $calArgs = @("run", "python", "-m", "couchdive.calibrate", "--config", $Config)
        if ($Screen) { $calArgs += "--screen" }
        if ($Size) { $calArgs += @("--size", $Size) }
        if ($Zoom) { $calArgs += "--zoom" }
        if ($Models) { $calArgs += "--models"; $calArgs += ($Models -split '\s+' | Where-Object { $_ }) }
        Invoke-Checked "uv" $calArgs
    }
    "eval-intent" {
        $evArgs = @("run", "python", "-m", "couchdive.eval_intent", "--config", $Config)
        if ($Model) { $evArgs += "--model" }
        Invoke-Checked "uv" $evArgs
    }
    "server" {
        $cmd = "cd $LlamaDir && ./build/bin/llama-server -hf $HfModel --host $BindHost --port $Port $ServerFlags"
        Write-Host "wsl : $cmd"
        Invoke-Checked "wsl" @("-e", "bash", "-lc", $cmd)
    }
    "vram"           { Invoke-Checked "uv" @("run", "python", "scripts/check_vram.py") }
    "clean" {
        foreach ($p in @(".venv", ".pytest_cache", "logs")) {
            if (Test-Path $p) { Remove-Item -Recurse -Force $p }
        }
        Get-ChildItem -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force
    }
}
