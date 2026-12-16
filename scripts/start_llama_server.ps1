# Lance le serveur du modèle vision-langage (llama.cpp, build CUDA pour Windows).
# Télécharge llama.cpp : https://github.com/ggml-org/llama.cpp/releases (archive "win-cuda")
#
# Fichiers nécessaires dans models/ : les poids GGUF ET le projecteur d'images (mmproj).
# Vérifie sur Hugging Face qu'il existe un GGUF + mmproj pour le modèle choisi
# (GUI-Owl-1.5-8B, UI-TARS-1.5-7B...). Sinon, commence avec Qwen3-VL-8B-Instruct en GGUF.
# Pense à régler coord_mode dans config.yaml selon la famille du modèle.

param(
    [string]$Model  = "models\GUI-Owl-1.5-8B-Q4_K_M.gguf",
    [string]$Mmproj = "models\mmproj-GUI-Owl-1.5-8B-f16.gguf",
    [int]$Ctx       = 8192,
    [int]$Port      = 8080
)

# -ngl 99            : tout sur le GPU
# --cache-type-k/v   : cache KV en q8_0 (divise sa taille par 2)
# -fa on             : flash attention (requis pour le cache quantifié ;
#                      sur une ancienne version de llama.cpp, écris simplement -fa)
llama-server `
    -m $Model `
    --mmproj $Mmproj `
    -ngl 99 `
    -c $Ctx `
    -fa on `
    --cache-type-k q8_0 `
    --cache-type-v q8_0 `
    --host 127.0.0.1 `
    --port $Port
