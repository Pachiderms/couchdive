# Précision des clics

## Mesurer d'abord : `calibrate`

```powershell
.\tasks.ps1 calibrate              # mire 2560x1440 : 15 cibles (texte, petit texte, icônes, petites icônes)
.\tasks.ps1 calibrate -Screen      # vrai écran : boutons de la fenêtre au premier plan (UIA)
.\tasks.ps1 calibrate -Zoom        # mesure aussi le passage zoom
uv run python -m couchdive.calibrate --size 1920x1080
```

Il faut seulement que llama-server tourne. La mire marche partout (même depuis
WSL2). Le mode écran demande Windows ; tu as 5 s pour mettre la fenêtre à tester
au premier plan.

La commande affiche, pour chaque cible, la vérité, le point du modèle et l'écart
en pixels de l'écran. Elle donne ensuite l'erreur **médiane**, la moyenne sans
aberrations, le nombre d'**aberrations** (> 100 px : le modèle a visé autre chose),
le **biais médian** (dx, dy) et le taux de points tombés dans la cible, au total
et par sorte de cible (texte, petit texte, icône, petite icône). L'image annotée
est enregistrée dans `logs/calibration/` : vert = vérité, rouge = modèle,
orange = zoom.

- **Biais médian net** : erreur de chaîne (mauvais `coord_mode`, mauvais écran,
  image rembourrée, DPI). Ce n'est pas le modèle.
- **Médiane faible + quelques aberrations** : chaîne juste, échecs ponctuels du
  modèle (cible confondue avec une autre ou introuvable).
- **Erreur dispersée sans biais** : limite de précision du modèle.
- Deux cibles différentes avec le même point : réponse dupliquée. La commande
  redemande alors une fois en signalant au modèle à quoi correspond ce point.

Les médianes remplacent les moyennes depuis le premier calibrage : une seule
cible confondue à 984 px tirait la moyenne et faisait conclure à tort à un biais.

### Premier calibrage (17/12, Qwen3-VL-8B-Instruct Q4_K_M, 2560x1440 → 1280x704)

- 7 cibles sur 9 dans la cible, erreur médiane **~10 px**, de 1 à 14 px : la
  chaîne de coordonnées est juste.
- Les deux échecs (« Précédent » introuvable, « Réglages » confondu avec
  « Options ») venaient de **la mire** : la police intégrée de Pillow n'a pas
  les accents, ces deux étiquettes s'affichaient avec des carrés à la place
  des « é ». Corrigé : police système (Segoe UI, Arial ou DejaVu), sinon les
  accents sont retirés.
- Le zoom n'a pas aidé (médiane 12 px contre 10, et un point déplacé de 87 px
  vers un autre élément) : `agent.zoom` est désormais **désactivé** par défaut.

## Comparer des modèles

Un seul GPU : les modèles passent l'un après l'autre. La commande mesure le
premier, puis, si le serveur suivant ne répond pas, attend que tu le lances et
que tu appuies sur Entrée (« passer » pour l'ignorer).

```powershell
# terminal 1 : modèle actuel
.\tasks.ps1 server
# terminal 2 : URL,coord_mode[,align] (align par défaut : 32 en norm1000, 28 en pixel)
.\tasks.ps1 calibrate -Models "http://127.0.0.1:8080/v1,norm1000 http://127.0.0.1:8081/v1,norm1000 http://127.0.0.1:8082/v1,pixel"
# quand il le demande, arrête le serveur 1 et lance le suivant, par exemple :
.\tasks.ps1 server -Port 8081 -HfModel mradermacher/GUI-Owl-1.5-8B-Instruct-GGUF:Q4_K_M
```

À la fin, un tableau compare : erreur médiane, cibles atteintes, aberrations,
icônes et petits éléments atteints, secondes par localisation.
- La commande relit aussi les réponses avec l'autre `coord_mode` : si l'erreur y
  est bien plus faible, elle le dit.

Pendant l'utilisation, `debug.save_clicks: true` enregistre dans `logs/debug/`
chaque capture envoyée avec les points visés (rouge = modèle, orange = zoom,
vert = clic réel, cadre bleu = zone du zoom).

## La chaîne de coordonnées, vérifiée

1. **Format de Qwen3-VL** : coordonnées **relatives, de 0 à 1000** (documentation
   de Qwen3-VL). `coord_mode: norm1000` est donc juste pour Qwen3-VL-8B-Instruct,
   GUI-Owl-1.5 et Holo2 (dérivés de Qwen3-VL). UI-TARS-1.5 (dérivé de Qwen2.5-VL)
   répond en **pixels de l'image redimensionnée** : `coord_mode: pixel`.
2. **Taille de l'image** : un écran 2560x1440 est réduit à 1280 px de large (÷ 2).
   llama-server (code actuel de `mtmd`) étire ensuite l'image au multiple de 32 le
   plus proche, sans rembourrage : 1280x720 devient 1280x704. En `norm1000`, cet
   étirement ne fausse rien. En `pixel`, le modèle répond dans le repère 1280x704
   alors que le client croyait 1280x720. D'anciennes versions de llama.cpp
   rembourraient l'image au lieu de l'étirer : le point se décalait alors vers le
   bas. **Correction** : le client envoie déjà une taille alignée
   (`perception.align: 32`, ou 28 pour UI-TARS-1.5) : le repère du modèle est
   exactement l'image envoyée, quelle que soit la version de llama-server.
3. **Arrondi** : x/1000 × (largeur − 1), écart < 1 px. Négligeable.
4. **DPI** : tes écrans sont à 100 %, et le processus est en Per-Monitor V2. Ce
   n'est pas la cause.
5. **Mauvais écran (cause probable avant la PR multi-écrans)** : l'ancien code
   prenait la sortie dxcam n°0, qui n'est pas forcément l'écran principal. Si
   c'était le 1080p, l'agent voyait le second écran mais cliquait sur le
   principal : tous les clics tombaient à côté. Depuis la PR multi-écrans,
   chaque capture est associée à son écran par son nom Windows, et les
   coordonnées sont décalées vers le bon écran.

## Ce qui améliore la précision

| Levier | Réglage | Coût |
|---|---|---|
| Arbre UIA : `element_id` quand l'élément est listé | `perception.use_uia: true` | aucun |
| Aimantation : un clic par coordonnées qui tombe sur un bouton, un onglet, un élément de menu… (≤ 700x160 px) clique en son centre ; 12 px de tolérance | `agent.snap_to_uia`, `agent.snap_radius_px` | aucun |
| Zoom : recadrage de 768 px autour du point en pleine résolution, puis nouvelle demande. **Désactivé** : n'a pas aidé au premier calibrage. À réactiver seulement si `calibrate -Zoom` montre un gain | `agent.zoom`, `agent.zoom_crop_px` | +1 appel au modèle par clic (~0,4 s mesuré), colonne `zoom_s` |
| Réponse dupliquée : un clic aux mêmes coordonnées que le précédent pour une autre cible (`target`) est redemandé une fois au lieu d'être exécuté | toujours actif | 1 appel de plus, rarement |
| Image plus grande | `perception.max_width: 1920` → 1920x1088, ~2 000 tokens au lieu de ~880 | plus de latence et de tampons GPU, à mesurer avec `check_vram.py` |

Sécurité : le garde-fou voit maintenant le bouton sous un clic par coordonnées.
Un clic sur « Envoyer » demande une confirmation même sans `element_id`.

`logs/steps.csv` gagne les colonnes `zoom_s` et `target_source` (`uia`,
`modele`, `zoom`, `modele+uia`, `zoom+uia`).

## Fusion UIA + modèle : ce qui est fait, ce que je propose

Fait : liste numérotée des éléments UIA dans le message (le modèle répond
`element_id`, clic exact au centre) ; aimantation d'un clic par coordonnées sur
le bouton UIA sous le point ; garde-fou sur l'élément réellement visé.

Proposé, par ordre d'intérêt :

1. **Numéros dessinés sur la capture** (« set-of-marks ») : un petit numéro à côté
   de chaque élément UIA, le même que dans la liste. Le modèle relie alors une
   icône sans nom (corbeille, engrenage) à son numéro au lieu de deviner des
   coordonnées. C'est le levier le plus fort pour les icônes et les petits
   éléments, au prix d'une capture un peu chargée (limiter aux éléments de la
   fenêtre active, 40 au plus).
2. **Noms d'éléments plus riches** : ajouter `AutomationId` et `HelpText` (infobulle)
   quand `Name` est vide ; beaucoup d'icônes n'ont qu'une infobulle.
3. **Choix guidé** : quand le point du modèle tombe à moins de ~30 px de plusieurs
   éléments UIA, renvoyer au modèle ces 2-3 candidats (nom + numéro) et lui faire
   choisir, plutôt que d'aimanter au plus proche.
4. **Banc de tâches réel** : 10 tâches fixes (Bloc-notes, Explorateur, Paramètres,
   navigateur) pour mesurer le taux de réussite par tâche, comme le demande
   AGENTS.md, avant et après chaque changement.

## Autres modèles de grounding (à comparer avec `calibrate`)

Vérifié le 17/12/2026 sur Hugging Face :

| Modèle | Base | GGUF + mmproj | `coord_mode` | `align` |
|---|---|---|---|---|
| Qwen3-VL-8B-Instruct (actuel) | — | officiel (`Qwen/Qwen3-VL-8B-Instruct-GGUF`) | norm1000 | 32 |
| **GUI-Owl-1.5-8B-Instruct** | Qwen3-VL | oui : `mradermacher/GUI-Owl-1.5-8B-Instruct-GGUF`, Q4_K_M 5,1 Go + mmproj Q8_0 0,9 Go | norm1000 (base Qwen3-VL ; à confirmer avec `calibrate`) | 32 |
| UI-TARS-1.5-7B | Qwen2.5-VL | `Mungert/UI-TARS-1.5-7B-GGUF` : liste de fichiers incohérente (Q4_K_M annoncé mais absent, mmproj non visible) | pixel | 28 |
| Holo2-4B (Apache 2.0) | Qwen3-VL-4B-Thinking | pas de GGUF trouvé pour Holo2-4B (il y en a pour Holo-3.1-4B, communautaires) | norm1000 probable | 32 |

**Recommandation** : essayer d'abord GUI-Owl-1.5-8B-Instruct. Il est spécialisé
dans les interfaces, a la même base que le modèle actuel (rien à changer
dans le code ni les réglages), et tient dans le même budget VRAM (~1 Go de plus
avec le mmproj f16, mieux vaut le Q8_0) :

```powershell
.\tasks.ps1 server -HfModel mradermacher/GUI-Owl-1.5-8B-Instruct-GGUF:Q4_K_M
.\tasks.ps1 calibrate
```

Si `-hf` ne trouve pas le mmproj de ce dépôt, télécharge le GGUF et le mmproj et
lance llama-server avec `-m` et `--mmproj`.

Pour UI-TARS-1.5 il faudrait en plus : `coord_mode: pixel`, `align: 28`, et un
adaptateur de son format d'action natif (`click(start_box='(x,y)')`) dans
`agent/actions.py`, car il suit mal un format JSON imposé. Le calibrage lit déjà
ce format.

Comparer les modèles : même mire (`--size` de ton écran, même `--targets`), puis le
mode `--screen` sur 2 ou 3 applications ; noter l'erreur médiane, le taux dans la
cible et la latence. Le taux de réussite par tâche reste à mesurer sur un banc de
tâches fixe.
