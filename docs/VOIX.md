# Voix : reconnaissance fiable

Chaîne : micro (fréquence native) → 16 kHz → détection de parole → normalisation
→ Whisper (faster-whisper) → filtres et corrections → agent.

## 1. Whisper sur le GPU (cuBLAS)

ctranslate2, le moteur de faster-whisper, charge `cublas64_12.dll` **à la
première transcription**. Sans CUDA Toolkit, la DLL manque : Whisper annonce
« prêt (cuda) » puis plante au premier mot (`Library cublas64_12.dll is not
found`).

Correctif, gratuit et sans compte NVIDIA :

```powershell
.\tasks.ps1 sync     # = uv sync --extra cuda : installe nvidia-cublas-cu12 (~630 Mo)
```

- `voice/cuda_dll.py` ajoute `site-packages\nvidia\*\bin` au chemin des DLL
  (`os.add_dll_directory` + PATH) et précharge `cublasLt64_12.dll` puis
  `cublas64_12.dll` par leur chemin complet, avant de charger Whisper.
- Au démarrage, une transcription d'essai (1 s de silence) force le chargement
  de cuBLAS : si le GPU est inutilisable, le journal le dit **tout de suite**,
  avec la commande à lancer, et Whisper passe sur le CPU
  (`voice.whisper_warmup`).
- cuDNN n'est plus nécessaire : ctranslate2 ≥ 4.6 fait la convolution en CUDA
  pur, et sa roue Windows apporte déjà `cudnn64_9.dll`. Seule `cublas64_12.dll`
  est importée par `ctranslate2.dll` (vérifié sur la roue 4.9.3 cp314).
- Versions : ctranslate2 4.9.3 (CUDA 12), roue `nvidia-cublas-cu12` 12.9.2.10
  (`py3-none-win_amd64`, donc valable pour Python 3.14). La 12.9.3.13 n'a pas de
  roue Windows, d'où la borne `<12.9.3`. Pilote NVIDIA récent requis (≥ 525).
- Licence : la roue NVIDIA est gratuite mais **non libre** (EULA NVIDIA,
  redistribuable). Elle reste facultative (extra `cuda`), n'est pas incluse dans
  le dépôt, et `uv sync` sans `--extra cuda` installe un CouchDive 100 % libre
  (Whisper sur CPU).

## 2. Qualité de transcription

| Réglage (`voice.*`) | Effet |
|---|---|
| `whisper_model` | `large-v3-turbo` par défaut (mesure ci-dessous) ; `small` si la VRAM manque |
| `beam_size: 5` | recherche en faisceau : moins de mots déformés (1 = plus rapide) |
| `vocabulary` + `use_prompt` | `initial_prompt` de Whisper : liste de noms (Explorateur de fichiers, Téléchargements, Bloc-notes…) qui guide l'orthographe |
| `corrections` | groupe de 1 à 4 mots très proche (≥ 80 %) d'un terme du vocabulaire → remplacé : « exploiteur de chier » → « Explorateur de fichiers », « téléfergements » → « Téléchargements ». Prudent : jamais sur un mot outil, ni sur un verbe proche (« télécharger ») |
| phrase répétée | « Qu'est-ce que tu fais ? Qu'est-ce que tu fais ? » → gardée une fois (`collapse_repeats`) |
| `aliases` | réponse **entière** mal comprise : « Allait. » → « Allez » |
| `normalize`, `max_gain_db` | chaque phrase est amplifiée (pic à -3 dBFS, +30 dB au plus) : le micro est faible (pics -30 à -36 dBFS) |
| `language: fr`, `condition_on_previous_text: false` | langue forcée, chaque commande indépendante |

Le prompt est une liste de noms et non de commandes : sur du bruit, Whisper
recrache parfois son prompt ; une sortie faite uniquement de mots du prompt
(≥ 3 mots) est écartée, comme les sous-titres types (« Sous-titres réalisés
par… »). Le journal montre le texte corrigé et ce qui a été entendu :
`compris (0.4 s) : « Ouvre l'Explorateur de fichiers. » (entendu « Ouvre l'exploiteur de chier. »)`.

Le gain matériel reste le meilleur levier : Paramètres Windows > Son > Entrée >
Volume (ou « Amplification du micro » dans les propriétés du périphérique).

## 3. Faux déclenchements

Avant, webrtcvad seul décidait : des bruits à -60 dBFS (pics -35 à -48)
déclenchaient « parole détectée… » puis « rien de compréhensible », 1,6 s de
CPU à chaque fois. Désormais une trame de 30 ms n'est de la parole que si :

1. webrtcvad le dit ;
2. elle dépasse le **bruit de fond** de `snr_db` (12 dB). Le bruit de fond est
   estimé en continu hors parole (descend vite, remonte lentement) et affiché
   dans le journal de niveau ;
3. elle dépasse le plancher absolu `min_speech_dbfs` (-65 dBFS, conseillé par
   `.\tasks.ps1 mic` le 17/12 : bruit de fond -76 dBFS, voix vers -53 dBFS).
   Avec ce plancher, c'est l'écart au bruit de fond (-76 + 12 = -64 dBFS) qui
   décide. Si des bruits déclenchent encore « parole détectée… », remonte le
   plancher vers -55 (les bruits du 1er journal tournaient vers -55/-60).

`speech_start_ms` passe à 120 ms et `min_speech_ms` à 300 ms (clics, toux).

**Voix de l'agent** : le micro est ignoré pendant la synthèse vocale
(`mute_event`) et encore `tts_tail_ms` (400 ms) après ; une phrase en cours
d'enregistrement est jetée. L'agent ne transcrit donc pas sa propre voix.

## 4. Banc de comparaison : `tasks.ps1 stt-test`

```powershell
.\tasks.ps1 stt-test                          # 14 phrases, puis small, medium, large-v3-turbo
.\tasks.ps1 stt-test -Whisper large-v3-turbo  # un seul modèle, mêmes enregistrements
.\tasks.ps1 stt-test -Record                  # réenregistrer les phrases
```

1. Enregistre une fois 14 phrases types (`logs/stt/NN.wav`) : Entrée, puis tu
   lis la phrase ; l'enregistrement s'arrête après 0,8 s de silence.
2. Transcrit **les mêmes fichiers** avec chaque modèle, en réglage `ancien`
   (beam 1, sans prompt, sans normalisation ni correction) et `nouveau`
   (config.yaml) : la comparaison est équitable.
3. Affiche pour chaque phrase le texte et la latence, puis un tableau : taux de
   mots corrects (1 − WER, sans accents ni casse), phrases exactes, latence
   médiane et maximale, temps de chargement, VRAM prise (NVML), et conseille le
   modèle le plus juste sous 1 s de latence médiane (`--max-latency`).
   Détail dans `logs/stt.csv`.

Le premier passage télécharge chaque modèle depuis Hugging Face (small ~0,5 Go,
medium ~1,5 Go, large-v3-turbo ~1,6 Go). Lance-le avec llama-server démarré pour
voir si la VRAM tient (budget : `docs/VRAM_BUDGET.md`).

### Résultat du 17/12/2026 (Windows, RTX 4070 Super)

| Modèle | Réglage | Mots corrects | Phrases exactes | Latence méd. / max | VRAM |
|---|---|---|---|---|---|
| small | ancien | 80 % | 9/14 | 0,09 / 0,16 s | 0,47 Go* |
| small | nouveau | 87 % | 10/14 | 0,11 / 0,17 s | 0,33 Go |
| medium | ancien | 86 % | 9/14 | 0,17 / 0,30 s | 0,97 Go |
| medium | nouveau | 91 % | 12/14 | 0,19 / 0,32 s | 0,97 Go |
| large-v3-turbo | ancien | 85 % | 9/14 | 0,12 / 0,14 s | 0,87 Go |
| large-v3-turbo | nouveau | **91 %** | **12/14** | **0,12 / 0,15 s** | 0,87 Go |

\* contexte CUDA compris (1er modèle chargé). cuBLAS a été trouvé à chaque
chargement : plus de repli CPU. Choix : **large-v3-turbo** (aussi juste que
medium, aussi rapide que small). Restent faux : « Double-clique » écrit
« Double-clic » (même sens), et la phrase 13, enregistrée 5,5 s et transcrite en
double par les 6 combinaisons, ancien réglage compris : elle a très
probablement été dite deux fois (une boucle de Whisper varierait d'un modèle à
l'autre). Elle est désormais gardée une fois. Le 1er chargement d'un modèle
(~75 s) est son téléchargement.

## Mesures dans le journal

`compris (x s)` = latence de transcription seule. La latence totale d'une
commande = fin de phrase (`silence_ms`, 0,6 s) + transcription + étapes de
l'agent (`logs/steps.csv`).
