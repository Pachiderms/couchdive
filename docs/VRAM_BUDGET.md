# Budget VRAM — RTX 4070 Super (12 Go)

Estimations à vérifier sur ta machine avec `python scripts/check_vram.py`
(lance-le avant et après le démarrage de chaque composant).

## Configuration recommandée (≈ 10 Go)

| Composant | Réglage | VRAM estimée |
|---|---|---|
| Affichage Windows + navigateur | (pas de GPU intégré sur le 12600**KF**) | 0,6 – 1,2 Go |
| Contexte CUDA llama-server | — | ~0,3 Go |
| Poids du modèle 8B | GGUF **Q4_K_M** | ~4,9 Go |
| Encodeur d'images (mmproj) | f16 (ou Q8 si dispo) | 0,6 – 1,3 Go |
| Cache KV | contexte 8192, **q8_0** | ~0,6 Go |
| Tampons de calcul (image ~1300 tokens) | — | 0,4 – 0,8 Go |
| Whisper **small** | int8, CUDA | ~0,6 Go |
| Synthèse vocale | CPU | 0 Go |
| **Total** | | **≈ 8,5 – 10,2 Go** |

Marge restante : ~2 Go. C'est confortable tant que tu ne lances pas un jeu
ou un autre modèle en parallèle.

## Calcul du cache KV (pour adapter)

Pour un modèle type Qwen3-8B (36 couches, 8 têtes KV, dimension 128) :

```
par token = 2 (K et V) × 36 × 8 × 128 × octets
f16  : 2 × 36 × 8 × 128 × 2 = 147 Ko/token  ->  8192 tokens ≈ 1,2 Go
q8_0 : ≈ moitié                               ->  8192 tokens ≈ 0,6 Go
```

Une capture de 1280×720 coûte environ 1 000 à 1 500 tokens visuels selon le
modèle. Avec une seule image par étape et l'historique en texte, 8192 tokens
de contexte suffisent largement.

## Leviers si ça déborde (du plus au moins efficace)

1. **Whisper sur CPU** (`whisper_device: cpu`) : -0,6 Go, +0,3–0,6 s de transcription.
2. **Réduire `max_width`** (1280 -> 1024) : moins de tokens visuels, cache et tampons plus petits.
3. **Contexte 6144** au lieu de 8192.
4. **Modèle 4B** (GUI-Owl-1.5-4B, Holo2-4B) : -2,5 Go, mais moins bon en planification.
5. **Q4_K_S / IQ4_XS** au lieu de Q4_K_M : -0,3 à -0,5 Go, légère perte de qualité.

## À éviter

- **32B, même en Q3** : ~15 Go minimum, ne rentre pas. Un déport partiel en RAM
  fait tomber la vitesse à quelques tokens/s, inutilisable pour un agent.
- **Deux modèles vision chargés en même temps** (petit + gros, plan 3) : possible
  seulement avec un 2B + un 4B, ou en passant Whisper sur CPU.
- **vLLM sans réglage** : il réserve ~90 % de la VRAM par défaut. Si tu l'essaies,
  mets `--gpu-memory-utilization 0.70` et lance Whisper sur CPU.
