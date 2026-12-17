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
| Whisper **large-v3-turbo** | int8_float16, CUDA | ~1,0 Go (mesuré, voir ci-dessous) |
| Synthèse vocale | CPU | 0 Go |
| **Total** | | **≈ 8,9 – 10,6 Go** |

Marge restante : ~1,5 Go. C'est confortable tant que tu ne lances pas un jeu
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
de contexte suffisent largement (plusieurs écrans : voir plus bas).

## Plusieurs écrans (`perception.monitors`)

Par défaut (`active`), une seule image par étape : celle de l'écran où se trouve
la fenêtre au premier plan. Le budget ci-dessus ne change pas, quel que soit le
nombre d'écrans branchés.

Avec `all` ou une liste, l'agent envoie **une image par écran**, chacune réduite à
`multi_max_width` (1024 par défaut), plafonnée à `max_screens` images. On n'assemble
pas tout en une seule image géante : sur un 2560x1440 + 1920x1080 côte à côte, une
image unique de 1280 px de large réduirait chaque écran d'un facteur 3,5 et rendrait
les petits boutons illisibles pour un modèle 8B.

Estimation pour Qwen3-VL (environ un token visuel par carré de 32x32 px de l'image
envoyée ; **à mesurer**, ces chiffres ne sont pas relevés sur la machine) :

| Réglage | Images | Tokens visuels | Effet |
|---|---|---|---|
| `active`, `max_width: 1280` (16:9) | 1 | ~920 | référence |
| `all`, 2 écrans, `multi_max_width: 1024` | 2 | ~1 150 | +25 % de tokens |
| `all`, 3 écrans, `multi_max_width: 1024` | 3 | ~1 730 | +90 % de tokens |
| `all`, 2 écrans, `multi_max_width: 1280` | 2 | ~1 840 | ×2 |

- **VRAM** : le cache KV est réservé pour tout le contexte (8192) au lancement de
  llama-server, il ne grossit pas. Les tampons de l'encodeur d'images dépendent de
  la plus grande image (les images sont encodées l'une après l'autre), donc ils ne
  grossissent pas non plus tant que `multi_max_width ≤ max_width`. Le risque est de
  **remplir le contexte** : garde moins de ~4 000 tokens visuels par étape.
- **Latence** : l'encodage des images et le préremplissage croissent à peu près avec
  le nombre de tokens visuels. Compte environ +25 % de `model_s` pour deux écrans à
  1024 px et le double pour deux écrans à 1280 px, à vérifier dans `logs/steps.csv`
  (colonne `screens` = nombre d'images de l'étape).
- **Précision** : à 1024 px, un écran 2560x1440 est réduit 2,5 fois (contre 2 fois
  à 1280). Si les clics par coordonnées deviennent moins précis, reste en `active`
  ou monte `multi_max_width`.
- llama-server doit accepter plusieurs images dans un même message (c'est le cas
  des versions récentes de llama.cpp pour Qwen3-VL, **non vérifié ici**). S'il
  n'en lit qu'une, reste en `active`.

## Taille de Whisper

Mesure réelle du 17/12/2026 (`tasks.ps1 stt-test`, 14 phrases, RTX 4070 Super,
int8_float16, réglage `nouveau`). VRAM = hausse de la mémoire GPU (NVML) au
chargement ; le 1er modèle chargé paie aussi le contexte CUDA (~0,14 Go).

| Modèle | Mots corrects | Phrases exactes | Latence médiane / max | VRAM |
|---|---|---|---|---|
| small | 87 % | 10/14 | 0,11 / 0,17 s | 0,33 Go (+ contexte : 0,47 Go) |
| medium | 91 % | 12/14 | 0,19 / 0,32 s | 0,97 Go |
| **large-v3-turbo** (défaut) | 91 % | 12/14 | 0,12 / 0,15 s | 0,87 Go (+ contexte : ~1,0 Go) |

large-v3-turbo est aussi juste que medium, presque aussi rapide que small, et
coûte ~0,5 Go de plus que small. Les 2 phrases ratées restantes : « Double-clique »
écrit « Double-clic » (même sens pour l'agent) et une phrase dite deux fois (voir
`docs/VOIX.md`). Si la VRAM déborde : `whisper_model: small` (-0,5 Go) ou les
leviers ci-dessous.

## Leviers si ça déborde (du plus au moins efficace)

1. **Whisper small** (`whisper_model: small`) : -0,5 Go, 87 % de mots corrects au lieu de 91 %.
   **Whisper sur CPU** (`whisper_device: cpu`) : -1 Go, transcription bien plus lente (à mesurer avec `stt-test -Whisper small`).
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
