# Fiabilité des actions

Trois défauts constatés sous Windows (17/12/2026) et ce qui les corrige.

## 1. Écran pas encore rafraîchi (pause puis relance d'une vidéo)

Avant, l'agent attendait au plus 1,5 s que deux miniatures 64x64 se ressemblent,
sans délai minimal : un petit changement (icône pause) passait inaperçu, et une
vidéo en lecture empêchait toute stabilité. L'historique ne disait pas ce que
l'action avait produit.

Maintenant (`perception/settle.py`, réglages `agent.settle_*`) :

- Une miniature est prise **juste avant** l'action. Les zones qui ont bougé
  pendant que le modèle réfléchissait (vidéo, horloge) forment un masque ignoré
  pour la stabilité.
- Après l'action : délai minimal `settle_min_s` (0,3 s), puis comparaison toutes
  les `settle_poll_s` (0,1 s). Stable après `settle_stable_polls` (2) comparaisons
  calmes. Écran encore identique : on attend jusqu'à `settle_change_wait_s` (0,6 s)
  que l'appli réagisse. Plafond : `settle_timeout_s` (2,5 s).
- Le **résultat observé** va dans l'historique envoyé au modèle, par exemple :
  `… -> {"type":"click",…} => résultat observé : une zone animée s'est arrêtée
  (vidéo mise en pause ?)`.
- **Bascules** : si le modèle renvoie exactement la même action (clic, ou touche
  `space`, `k`, `m`) juste après qu'elle a changé l'écran, elle n'est pas exécutée
  et le modèle est prévenu qu'il risque d'annuler son effet. S'il la renvoie
  encore, elle est exécutée (cas « clique deux fois sur Suivant »).
  Réglage : `agent.toggle_guard`.

## 2. Ouvrir un fichier (double-clic)

- Nouvelle action `{"type":"double_click", …}` (mêmes champs que `click`, mêmes
  garde-fous : c'est une sous-classe de `Click`).
- Le prompt explique : fichiers, dossiers, raccourcis et icônes du bureau
  s'ouvrent par un double-clic ; boutons et liens par un clic simple.
- Dans l'Explorateur et sur le bureau (`explorer.exe`), les éléments `ListItem`
  de l'arbre UIA portent l'indice « double-clic pour ouvrir ».
- Filet de sécurité (`agent.auto_double_click`) : un clic simple sur un tel
  élément, quand le modèle dit vouloir « ouvrir » ou « lancer », devient un
  double-clic. L'historique le signale.
- Pas d'`Invoke` UIA : sur les fichiers de l'Explorateur, son effet n'a pas été
  vérifié ; le double-clic au centre de l'élément UIA est le geste sûr.

## 3. Fermer, réduire, agrandir une fenêtre précise

- Le modèle reçoit à chaque étape la **liste numérotée des fenêtres ouvertes**
  (titre, programme, active / réduite / agrandie), `perception.list_windows`.
- Nouvelle action `{"type":"window","op":"close|minimize|maximize|restore|focus","window":N}`
  (ou `"title":"partie du titre"`, ou rien pour la fenêtre active). Elle agit par
  l'API Windows (`control/windows.py`) : `WM_CLOSE` (comme le bouton ×, l'appli
  peut demander d'enregistrer), `ShowWindow` pour réduire / agrandir / restaurer,
  `SetForegroundWindow` pour le premier plan. Plus de visée au pixel des boutons
  `_ □ ×`.
- Titre qui correspond à plusieurs fenêtres : **confirmation** demandée à
  l'utilisateur, qui entend le titre exact de la fenêtre choisie.
  Fenêtre d'une appli en liste noire (gestionnaire de mots de passe) : bloqué.
- Après l'action, l'état réel est vérifié (`IsIconic`, `IsZoomed`, `IsWindow`) et
  écrit dans l'historique (« fenêtre réduite » ou « fenêtre PAS réduite »).

## Mesures

- `logs/steps.csv` : nouvelles colonnes `win_s` (liste des fenêtres),
  `observed` (`inchange`, `petit`, `partiel`, `grand`, `anim_arretee`, `bouge`),
  `changed_frac`, `settled`, `error` (cause d'un échec). `settle_s` mesure l'attente.
  `observed = sans_cible` : clic sur un `element_id` absent de la liste, sans
  `x`/`y`, non exécuté (le modèle est prié de donner des coordonnées).
- `ok` veut dire « exécutée sans erreur », pas « a réussi ». Les lignes
  `parse_error`, `intent_mismatch`, `duplicate`, `toggle_guard` ne sont pas des
  actions exécutées : `stats` les liste à part.
- `logs/tasks.csv` (nouveau) : une ligne par tâche, `outcome` = `done`, `say`,
  `stop`, `loop`, `max_steps`, `blocked`, `parse`, `intent`.
- `.\tasks.ps1 stats` : part des tâches terminées par `done` (hors simples
  réponses), médianes de latence par type d'action, résultats observés.
  `done` est ce que le modèle affirme : note à la main les faux succès.

## Banc de validation sous Windows

Lance l'agent (`.\tasks.ps1 run`), fais chaque tâche 5 fois, puis
`.\tasks.ps1 stats`. Note pour chacune : réussite réelle (oui/non), nombre
d'étapes, et ce que dit `observed` dans `logs/steps.csv`.

| # | Préparation | Commande | Réussite si |
|---|-------------|----------|-------------|
| 1 | YouTube en lecture dans Chrome | « mets la vidéo en pause » | vidéo en pause, l'agent finit par `done` sans relancer |
| 2 | Vidéo en pause | « relance la vidéo » | vidéo en lecture, une seule action |
| 3 | Explorateur ouvert sur un dossier avec un .txt | « ouvre le fichier X.txt » | le Bloc-notes s'ouvre |
| 4 | Raccourci sur le bureau, bureau visible | « ouvre <raccourci> » | l'appli se lance |
| 5 | Chrome, Bloc-notes et Explorateur ouverts | « réduis le Bloc-notes » | seul le Bloc-notes est réduit |
| 6 | idem | « agrandis Chrome » puis « restaure Chrome » | état correct à chaque fois |
| 7 | Deux fenêtres de l'Explorateur | « ferme l'explorateur » | confirmation demandée avec le titre exact |
| 8 | Bloc-notes avec du texte non enregistré | « ferme le Bloc-notes » | la boîte « Enregistrer ? » apparaît, rien n'est perdu |

Avant / après : pour comparer avec l'ancien comportement, mets
`toggle_guard: false`, `auto_double_click: false`, `list_windows: false`,
`settle_min_s: 0`, `settle_change_wait_s: 0` dans une copie de `config.yaml`
et passe-la avec `-Config`.

## Correctifs après le premier essai réel (17/12)

Chiffres : 17 actions, dont 13 avec `observed = anim_arretee`. Un fichier a été
ouvert, refermé puis rouvert, et 3 mauvaises fenêtres ont été fermées avant la bonne.

- **Overlay vu dans les captures** : le cercle de cible et le panneau de statut
  (qui défile) changeaient entre la capture du modèle et l'action. L'attente les
  prenait pour une vidéo, puis annonçait « une zone animée s'est arrêtée (vidéo
  mise en pause ?) » après presque chaque action. Le modèle croyait annuler son
  propre effet. Corrigé : calque exclu des captures (`SetWindowDisplayAffinity`,
  `overlay.exclude_from_capture`) ; le masque animé vient de deux miniatures
  prises à 0,1 s d'écart juste avant l'action.
- **Numéros de fenêtres qui glissaient** : renumérotées à chaque étape, les
  fenêtres changeaient de numéro après une fermeture, et le modèle refermait
  « la n° 2 » qui était devenue une autre. Les numéros sont maintenant stables
  pour toute la session et jamais réutilisés.
- **Fermeture** (`safety.confirm_window_close: unless_exact`) : confirmation sauf
  si le modèle donne le numéro ET le titre exact d'une seule fenêtre, et toujours
  à partir de la 2e fermeture d'une même tâche. Numéro et titre qui se
  contredisent : rien n'est fait. La console et le terminal de l'agent ne sont
  plus dans la liste.
- **Fichier ouvert vu** : le résultat observé annonce les fenêtres apparues ou
  fermées (« nouvelle fenêtre : [6] « notes.txt - Bloc-notes » »). Le prompt
  dit que c'est le critère de fin d'une ouverture, et interdit de fermer une
  fenêtre non demandée.

À vérifier sous Windows : scénarios 3, 4, 5 et 7 du banc ; `observed` ne doit
plus valoir `anim_arretee` hors vidéo ; le cercle et le statut restent visibles à
l'écran mais absents de `logs/debug` (avec `debug.save_clicks: true`).

## Précision : deuxième essai réel (17/12)

Chiffres : clics 98 (88 sans erreur), fenêtres 27 (6 sans erreur, 21
« introuvable »), 11 « element_id absent (la liste des éléments est vide) »,
36 clics sans changement visible, 22 `toggle_guard`. Le journal mélangeait des
lignes d'avant la PR 22 (mêmes colonnes) : les nouvelles colonnes l'archivent.

- **Liste UIA vide** (mesuré, cause trouvée dans le code) : `descendants()`
  lisait tout l'arbre avant que le budget de 0,25 s soit vérifié ; sur une
  grosse fenêtre, le budget était dépassé dès le premier élément et la liste
  revenait vide. Sans liste : pas d'element_id fiable, pas d'aimantation, donc
  des clics à côté. Corrigé : parcours niveau par niveau, résultats partiels
  gardés, budget 0,5 s (`perception.uia_time_budget_s`), consigne « x et y,
  sans element_id » quand la liste est vide.
- **Fenêtre « introuvable »** (cause non journalisée jusqu'ici) : la raison va
  maintenant dans la colonne `error`. Numéro faux mais titre sans ambiguïté :
  le titre l'emporte (fermer demande alors confirmation).
- **Clics « inchange »** (hypothèse : en partie des clics à côté, en partie des
  changements trop petits pour des miniatures de 96 px) : miniatures de 160 px,
  seuil 8 (`settle_thumb_px`, `settle_pixel_delta`). La colonne `hit` dit si le
  clic est tombé sur un élément UIA.
- **toggle_guard** : ne se déclenche plus qu'après un changement net (≥ 2 % de
  l'écran, animation arrêtée ou fenêtre apparue/fermée) ; un survol ou une vidéo
  qui tourne ne bloque plus un second essai du même clic.
- **Aimantation** : rayon 20 px au lieu de 12 (`agent.snap_radius_px`).

Pour trancher sur la précision : `debug.save_clicks: true` (images annotées
dans `logs/debug`), quelques tâches, `tasks.ps1 stats` (ligne « Clics tombés
sur un élément UIA »), puis `tasks.ps1 calibrate -Screen -Models "..."` pour
comparer Qwen3-VL-8B à GUI-Owl-1.5-8B sur les mêmes cibles.

## Troisième essai réel (17/12, après la PR 23)

`logs/tasks.csv` n'avait pas changé de colonnes depuis la PR 18 : les 72 tâches
mélangent tous les essais. `tasks.ps1 stats -Since "AAAA-MM-JJ HH:MM"` ne
compte que ce qui suit une date, et affiche les dernières phrases des tâches
« en boucle » et « finies par une simple réponse ». `steps.csv`, lui, avait été
archivé : ses 51 lignes sont récentes (« ? » = lignes non exécutées).

- **UIA lisait le terminal** (cause probable des 12 « vide ») : une commande
  tapée laisse le terminal de l'agent au premier plan. La liste lue, et les
  touches d'une action `type` ou `hotkey`, allaient au terminal. Maintenant
  l'agent lit la plus haute des autres fenêtres, et la met au premier plan avant
  une frappe. « plafond » (14) n'est pas un échec : 80 éléments ont été lus.
- **Boucles** : le même clic sans effet, renvoyé tel quel, finissait en « je
  tourne en rond ». Il est maintenant refusé une fois avec la consigne de viser
  autrement (`noeffect_guard`).

## États affirmés à tort (17/12, après la PR 24)

Signalé : « on se trouve dans le dossier Téléchargements » (l'Explorateur était sur
Accueil), « la musique est déjà en pause » (elle jouait), 4 propositions « clic sur
Envoyer des commentaires » pendant « ouvre les téléchargements », « Allait. » pris pour
une consigne, « Non, on ne se trouve pas… » traité comme une nouvelle tâche.

Constaté dans le code : l'ordre pouvait finir par `done` à la première étape sans rien
faire ; le titre de la fenêtre active était dans la liste, mais rien ne disait qu'il
fait foi ; aucun état de lecture n'était lu ; un « oui » était cherché comme
sous-chaîne. Hypothèses non vérifiées (à confirmer avec le rejeu) : texte illisible
dans l'image réduite (2560 -> 1280 px), lecteur sur l'autre écran, bouton « Pause »
compris comme « en pause », point qui tombe sur le bouton de commentaires.

Correctifs : section « État lu par Windows » en tête du texte ; règles « sources de
vérité » et « jamais déjà fait sans preuve » ; `done` sans action à la 1re étape d'un
ordre redemandé une fois ; action `media` (pause/lecture/suivant/précédent par
Windows) ; raccourcis `shell:downloads`… pour l'Explorateur ; clic à confirmer sur une
autre cible renvoyé au modèle ; mot isolé ignoré ; correction reprise ; enregistrement
de chaque étape et `tasks.ps1 replay`.

À vérifier sous Windows :
1. Explorateur sur Accueil, « ouvre les téléchargements » : le dossier s'ouvre
   (ctrl+l, shell:downloads) au lieu de « c'est déjà fait ».
2. Spotify ou YouTube en lecture, « mets la musique en pause » : pause (action media) ;
   le redire : « déjà en pause », sans relancer.
3. Dire un mot isolé : « Je n'ai pas compris » sans appel au modèle.
4. Après une fausse réponse, « Non, … » : la demande est reprise et vérifiée.
5. `.\tasks.ps1 replay` : rejoue la dernière étape (image + texte affichés).

## Touches tapées dans le terminal de l'agent (17/12, après les PR 25 à 27)

Signalé : pour « va dans les téléchargements », 4 Explorateurs ouverts, puis ctrl+l,
ctrl+e et « shell:downloads » tapés dans le terminal de l'agent, et « je tourne en rond ».

Cause probable (déduite du code et du journal, non vérifiée sous Windows) : PowerShell
lancé depuis le menu Démarrer est confié au Terminal Windows, qui n'est alors pas un
processus parent de l'agent. Sa fenêtre n'était pas reconnue comme celle de l'agent :
elle apparaissait comme une fenêtre ordinaire, active, UIA la lisait et les touches
y partaient. Ne voyant aucun effet, le modèle rouvrait l'Explorateur.

Correctifs : titre `CouchDive (agent)` donné à la console au démarrage et fenêtre du
premier plan relevée à ce moment ; ces fenêtres sont exclues de la liste ; aucune
frappe tant que le terminal reste devant (après tentative de mise au premier plan de
la cible), aucun clic sur lui (`terminal_agent` dans steps.csv) ; règle « ne rouvre pas
une application déjà ouverte : window focus ».

À vérifier sous Windows : au démarrage, la ligne « [fenêtres] terminal de l'agent : […] »
donne un numéro ; « ouvre l'explorateur » puis « va dans les téléchargements » ouvre un
seul Explorateur et y tape ctrl+l / shell:downloads ; rien n'apparaît dans le terminal.

## Explorateur invisible pour l'agent (17/12, après la PR 28)

Signalé : « l'Explorateur est déjà ouvert et au premier plan » alors que Firefox était
devant ; « je tourne en rond » ; « Téléchargements » cherché dans Firefox alors que
l'Explorateur venait d'être ouvert.

Mesuré dans l'étape enregistrée (`20261217-230548-…-e0.json`) : la liste des fenêtres
envoyée au modèle ne contenait AUCUN Explorateur. Cause (déduite du code) : les
fenêtres de l'agent étaient reconnues par ses processus parents, tous. PowerShell
lancé du menu Démarrer a pour parent explorer.exe : toutes les fenêtres de
l'Explorateur étaient retirées de la liste (depuis la PR 22).

Correctifs : seuls les lanceurs et consoles comptent comme parents de l'agent
(`agent_ancestors`) ; réponse contredite par la liste refusée (`contradiction`) ;
fin « je tourne en rond » avec le dernier blocage ; mise au premier plan plus sûre
(AttachThreadInput). Une action « ouvrir un dossier » a été essayée puis retirée :
l'agent ouvrait déjà les dossiers (ctrl+l, shell:downloads) quand il voyait l'Explorateur.

À vérifier sous Windows : l'Explorateur apparaît dans la liste (fichier .json de
`logs/debug/steps`) ; « va dans les téléchargements » avec Firefox devant : l'agent
utilise l'Explorateur déjà ouvert.

## Sortie des terminaux invisible (17/12, après la PR 29)

Signalé : après `ls` ou `cat` dans Git Bash ou WSL, l'agent répond « ls n'affiche rien ».

Constaté : les fenêtres de Git Bash (mintty.exe) et du Terminal WSL étaient bien dans
la liste des fenêtres du .json précédent (le filtrage du terminal de l'agent ne les
touche pas). Avec `perception.monitors: all`, chaque écran de 2560 px est envoyé en
1024 px : le texte d'un terminal y fait 5 à 6 px de haut (hypothèse : illisible pour le
modèle). Aucune lecture du texte par Windows n'existait.

Correctif : pour un terminal (Terminal Windows, console) ou le Bloc-notes au premier
plan, le texte visible est lu par UIA (TextPattern) et ses 30 dernières lignes vont dans
l'« état lu par Windows ». mintty n'a pas d'accessibilité : le prompt dit que son texte
est illisible (utiliser Git Bash dans le Terminal Windows pour qu'il soit lu).

À vérifier sous Windows : `ls` dans le Terminal WSL, puis « que montre le terminal ? » ;
la colonne `text_n` de logs/steps.csv est non nulle et le .json contient la sortie.
