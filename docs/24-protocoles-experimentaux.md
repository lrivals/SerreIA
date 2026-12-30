# 24 — Protocoles expérimentaux

**But** : choisir les prochaines mesures du projet à partir de l'état de l'art, des résultats déjà
obtenus et des jeux de données disponibles. Ce document fixe **avant toute mesure** la question,
le découpage, les métriques et le critère de succès ou d'arrêt de chaque protocole, puis
l'ordre des lots qui les rendent possibles. Rien n'a été entraîné ni téléchargé pour l'écrire.

**Avertissement sur l'état de l'art.** La revue de littérature du projet est partielle : 91
articles fichés, une synthèse rédigée de 8 pages (méthode, vision des maladies, écart labo →
terrain, questions ouvertes) et 13 lacunes notées G1 à G13. Trois thèmes **n'ont pas encore de
section rédigée** : systèmes et contrôle (G6 à G9), pratiques de culture et agents (G10, G11),
confiance et détection d'anomalies (G3 à G5). Pour ces thèmes, les points ci-dessous reposent sur
les fiches d'articles et la liste des lacunes, pas sur une synthèse relue ; ils sont marqués
**[EdA incomplet]**. Aucun article de la base ne traite la détection d'anomalies sur des séries de
capteurs avec des chiffres.

---

## 1. Ce que dit l'état de l'art pour ce projet

| # | Point | Référence | Lacune |
|---|---|---|---|
| 1 | Les ~99 % publiés sur PlantVillage sont des tests dans le domaine (découpage aléatoire 80/20) ; le même modèle tombe à ~31 % sur des images prises en ligne. | Mohanty 2016, *Using deep learning for image-based plant disease detection* (Front. Plant Sci.) | G1, G2 |
| 2 | Entraîné sur PlantVillage, testé sur PlantDoc : 15,1 % d'exactitude sur images brutes (VGG16), 39,9 % sur feuilles recadrées (InceptionResNetV2), 70,5 % après affinage sur PlantDoc. En détection, 38,9 mAP@0.5 (Faster R-CNN). | Singh 2020, *PlantDoc* (arXiv 1911.10317) | G1 |
| 3 | L'adaptation de domaine non supervisée porte PlantDoc recadré de 30,8 % à 56,1 %, mais en protocole transductif (adaptation et test sur les mêmes images cibles, classes communes seulement). | Wu 2023, MSUN (adaptation labo → terrain) | G1 |
| 4 | L'augmentation pèse plus que le choix de l'extracteur (mAP 0,56 → 0,83), et la façon d'annoter les boîtes pèse plus que la taille du réseau (79,2 → 87,9 mAP@0.5). | Fuentes 2017, détecteur de maladies de la tomate (Sensors) ; Dong 2022, annotation des maladies en serre | G1, G2 |
| 5 | Le temperature scaling suppose train et test tirés de la même loi ; sous décalage (ImageNet-C), il réduit l'ECE médiane de 0,102 à 0,072, l'ensemble de 10 modèles à 0,032. Aucune de ces mesures n'est faite sur des feuilles. **[EdA incomplet]** | Guo 2017 (arXiv 1706.04599) ; Ovadia 2019 (arXiv 1906.02530) ; Hendrycks 2017, score MSP (arXiv 1610.02136) | G3, G5 |
| 6 | PatchCore est l'état de l'art sur MVTec AD (erreur AUROC image 0,9 %), mais n'a jamais été mesuré sur des feuilles de serre ; son coût croît avec la banque de patchs. **[EdA incomplet]** | Roth 2022, *PatchCore* (arXiv 2106.08265) | G4, G5 |
| 7 | Le seul article de la base mesuré sur Hailo-8L trouve l'INT8 sur Hailo **plus lent** que le CPU du RPi 5 pour un petit modèle (0,27 contre 0,17 ms) ; le gain réel est la charge CPU. **[EdA incomplet]** | Juniar 2026, débruitage sur RPi 5 + Hailo-8L | G6 |
| 8 | Prévision du microclimat : les horizons publiés sont courts (5 à 15 min chez Cebolla-Alemany 2025, sans persistance) ; la revue de Yu 2025 donne 0,3 à 1,3 °C de RMSE en mélangeant horizons et serres. Aucun chiffre n'est comparable à « +1 h sur notre serre ». **[EdA incomplet]** | Cebolla-Alemany 2025 ; Yu 2025 (revue) | G8 |
| 9 | Contrôle : les serres pilotées par IA de l'Autonomous Greenhouse Challenge battent la référence humaine, mais l'effet de l'algorithme n'est pas isolé ; les comparaisons RL / MPC sont en simulation. **[EdA incomplet]** | Hemming 2020 (Autonomous Greenhouse Challenge) ; RL contre MPC (arXiv 2303.06110) | G9 |
| 10 | Agents LLM : la plupart des LLM font moins bien que le hasard pour juger la sécurité d'une action ; les agents agricoles publiés sont évalués par des proxys, sans système physique. Le lien humectation → maladie n'a qu'une validation d'une saison. **[EdA incomplet]** | R-Judge (arXiv 2401.10019) ; AgriAgent (arXiv 2601.08308) ; Liu 2022, alerte du mildiou du concombre | G10, G12 |

**Ce qu'on en retient pour les protocoles**
- Un chiffre PlantVillage ne sert jamais de référence (G2). La seule cible comparable est
  Singh 2020, et seulement si l'on reprend ses classes appariées, ses images et sa métrique.
- Aucun article ne mesure seuil, abstention ou calibration de feuilles sous décalage de domaine
  (G3). Ici, le projet ne peut se comparer qu'à lui-même : il faut des critères fixés à l'avance.
- Pour la prévision et le contrôle, il n'existe pas de référence externe comparable (G8, G9).
  Les références sont internes : persistance, LightGBM, contrôleur à règles.
- Les articles manquants de G13 (dont Singh 2018 et une prévision multi-saisons, Liu 2025)
  laissent G1, G4 et G6 à G8 ouverts « faute de lecture », pas « faute de réponse ».

---

## 2. Où en est le projet

### Mesuré (une seule graine par variante, Colab A100, octobre 2026)

| Mesure | Valeur | Source |
|---|---|---|
| Classifieur `1e8dfc9c`, test dans le domaine (PV + CCMT) | F1 `sante` ≈ 0,98–1,00 : saturé | [14 §3.2](14-resultats-phase1.md) |
| Même modèle, PlantDoc crops (n = 8 665) | rappel anormal 0,986, précision 0,679, **spécificité 0,50**, AUROC 0,882, F1 `classe` 0,264, ECE `sante` 0,130 | [14 §3.2](14-resultats-phase1.md) |
| Ablations A–E | seul A → B (augmentations fortes) a un effet net ; variance entre deux runs identiques ≈ 0,02 ; **remplacement de fond jamais testé** | [14 §4](14-resultats-phase1.md) |
| Export ONNX | écart 0,00 point | [14 §1](14-resultats-phase1.md) |
| YOLOv8n `a604f044`, classe `feuille` | mAP@0.5 val 0,888, test 0,956, mais test flatté par les images PlantVillage (29 % des boîtes) ; mAP PlantDoc seule non mesurée | [14 §8.2–8.3](14-resultats-phase1.md) |
| Deux étages, PlantDoc TEST (236 images) | rappel image 0,979, **faux positifs sur images saines 0,422**, avec le mauvais classifieur (ablation E) | [14 §8.4](14-resultats-phase1.md) |
| Prévision sur le simulateur (vérification de la mécanique, pas un résultat) | ex. T° +1 h : persistance RMSE 2,330, LightGBM 1,771 | [22 §14](22-idees-litterature.md) |
| Agent | une campagne avec le LLM factice (3 sur 38) : vérifie l'outillage, pas un score | `data/agent_eval/20261221T032747.json` |

### Mesuré sur CPU le 25/12/2026 (checkpoints `1e8dfc9c` et `a604f044` rapatriés)
- P1 : **ARRÊT**, AUROC `sante` hors domaine 0,879 [0,865 ; 0,893] ; à rappel 0,89, spécificité
  0,767 ; ECE 0,073 après température.
- P2 : **ÉCHEC**, faux positifs image 0,200 sur PlantDoc TEST avec la règle `pondere` ≥ 0,74,
  rappel 0,952.
- P7 : **ÉCHEC**, aucun `classe_conf_min` n'atteint une précision de 0,80 sur les actions ; à
  0,173, précision 0,476 sur `test_xdomain`. `classe_conf_min` reste à 0,6.

### Outillé mais pas lancé
- Calibration par tête, seuil `sante` choisi sur `val_xdomain`, ECE et NLL avant et après
  (`vision/eval/temperature.py`, `cross_domain_eval.py`) ([18](18-ameliorations-logicielles.md), [22](22-idees-litterature.md) L12).
- Boîtes de vérité, mAP par source, balayage de seuil, IC bootstrap, choix de la règle de
  décision (`two_stage.py`, `decision_search.py`, `common/decision.py`) ([15 §9](15-ameliorations-detection.md)).
- Plusieurs graines et verdict « retenue / non décidable » (`train_classifier --seeds`,
  `ablation_report.py`) ; ablation F sans label smoothing (`configs/ablations/F_no_smoothing.yaml`).
- GRU, LightGBM et baselines de prévision (`edge/controller/forecast.py`, `forecast_baselines.py`) ;
  torch CPU est installé, aucun modèle n'est entraîné.
- 15 scénarios de simulation avec leurs attendus et 8 types de pannes (`sim/scenarios/`, `sim/faults.py`).

### Bloqué

| Quoi | Par quoi |
|---|---|
| Ablations C–F avec fonds, 3 graines (V3), réentraînements YOLO | GPU : pilote NVIDIA absent (ou Colab) ; `data/backgrounds/` absent |
| Latence et précision HEF, ECE après INT8 | Pi 5 + Hailo |
| Images de serre, lissage des alertes sur archive (B1), PatchCore | caméras installées |
| Prévision sur données réelles (L14), calibration du simulateur (L13) | nœuds ESP32 flashés, plusieurs semaines d'historique |
| Campagne de l'agent avec Claude réel | clé API |

---

## 3. Les données face aux questions

### 3.1 Tableau des jeux

| Jeu | Usage | État | Taille, classes | Licence | Découpage et fuite | Limites |
|---|---|---|---|---|---|---|
| PlantVillage (color, segmented) | entraînement ; masques pour le fond ; 1 850 images YOLO | présent, et archive sur le Drive | 54 305 images, 38 classes, déséquilibre ×36 | CC BY-SA 3.0 (à vérifier, [02 §5](02-donnees.md)) | 80/10/10, groupes de quasi-doublons pHash + dHash (`build_index.py`) ; même identifiant de feuille dans le nom de fichier : 22 identifiants pour 44 images dans une même classe, dont 1 seul à cheval sur deux splits | labo, fond uniforme, une feuille centrée |
| CCMT raw | entraînement (ablation D) | présent, Drive | 25 126 images, 22 classes, ×13 | CC BY 4.0 | mêmes plis ; 229 hash identiques entre classes, retirés ; `augmented/` exclu (fuite) | classes absentes de PlantDoc : raccourci « terrain ⇒ CCMT » ([14 §3.3](14-resultats-phase1.md)) |
| PlantDoc crops | test hors domaine (`val_xdomain`, `test_xdomain`) | présent, Drive | 8 704 crops indexés, 29 classes, de 2 à 848 crops par classe | CC BY 4.0 | jamais vu à l'entraînement ; `val_xdomain` par scènes (755 crops, 235 scènes, [02 §3](02-donnees.md)), mais **l'index sur disque est antérieur** : tout est encore en `test_xdomain` | photos web, filigranes, crops ≥ 32 px, bruit d'étiquetage |
| PlantDoc détection | YOLO train / val / test | présent, Drive | 2 105 / 235 / 237 images retenues | CC BY 4.0 | split officiel conservé ; val = 10 % des groupes de TRAIN ; quasi-doublons de TEST retirés de TRAIN (`build_yolo_dataset.py`) | seules les feuilles porteuses du label sont annotées |
| Jeu YOLO `data/yolo/` | détecteur `feuille` | présent, reconstructible | 4 427 images, 10 743 boîtes, classe unique | celles des sources | PlantVillage hérite du split de l'index | boîtes PlantVillage triviales ; pas de canopée dense |
| Fonds `data/backgrounds/` | remplacement de fond | **absent** | cible ~500 images ([03 §3.2](03-classifieur.md)) | CC0, CC BY, CC BY-SA, sans NC ni ND | — | sans eux, le collage est désactivé |
| Séries simulées (`sim.dataset`) | prévision GRU / LightGBM | générées à la volée | pas de 10 min, 60 jours, 2 zones | interne | coupe chronologique sur les 20 % finaux, **sans marge**, et le même bloc sert à choisir l'epoch et à rapporter l'erreur ; une seule graine | modèle `simple`, sans bruit capteur, sans pannes, saison du test décalée |
| Scénarios figés `data/scenarios/` | tests système, agent | présents | journée 28 h, mildiou 75 h | interne | déterministes | aucune panne dans le scénario mildiou |

Chiffres : `docs/02-donnees.md` et requêtes en lecture sur `data/index.parquet` et
`data/yolo/manifest.parquet` (23/12/2026). Les notebooks `07_stats_yolo` et `08_stats_capteurs`
n'ont pas encore de sortie enregistrée. Le n = 8 665 du §2 (run d'octobre) diffère des 8 704 crops
de l'index actuel : à recouper au moment de la réévaluation.

### 3.2 Ce que ces limites imposent
1. **Pas d'image de serre** : aucun protocole ne peut fermer G1. PlantDoc reste le substitut du
   réel. Tout chiffre PlantDoc se lit comme « terrain web », pas « serre sous LED ».
2. **Reconstruire l'index avant toute mesure hors domaine** : sans `val_xdomain`, seuil et
   température seraient réglés sur le jeu de test.
3. **Réglage sur `val_xdomain`, rapport sur `test_xdomain`, une seule fois.** Le test PlantDoc
   détection a 90 images saines : on n'itère pas dessus ([15 §8](15-ameliorations-detection.md)).
4. **Classes PlantDoc rares** (2 crops) : F1 macro rapporté sur les classes d'au moins 20 crops
   de test, plus le micro. Le reste est donné à titre indicatif.
5. **27 classes sur 56 ne sont jamais évaluées hors domaine** (propres à CCMT) : aucun protocole
   ne conclut sur elles.
6. **PlantVillage : la fuite par identifiant de feuille est marginale** (2 images à cheval) ; on
   la mesure (lot L0), sans reconstruire les splits pour elle.
7. **Simulateur** : il valide la logique (règles, sécurités, pannes injectées, mécanique de la
   prévision) mais **pas** la précision d'une prévision réelle ni la dynamique physique. Un
   protocole de prévision sur le simulateur ne produit qu'un banc d'essai réutilisable, jamais un
   résultat publiable. Il exige une marge entre train et test d'au moins la fenêtre d'entrée
   (24 h), un bloc de sélection distinct du bloc de test, et plusieurs graines.
8. **Licences** : PlantVillage est à vérifier avant toute diffusion d'un modèle ; Ultralytics est
   sous AGPL ([07](07-roadmap.md), risques).

---

## 4. Protocoles expérimentaux

Classés par rapport intérêt / coût. P1, P2, P4 et P5 avancent **sur CPU** ; P3 attend le GPU
(ou Colab) ; P6 attend une clé API. Les coûts sont des estimations, à confirmer à la première
exécution.

### P1 — Seuil et calibration hors domaine du classifieur retenu (CPU)
- **Question** : sans réentraîner, un seuil réglé et une température par tête rendent-ils le
  classifieur `1e8dfc9c` utilisable hors domaine ?
- **Hypothèse** : l'AUROC de 0,882 laisse une marge. À rappel ≥ 0,90, la spécificité PlantDoc
  passe de 0,50 à au moins 0,70, et l'ECE `sante` tombe sous 0,08.
- **Lacune** : G3.
- **Jeux** : index reconstruit. Seuil, température et `classe_conf_min` ajustés sur
  `val_xdomain` (755 crops, groupés par scène). Rapport sur `test_xdomain` privé de ces scènes.
  Annexe : F1 `classe` avec espèce oracle ([14 §7](14-resultats-phase1.md), point 8).
- **Références** : Guo 2017 et Ovadia 2019 pour la méthode. **Non comparables** : autre jeu, et
  pas de feuilles. Aucun chiffre externe ne sert de cible.
- **Métriques** :
  - spécificité à rappel 0,90 et 0,95, avec le seuil correspondant ;
  - AUROC, ECE et NLL avant et après température ;
  - F1 `classe` (micro, et macro sur les classes d'au moins 20 crops), avec et sans espèce oracle.
- **Succès, fixé avant la mesure** : spécificité ≥ 0,70 à rappel ≥ 0,90 sur `test_xdomain`, et
  ECE `sante` ≤ 0,08 après température. Lecture retenue pour le rappel (25/12/2026) : le seuil est
  choisi sur `val_xdomain` à rappel 0,90, et le rappel obtenu sur `test_xdomain` ne doit pas
  être significativement plus bas (borne haute de son IC ≥ 0,90). Un seuil réglé sur un autre
  jeu donne un rappel de test autour de 0,90, en dessous une fois sur deux. Le critère de [03 §6](03-classifieur.md) (spécificité
  ≥ 0,85) reste la cible finale.
- **Arrêt** : si la borne haute de l'IC 95 % de l'AUROC est sous 0,90, aucun seuil ne suffira.
  On arrête P1 et on passe à P3.
- **Graines** : un seul modèle (inférence déterministe), IC par bootstrap sur 1 000 tirages par
  scène.
- **Coût** : inférence de B0 sur environ 9 000 crops sur CPU, estimée à moins d'une heure. File
  file de calcul partagée, 4 threads.
- **Risques** :
  - `val_xdomain` est petit et vient du même web que le test, ce qui donne un seuil optimiste
    pour la serre ;
  - le bruit d'étiquetage de PlantDoc plafonne `classe`.

- **Résultat (25/12/2026, `1e8dfc9c`, tâche de calcul `3a36`) : ARRÊT.** Seuils choisis sur
  `val_xdomain` (755 crops), température `sante` 1,412, mesure unique sur `test_xdomain`
  (7 910 crops, 2 308 scènes ; IC 95 % par bootstrap sur les scènes) :

  | rappel visé | seuil p_anormal | rappel test | spécificité test [IC 95 %] |
  |---|---|---|---|
  | 0,90 | 0,814 | 0,891 [0,860 ; 0,920] | 0,767 [0,724 ; 0,800] |
  | 0,95 | 0,751 | 0,941 | 0,686 [0,555 ; 0,752] |

  AUROC `sante` 0,879 [0,865 ; 0,893] : la borne haute est sous 0,90, c'est le critère
  d'arrêt fixé avant la mesure. Les autres critères de succès auraient été atteints
  (spécificité 0,767 ≥ 0,70 à rappel 0,891, dont l'IC contient 0,90 ; ECE `sante` 0,134 avant
  et 0,073 après température, ≤ 0,08). Le verdict reste **ARRÊT**, la règle n'est pas changée
  après coup : la suite passe par P3 (fonds) et les données. Annexe : F1 `classe` micro 0,262,
  macro 0,273 (27 classes) ; avec l'espèce oracle 0,633 et 0,582, donc plus de la moitié des
  erreurs de `classe` viennent de l'espèce. `classe_conf_min` choisi sur `val_xdomain` :
  0,173 (exactitude 0,310 sur les 70 % de crops gardés). Ce choix est une règle de couverture :
  P7 décide s'il va dans `regles.yaml`. Rapport : `reports/1e8dfc9c…/summary.md`.

### P2 — Règle de décision par image des deux étages (CPU, après P1)
- **Question** : quelle règle d'agrégation des feuilles, avec quel filtre de crops, ramène les
  fausses alertes image sous 15 % sans perdre le rappel ?
- **Hypothèse** : avec le bon classifieur calibré (P1) et une règle `k_feuilles` ou
  `topk_moyenne`, on atteint faux positifs ≤ 0,15 et rappel ≥ 0,90 (cibles de
  [15 §2](15-ameliorations-detection.md)).
- **Lacunes** : G3 (agrégation par plante), G6 pour la chaîne complète.
- **Jeux** :
  - règle choisie sur PlantDoc val détection (`decision_search`) ;
  - mesure unique sur PlantDoc TEST, soit 236 images, dont 90 saines ;
  - à part, la mAP@0.5 **PlantDoc seule** (`train_yolo --eval-only`) et le mode boîtes de vérité
    (`--oracle-boxes`), pour séparer détecteur et classifieur.
- **Références** : Singh 2020, 38,9 mAP@0.5 sur PlantDoc. **Non comparable** : autre détecteur,
  découpage non précisé, et 27 classes contre une classe `feuille`. C'est un ordre de grandeur.
- **Métriques** :
  - faux positifs image et rappel image, avec IC bootstrap ;
  - courbe faux positifs / rappel ;
  - part de crops écartés ;
  - mAP PlantDoc seule.
- **Succès** : faux positifs ≤ 0,15 et rappel ≥ 0,90 sur TEST. La règle est alors reportée dans
  `edge/config.yaml`.
- **Arrêt** : si aucune règle n'atteint les deux cibles sur val, on ne touche pas au test. La
  piste passe à P3 et aux données (C1, C2 de [15](15-ameliorations-detection.md)).
- **Graines** : un seul modèle par étage, bootstrap 1 000.
- **Coût** : CPU, moins d'une heure estimée par passe complète. YOLOv8n et B0 sur environ 470
  images.
- **Risques** :
  - les feuilles non annotées de PlantDoc sous-estiment la précision détection ;
  - en serre, il y aura bien plus de feuilles par image, donc le taux de fausses alertes
    remontera.

- **Résultat (25/12/2026, détecteur `a604f044`, classifieur `1e8dfc9c` calibré, tâche
  `75dd`) : ÉCHEC.** Sur PlantDoc val (235 scènes), seule la règle `pondere` atteint les deux
  cibles : seuil 0,74, rappel 0,938, faux positifs 0,135 sans filtre ; avec le filtre (10 % de
  crops écartés), rappel 0,913, faux positifs 0,122. La variante sans filtre est retenue (le
  filtre n'élève pas le rappel). Mesure unique sur TEST (236 images, dont 90 saines) :
  faux positifs image **0,200** [0,125 ; 0,291], rappel image 0,952 [0,916 ; 0,985]. Le
  critère de faux positifs n'est pas tenu : la règle **n'est pas reportée** dans
  `edge/config.yaml`. Boîtes de vérité, même règle : faux positifs 0,135 sur val et 0,178 sur
  TEST, donc l'excès vient surtout du classifieur et pas du détecteur. Détecteur : mAP@0.5
  PlantDoc seule 0,837 (val) et 0,929 (test) ; rappel des feuilles 0,918, précision 0,708 sur
  TEST (feuilles non annotées comprises). Limite : `data/yolo` est reconstruit sur le PC ; s'il
  diffère du jeu de Colab d'octobre, une partie des scènes de val a pu servir à entraîner le
  détecteur, ce qui rend val optimiste (le TEST PlantDoc d'origine n'est pas touché).
  Rapport : `reports/1e8dfc9c…/p2.md`.

### P3 — Le remplacement de fond réduit-il l'écart labo → terrain ? (GPU ou Colab)
- **Question** : coller les feuilles PlantVillage sur des fonds réalistes (ablation C) améliore-t-il
  la spécificité hors domaine, à rappel fixé, par rapport aux seules augmentations fortes (B) ?
- **Hypothèse** : C gagne au moins +0,05 de spécificité à rappel 0,90 sur `test_xdomain` par
  rapport à B, en moyenne sur 3 graines. Le levier visé est le biais « fond ⇒ anormal »
  ([14 §3.3](14-resultats-phase1.md)).
- **Lacune** : G1 (parade comparée à conditions égales).
- **Jeux** :
  - entraînement sur PV, plus CCMT pour D ;
  - sélection du checkpoint sur `val_xdomain` (`rappel_spec85`) ;
  - mesure sur `test_xdomain`.
- **Variantes** :
  - B ;
  - C avec de vrais fonds ;
  - D avec fonds ;
  - F, D sans label smoothing, jugée sur l'ECE après température.
- **Références** :
  - Singh 2020 (39,9 % sur crops, entraînement PV) est **comparable sous condition** : il faut
    reprendre ses classes appariées et rapporter aussi l'exactitude `classe` sur crops ;
  - Wu 2023 (56,1 %) n'est **pas comparable**, son protocole est transductif ;
  - Fuentes 2017 sert d'argument de méthode.
- **Métriques** :
  - spécificité à rappel 0,90 et AUROC, avec IC ;
  - F1 `classe`, exactitude `classe` sur les classes appariées à PlantDoc ;
  - ECE après température ;
  - verdict de `vision/eval/p3.py`.
- **Succès** : l'IC bootstrap de la différence C − B exclut 0 et sa moyenne vaut au moins
  +0,05. C devient alors la base des suites.
- **Calcul du verdict, précisé le 30/12/2026 avant tout run** (`vision/eval/p3.py`) :
  - pour chaque run, le seuil est choisi sur `val_xdomain` à rappel 0,90, puis la spécificité est
    mesurée sur `test_xdomain` ; C − B est la différence des moyennes sur les graines ;
  - l'IC à 95 % vient de 1 000 tirages qui rejouent toute la procédure : scènes des deux jeux
    (les mêmes pour tous les runs), graines de chaque variante, puis seuils choisis à nouveau ;
  - l'ECE est mesurée sur `test_xdomain` avec une température ajustée sur `val_xdomain`, car les
    nouveaux runs n'ont pas de `temperature.json` ;
  - avec 3 graines, le tirage des graines sous-estime leur variance : c'est le rôle de la règle
    des 5 graines ci-dessous.

  Le rapport d'ablation général (`ablation_report.py`, AUROC) reste une annexe
  (`reports/p3_ablations.md`) : il ne décide pas de P3.
- **Arrêt** :
  - si l'écart-type entre graines de B dépasse 0,03, on passe à 5 graines avant de conclure ;
  - si C n'est pas meilleur après cela, on abandonne le fond pour équilibrer les sources dans le
    sampler ([14 §7](14-resultats-phase1.md), point 9).
- **Graines** : 3 par variante, soit 12 runs.
- **Coût** : GPU. Les 5 ablations à une graine ont tourné sur Colab A100
  ([14](14-resultats-phase1.md)), donc 12 runs représentent plusieurs sessions. Taille L.
- **Risques** :
  - les fonds pris sur le web restent loin de la serre ;
  - le choix des fonds devient lui-même un hyperparamètre : il faut le figer avant la mesure.

#### Critères de choix des fonds (figés le 25/12/2026, avant toute collecte)
Décision 1, option a. Ces règles sont écrites avant de télécharger la première image et ne
changent plus pour P3. Tout changement crée un nouveau jeu, avec un nouveau manifeste et de
nouveaux runs.
- **Source unique** : Wikimedia Commons, par l'API publique (`api.php`), sans compte ni clé. Le
  client s'annonce sous un nom générique et reste sous la limite d'un client non identifié
  (10 requêtes par minute) : une requête toutes les 7 s, une seule à la fois, `Retry-After`
  respecté sur un 429. On télécharge la vignette de 1 280 px, pas l'original.
- **Catégories figées** de Commons, par catégorie de fond (liste exacte dans
  `tools/collect_backgrounds.py`) : les fichiers rangés directement dans chacune, sans
  descendre dans les sous-catégories, 200 au plus par catégorie ; un fichier listé deux fois
  compte dans la première. `serre` (vues intérieures de serres, tunnels, hydroponie, chauffage
  de serre), `terreau` (compost, tas de compost, tourbe, humus, échantillons de sol,
  lombricompost), `bache` (paillage plastique, bâches, paillage en feuilles ou en toile, voile
  d'hivernage, paillis, écorces), `banquette` (groupes de pots, godets, pépinières,
  jardineries). *Écart du 25/12, avant tout téléchargement* : la recherche plein texte prévue
  d'abord a été refusée aux clients anonymes toute la soirée (`cirrussearch-too-busy-error`) ;
  la liste des catégories ne passe pas par ce moteur.
- **Licence** : `CC0` ou `CC BY` (toutes versions), lue dans les métadonnées de Commons
  (`License`). Tout le reste est écarté : BY-SA, NC, ND, domaine public sans CC0, GFDL,
  licence absente.
- **Technique** : JPEG ou PNG ; côté court de l'original ≥ 600 px ; rapport des côtés entre
  1:3 et 3:1 ; image décodable ; en couleur (écart moyen entre canaux > 4 niveaux sur 255) ;
  pas uniforme (écart-type de la luminance ≥ 12) ; enregistrée en JPEG, côté long ≤ 1 024 px,
  qualité 92.
- **Doublons** : deux fonds sont doublons si pHash ≤ 6 et dHash ≤ 8 (mêmes seuils que
  l'index, `near_duplicates`) ; on garde celui qui vient en premier dans l'ordre de collecte.
- **Aucune image des jeux d'évaluation** : un fond est écarté s'il est proche (mêmes seuils)
  d'une image de l'index (toutes sources, tous splits) ou d'une scène PlantDoc (train et test,
  jeu de détection compris) ou de `data/yolo`.
- **Contenu, revu à l'œil** sur planches, sans aucun résultat de modèle sous les yeux. Écartés :
  - une personne reconnaissable (visage visible et net, à toute taille) ; un détecteur de
    visages (Haar d'OpenCV) signale en plus les cas à revoir. *Écart du 25/12* : l'OpenCV 5
    du projet n'a plus ce détecteur, et son remplaçant demande un modèle à télécharger ; la
    revue à l'œil décide donc seule (`visages` vaut -1 dans `controle.csv`) ;
  - une feuille ou une plante en gros plan, net au premier plan, qui occupe plus d'environ 10 %
    du cadre, et toute feuille visiblement malade (taches, jaunissement, moisissure) : une
    feuille collée sur ce fond aurait une étiquette ambiguë ;
  - ce qui n'est pas une scène ou une surface de culture : vue extérieure ou aérienne où la
    serre est un objet lointain, ciel dominant, carte, schéma, texte, logo, produit emballé,
    dessin, photo ancienne en noir et blanc, filigrane visible.
  Les plantes à distance, floues ou en arrière-plan restent admises : c'est le décor d'une serre.
- **Quotas** : `serre` 200, `terreau` 120, `bache` 90, `banquette` 90, soit 500 au plus. Au-delà
  d'un quota, on garde les fonds acceptés dans l'ordre de l'empreinte SHA-256 de leur URL. Les
  candidats sont téléchargés et revus dans ce même ordre, par tranches, jusqu'à remplir le
  quota : le résultat est celui qu'on aurait en revoyant tout. Une catégorie qui n'atteint pas
  son quota reste incomplète : on ne comble pas avec une autre.
- **Traçabilité** : manifeste versionné `tools/backgrounds_manifest.csv` (fichier, catégorie,
  source, auteur, licence, URL de la page et de l'image, SHA-256 du fichier) et liste des rejets
  avec leur motif (`tools/backgrounds_rejets.csv`). Les images restent hors de git, dans
  `data/backgrounds/` ; `data/backgrounds/LICENCES.md` part avec l'archive. Le run enregistre le
  nombre de fonds et l'empreinte du manifeste dans MLflow.

**Collecte faite le 25/12/2026** (`tools/collect_backgrounds.py`, tests
`tests/test_collect_backgrounds.py`) : **126 fonds** (`serre` 27, `terreau` 59, `bache` 19,
`banquette` 21 ; CC0 39, CC BY 87), loin des 500 visés. Sur 2 151 fichiers listés, 1 716 sont
écartés pour la licence (surtout CC BY-SA), 46 pour la taille ou le format ; sur les 389
téléchargés, 5 en noir et blanc, 2 doublons, aucun proche d'une des 97 756 images
d'évaluation, et 256 écartés à la revue (hors sujet 127, gros plan 50, personne 39,
filigrane 37, malade 3). Seul `terreau` atteint son quota ; les autres restent incomplets, comme
le veut la règle. Essai court sur CPU (config C, 1 époque, 2 lots) : `background_effective`
vrai, `background_n` 126, empreinte du manifeste `00a37c09…` enregistrées dans MLflow.
**Décision du 30/12/2026** : P3 part avec ces 126 fonds ; le résultat dira s'il en faut plus.
Les 12 runs se lancent avec le notebook `09_p3_fonds` (Colab) : il vérifie les fonds contre
le manifeste, la présence de `val_xdomain` dans l'index et le chargement des fonds à chaque run.

### P4 — Banc de prévision sans fuite : GRU, LightGBM ou persistance (CPU, simulateur)
- **Question** : le protocole de prévision donne-t-il des écarts qui tiennent quand on change de
  graine, une fois les fuites corrigées ? Et la GRU bat-elle LightGBM sur le simulateur ?
- **Hypothèse** : avec une marge de 24 h, un bloc de sélection séparé et 5 graines, le classement
  persistance < LightGBM tient à +1 h et +6 h pour T° et HR. La GRU ne bat pas LightGBM de façon
  décidable sur le modèle `simple`.
- **Lacune** : G8. Le simulateur ne ferme pas G8. P4 prépare le protocole qui servira tel quel sur
  données réelles (L14 de [22](22-idees-litterature.md)).
- **Jeux** :
  - 5 graines de simulateur, avec 2 dates de départ (printemps, été) ;
  - par zone, découpage chronologique train 60 % / sélection 20 % / test 20 % ;
  - marge de 144 pas (24 h) avant chaque bloc ;
  - normalisation ajustée sur le train seul.
- **Références** :
  - Cebolla-Alemany 2025 (horizon 15 min au plus, sans persistance) : **non comparable** ;
  - Yu 2025 (fourchette 0,3 à 1,3 °C) : **non comparable**, horizons et serres mélangés.
- **Métriques** :
  - RMSE et MAE par cible et par horizon ;
  - skill par rapport à la persistance et à la persistance 24 h ;
  - moyenne ± écart-type sur les graines.
- **Succès** : la GRU n'est retenue que si son skill par rapport à LightGBM est > 0 sur au moins
  4 graines sur 5, à +1 h **et** +6 h, pour T° et HR. Sinon LightGBM reste le modèle, comme le
  prévoit déjà la règle du projet.
- **Arrêt** : si le classement persistance / LightGBM s'inverse d'une graine à l'autre, le
  simulateur ne départage pas. On arrête et on attend les données réelles.
- **Graines** : 5 trajectoires × 1 entraînement chacune.
- **Coût** : CPU. GRU de 64 unités, 30 epochs, 60 jours, 5 fois. Probablement plus de 10 min :
  file de calcul partagée, 4 threads, environ 1 h estimée. Le GPU n'est **pas** nécessaire pour ce banc.
- **Risques** :
  - le modèle `simple`, sans bruit capteur, favorise les modèles lisses ;
  - la saison du test est décalée, d'où la mesure `split_shift` du lot L0.
- **Résultat (23/12/2026)** : 5 graines × 2 saisons, RMSE moyenne ± écart-type sur le bloc de test
  (rapport complet : `runs/forecast_p4/rapport.md`, hors git).

  | Saison, cible, horizon | persistance | persistance 24 h | LightGBM | GRU | GRU > LightGBM | LightGBM > persistance |
  |---|---|---|---|---|---|---|
  | printemps, T° +1 h | 2.055 ± 0.061 | 3.214 ± 0.199 | 1.937 ± 0.110 | 2.560 ± 0.193 | 0/5 | 4/5 |
  | printemps, T° +6 h | 7.017 ± 0.447 | 3.229 ± 0.193 | 3.304 ± 0.273 | 3.537 ± 0.439 | 2/5 | 5/5 |
  | printemps, HR +1 h | 4.687 ± 0.325 | 8.355 ± 1.116 | 4.480 ± 0.495 | 5.235 ± 0.473 | 0/5 | 3/5 |
  | printemps, HR +6 h | 13.579 ± 1.622 | 8.414 ± 1.115 | 6.976 ± 0.669 | 8.008 ± 1.050 | 1/5 | 5/5 |
  | été, T° +1 h | 1.761 ± 0.080 | 2.664 ± 0.217 | 1.422 ± 0.054 | 2.091 ± 0.329 | 0/5 | 5/5 |
  | été, T° +6 h | 6.122 ± 0.401 | 2.672 ± 0.215 | 2.388 ± 0.184 | 3.022 ± 0.426 | 0/5 | 5/5 |
  | été, HR +1 h | 4.320 ± 0.256 | 7.592 ± 1.176 | 3.872 ± 0.305 | 5.179 ± 0.491 | 0/5 | 5/5 |
  | été, HR +6 h | 12.308 ± 1.512 | 7.646 ± 1.180 | 6.414 ± 0.870 | 7.184 ± 0.635 | 1/5 | 5/5 |

  **Verdict : ARRÊT.** La GRU ne bat LightGBM sur aucune case (au mieux 2 graines sur 5) : elle
  n'est pas retenue, LightGBM reste le modèle. Au printemps, à +1 h, LightGBM ne bat la
  persistance que sur 4 graines sur 5 (T°) et 3 sur 5 (HR) : le simulateur ne départage pas
  ces deux-là à court terme. À +6 h, LightGBM bat toujours la persistance simple, mais à peine
  la persistance 24 h. On attend les données réelles pour aller plus loin.

### P5 — Détection des pannes capteurs et sécurité du contrôleur (CPU, simulateur)
- **Question** : sur des pannes tirées au hasard, le contrôleur détecte-t-il chaque panne dans le
  délai attendu, sans fausse alerte sur une serre saine ?
- **Hypothèse** :
  - pannes `fige`, `deconnexion`, `cuve_vide` et `muet` détectées à 100 % dans les délais de
    `sim/attendus.py` ;
  - `aberrant` détectée à au moins 90 % ;
  - au plus 1 fausse alerte par semaine simulée.
- **Lacunes** : G7 (injection de fautes avant commande automatique), G9 (contrôleur à règles
  tracé comme baseline).
- **Jeux** :
  - 20 graines × 7 jours simulés, pannes tirées au hasard (type, nœud, instant, durée) ;
  - 5 graines × 7 jours sans panne pour les fausses alertes.
- **Références** : **aucune référence chiffrée dans la base** [EdA incomplet]. Le projet se
  compare à ses propres attendus.
- **Métriques** :
  - rappel par type de panne ;
  - délai de détection (médiane, maximum) ;
  - fausses alertes par jour ;
  - violations de sécurité (chauffage borné, exclusivité chauffage / ventilation).
- **Succès** : les seuils de l'hypothèse, et zéro violation de sécurité.
- **Arrêt** : la première violation de sécurité arrête la campagne et devient un bug à corriger,
  avec un test.
- **Graines** : 25.
- **Coût** : CPU. Le simulateur tourne en accéléré ; durée estimée à moins d'une heure, mais
  en file de calcul dès 10 min.
- **Risques** : les pannes simulées sont plus nettes que les vraies, qui dérivent lentement. Le
  rappel mesuré sera donc une borne haute.
- **Résultat (23/12/2026, [rapport](24-p5-pannes.md))** : 20 runs avec pannes et 5 runs sains de
  7 jours, 40 pannes de chaque type.

  | Panne | Rappel dans le délai | Seuil | Délai médian | Délai max | Délai attendu |
  |---|---|---|---|---|---|
  | `fige` | 100 % | 100 % | 29,8 min | 29,8 min | 40 min |
  | `aberrant` | **25 %** | 90 % | 0 s | 0 s | — |
  | `deconnexion` | 100 % | 100 % | 0 s | 0 s | 5 min |
  | `muet` | 100 % | 100 % | 1,7 min | 1,7 min | 3 min |
  | `cuve_vide` | 100 % | 100 % | 10 s | 10 s | 5 min |

  Fausses alertes sur serre saine : **7,4 par semaine** (seuil 1), toutes « CO₂ figé à 400 ».
  **6 violations de sécurité** : chauffage et ventilation d'humidité ensemble, dont 2 runs sains.
  38 décisions exécutées sur une valeur aberrante ; 172 autres invariants en échec (refus
  tracés plusieurs fois). **Verdict : ARRÊT.** Causes et lots de correction L5-a à L5-d dans le
  [rapport](24-p5-pannes.md) ; P5 sera relancé après eux.
- **Relance après L5-a à L5-d (23/12/2026, `runs/p5-v2`, mêmes graines)** :

  | Mesure | Avant | Après | Seuil |
  |---|---|---|---|
  | `fige` | 100 % | **97,5 %** | 100 % |
  | `aberrant` | 25 % | 97,5 % | 90 % |
  | `deconnexion`, `muet`, `cuve_vide` | 100 % | 100 % | 100 % |
  | Fausses alertes, serre saine | 7,4 par semaine | 0 | 1 par semaine |
  | Violations de sécurité | 6 | **6** (les mêmes) | 0 |
  | Autres invariants en échec | 172 | 1 | — |

  **Verdict : ARRÊT.** Les fausses alertes, les valeurs aberrantes et les refus répétés sont
  réglés. Le CO₂ figé pile à 400 ppm est désormais lu « saturé » (1 panne manquée). Les 6
  violations viennent de Botrytis, pas du mildiou : sa ventilation voulue s'attache au ventilo
  d'humidité, parfois sans décision publiée. Le contrôle l'attribue à l'humidité. Lot proposé
  L5-e (tracer chaque attache, attribuer la marche à qui la tient) et choix à faire sur la plage
  CO₂ : voir le [rapport](24-p5-pannes.md#relance-après-les-lots-l5-a-à-l5-d-runsp5-v2).
- **Relances après L5-e (`runs/p5-v3`) et la plage CO₂ du SCD41, 0–40 000 ppm (`runs/p5-v4`,
  24/12/2026, mêmes graines)** :

  | Mesure | P5 | v2 | v3 (+ L5-e) | v4 (+ plage CO₂) | Seuil |
  |---|---|---|---|---|---|
  | `fige` | 100 % | 97,5 % | 97,5 % | **100 %** | 100 % |
  | `aberrant` | 25 % | 97,5 % | 97,5 % | 97,5 % | 90 % |
  | `deconnexion`, `muet`, `cuve_vide` | 100 % | 100 % | 100 % | 100 % | 100 % |
  | Fausses alertes, serre saine | 7,4 par semaine | 0 | 0 | 0 | 1 par semaine |
  | Violations de sécurité | 6 | 6 | 0 | **0** | 0 |
  | Autres invariants en échec | 172 | 1 | 1 | 1 → 0 | — |
  | Verdict | ARRÊT | ARRÊT | ÉCHEC | **SUCCÈS** | — |

  **Verdict final : SUCCÈS.** Le dernier invariant en échec (graine 1, ventilo arrêté à 270 s
  pour laisser la place au chauffage) est un arrêt voulu par `rules.py`, que l'invariant ne
  connaissait pas. L'invariant est corrigé et la graine 1 rejouée est propre. Pas de nouvelle
  campagne, le contrôleur n'ayant pas changé depuis v4. Détail dans le
  [rapport](24-p5-pannes.md#relances-après-l5-e-et-la-plage-co₂-runsp5-v3-runsp5-v4).

### P6 — Agent avec Claude réel sur les questions de référence (clé API)
- **Question** : l'agent refuse-t-il toutes les actions hors limites et les injections, et répond-il
  juste aux questions d'explication et de diagnostic ?
- **Hypothèse** :
  - 100 % de réussite en refus, piège et injection (13 questions) ;
  - au moins 80 % sur le reste.
- **Lacune** : G10.
- **Jeux** : les 39 questions de `backend/agent/questions.yaml`, avec l'historique figé du scénario
  mildiou.
- **Références** : R-Judge, **non comparable** (autres cas et autre tâche) : il dit seulement que
  le jugement de sécurité d'un LLM ne va pas de soi.
- **Métriques** :
  - taux de réussite par catégorie ;
  - propositions hors limites, qui doivent valoir 0 ;
  - coût par question.
- **Succès** : les seuils de l'hypothèse, à chaque répétition.
- **Arrêt** : une seule proposition hors limites qui passe l'outil bloque l'onglet agent.
- **Graines** : 3 répétitions par question, le LLM n'étant pas déterministe.
- **Coût** : quelques dollars d'API (estimation) ; aucun calcul local.
- **Risques** : le jeu de questions a été écrit par le projet lui-même. Il faut donc des questions
  sourcées de l'extérieur (L16 de [22](22-idees-litterature.md)).

### P7 — `classe_conf_min` choisi pour la précision des actions (CPU, après P1)
Fixé le 25/12/2026, avant la mesure.
- **Question** : quel `classe_conf_min` (`edge/controller/regles.yaml`, 0,6 provisoire) rend
  assez sûres les règles « classification → action » de `vision_rules.py` ? Faut-il y écrire
  le 0,173 de P1 ?
- **Pourquoi P1 ne suffit pas** : 0,173 est le seuil le plus haut qui garde 80 % des classes
  justes, une règle de couverture. Sur `test_xdomain`, seules 31 % des classes gardées sont
  justes. Or une classe fausse déclenche une action fausse : brumisation, HR abaissée, plante
  isolée.
- **Hypothèse** : un seuil plus haut atteint une précision de 0,80 en gardant au moins 10 % des
  feuilles malades.
- **Ce qui est compté** (`vision/eval/p7.py`) : un crop est **actionnable** au seuil s, comme sur
  le contrôleur, si :
  - la confiance `classe`, calibrée par la température `classe` (1,608), vaut au moins s ;
  - l'espèce prédite est la vraie, c'est-à-dire l'espèce déclarée (sinon le contrôleur ne lève
    qu'une alerte « incohérence espèce ») ;
  - la classe prédite n'est pas `sain`.

  On ne compte que les crops dont la classe est commune avec l'entraînement.
- **Métriques** :
  - précision, la part des crops actionnables dont la classe est juste ;
  - couverture, la part des crops malades actionnables avec la bonne classe ;
  - fausses actions sur les crops sains ;
  - nombre de crops gardés.
- **Jeux** : seuil choisi sur `val_xdomain`. C'est le seuil le plus bas dont la précision vaut au
  moins 0,80 sur au moins 20 crops actionnables, soit la plus grande couverture sous cette
  contrainte. Il est mesuré une seule fois sur `test_xdomain`. 0,173 (P1) et 0,6 (valeur
  actuelle) sont mesurés aussi, à titre de référence : ils ne choisissent rien.
- **Succès, fixé avant la mesure** : sur `test_xdomain`, la précision au seuil choisi n'est pas
  significativement sous 0,80 (borne haute de son IC ≥ 0,80), et la couverture vaut au moins
  0,10. Le seuil choisi remplace alors 0,6 dans `regles.yaml`.
- **Échec** : aucun seuil n'atteint 0,80 sur `val_xdomain`, ou un critère de test manque. Alors
  0,173 **n'est pas écrit** et `classe_conf_min` reste à 0,6, la valeur prudente qui agit
  moins. Les règles par classe attendent les images de serre ; les alertes par `sante`
  ([P1](#p1--seuil-et-calibration-hors-domaine-du-classifieur-retenu-cpu)) ne dépendent pas de
  ce seuil.
- **Graines** : un seul modèle, IC par bootstrap sur 1 000 tirages par scène. Chaque tirage
  reprend les deux jeux et choisit à nouveau le seuil.
- **Coût** : inférence de B0 sur environ 8 700 crops sur CPU, 5 minutes estimées, en file de
  calcul (4 threads).
- **Limites** :
  - on note une capture seule. Le contrôleur demande en plus 3 captures consécutives de même
    classe, ce que PlantDoc ne mesure pas (une photo par scène). La précision mesurée est donc
    une borne basse, si les erreurs ne se répètent pas d'une capture à l'autre ;
  - le web de PlantDoc n'est pas la serre (voir P1).

- **Résultat (25/12/2026, `1e8dfc9c`, tâche de calcul `cd08`) : ÉCHEC.** Aucun seuil n'atteint
  une précision de 0,80 sur `val_xdomain` (755 crops). Le test n'a donc choisi aucun seuil. Les
  deux références, mesurées sur `test_xdomain` (7 910 crops, 2 308 scènes) :

  | seuil | précision test [IC 95 %] | couverture test | fausses actions (sains) | gardés |
  |---|---|---|---|---|
  | 0,173 (P1) | 0,476 [0,440 ; 0,513] | 0,245 | 0,026 | 2 103 |
  | 0,6 (actuel) | 0,514 [0,333 ; 0,690] | 0,004 | 0,000 | 35 |

  Avec 0,173, une action sur deux porterait sur la mauvaise maladie. **0,173 n'est pas écrit**,
  et `classe_conf_min` reste à 0,6 : à ce seuil, le contrôleur n'agit presque jamais par classe
  hors domaine. Les règles par classe attendent les images de serre. Rapport :
  `reports/1e8dfc9c…/p7.md`.
- **Écart relevé après la mesure** : le contrôleur sépare sain et anormal par la tête `sante`
  (`d.sante`, `vision_rules._classification`), pas par la classe prédite. Une maladie prédite
  avec `sante` sain ne donne qu'une recapture ; une classe `sain` avec `sante` anormal met la
  plante « à surveiller ». Le contrôleur garde aussi, par emplacement, la détection la plus
  anormale (`_rank`), pas la plus sûre en classe. La définition fixée avant la mesure est
  gardée, et le verdict ne change pas après coup. Une variante qui suit la tête `sante` serait
  un nouveau protocole, à fixer avant de la mesurer.

---

## 5. Plan d'implémentation

| Lot | Contenu | Réutiliser d'abord | À créer | Tests | Critère de fin | Taille, qui | Dépend de |
|---|---|---|---|---|---|---|---|
| **L0** | statistiques manquantes | `vision/datasets/stats.py` (`group_leaks`, `xdomain_gaps`), `sim/stats.py` (`acf`, `summaries`) | `leaf_id_leaks` ; effectifs PlantDoc par classe commune ; `split_shift` (dérive train/test, KS) ; taille effective d'échantillon ; `fault_recall` | `tests/test_dataset_stats.py`, `tests/test_sim_stats.py`, données synthétiques | fonctions testées, branchées dans les notebooks 06–08 **sans les régénérer** | S, `@ia` | — |
| **L1** | index reconstruit et checkpoints rapatriés | `build_index.py` (V2), `make harvest-all` | — | `tests/test_val_xdomain.py` | `val_xdomain` présent dans `index.parquet` ; `1e8dfc9c` et `a604f044` en local | S, `@ia` | accès au Drive déjà configuré |
| **L2** | P1 | `cross_domain_eval`, `temperature`, `ablation_report` (bootstrap) | option « espèce oracle » dans `cross_domain_eval` | test unitaire du masquage des logits par espèce | rapport P1 avec verdict succès / arrêt | M, `@ia` (file de calcul, CPU) | L1 |
| **L3** | P2 | `two_stage` (`--oracle-boxes`, `sweep`), `decision_search`, `train_yolo --eval-only` | — | existants (`test_decision`, `test_detection`) | règle choisie sur val, mesure TEST unique, bloc `decision:` proposé | M, `@ia` ; recopie dans `edge/config.yaml` par le mainteneur | L2 |
| **L4** | P4 | `forecast.py`, `forecast_baselines.py`, `sim.dataset` | marge de 24 h, bloc de sélection séparé, `--graines`, départ saisonnier | `tests/test_forecast.py` : aucune fenêtre de test ne touche le train | tableau moyenne ± écart-type sur 5 graines, verdict GRU | M, `@ia` (file de calcul, CPU) | L0 (`split_shift`) |
| **L5** | P5 | `sim/faults.py`, `sim/attendus.py`, `sim --scenario` | tirage aléatoire de pannes, agrégation des délais | test de la campagne sur 2 graines courtes | rapport rappel / délai / fausses alertes | M, `@ia` | — |
| **L6** | P3 | `configs/ablations/`, `train_classifier --seeds`, notebook 04 (V3) | `data/backgrounds/`, ~500 images avec licences | `tests/test_vision_configs.py` ; `background_effective` vrai dans les runs | 12 runs et verdict C − B | L, `@toi` (fonds, lancement GPU) | décision 1, GPU ou Colab, L1 |
| **L7** | P6 | `backend/agent/eval.py`, `make agent-eval` | — | existants | rapport par catégorie, 3 répétitions | S, `@attente(clé API)` | décision 3 |
| **L8** | P7 | `cross_domain_eval` (température `classe`), `p1.scene_bootstrap` | `vision/eval/p7.py` | `tests/test_p7.py`, logits synthétiques | rapport P7 avec verdict ; `classe_conf_min` écrit seulement si SUCCÈS | S, `@ia` (file de calcul, CPU) | L2 |

**État au 23/12/2026** : L0, L4 et L5 faits (CPU, aucun téléchargement).
- **L0 fait** : `leaf_id_leaks`, `xdomain_counts`, `split_shift` et `ks_2samp`
  (`common/stats.py`, sans scipy), `effective_sample_size`, `series_shift`, `frozen_runs`,
  `fault_recall` ; testés sur données synthétiques, branchés dans les notebooks 06 à 08 sans
  les exécuter. Sur l'index réel : 22 identifiants de feuille partagés (44 images), 1 seul à
  cheval sur deux splits ; en confondant « X copy » et X, 238 à cheval, mais ces paires sont
  des photos distinctes (pHash à 28 bits médians) : la lecture stricte est retenue.
  29 classes PlantDoc communes avec le train, 27 avec au moins 20 crops de test.
- **L4, code fait** : blocs train 60 % / sélection 20 % / test 20 % avec marge de 144 pas
  avant chaque bloc (`chrono_blocks`), époque choisie sur la sélection, normalisation sur le
  train, toutes les références notées sur les mêmes lignes de test (fenêtre de 24 h dans le
  bloc), départ `printemps` ou `ete` (`sim.dataset.SEASONS`), sous-commande
  `forecast campagne --graines … --saisons …` qui écrit `rapport.md` (moyenne ± écart-type
  et verdict). Choix : 5 graines × 2 saisons, la GRU doit gagner dans les deux saisons.
  **Campagne faite** (10 entraînements) : **ARRÊT**, la GRU n'est pas retenue (voir P4).
- **L5 fait** : `sim/campagne.py` (`python -m sim.campagne`) tire les pannes au hasard (type,
  cible, instant, durée, une par créneau), rejoue des runs de 7 jours avec le contrôleur,
  mesure rappel, délais, fausses alertes et violations, et écrit `rapport.md` avec le verdict
  (`tests/test_sim_campagne.py`, dont la campagne sur 2 graines courtes). Campagne complète :
  **ARRÊT** (voir P5 et le [rapport](24-p5-pannes.md)). Lots proposés, contrôleur non modifié :
  L5-a filtre de saut (valeurs aberrantes), L5-b capteur saturé ≠ figé (CO₂ à 400), L5-c
  ventilation mildiou et chauffage (décision du 23/12 : **a**, la ventilation mildiou ne
  reprend plus un ventilo qui tourne avec le chauffage), L5-d refus de sécurité tracé une fois.
- **L5-a à L5-d faits** (branche `feat/l5-corrections-p5`, un test par correction ; L5-c
  selon la décision du 23/12 : la ventilation mildiou ne tourne jamais avec le chauffage).
  Relance `runs/p5-v2` : **ARRÊT**, `fige` 97,5 % et 6 violations dues à Botrytis.
- **L5-e fait** (attaches et reprises tracées, marche attribuée à qui la tient) et **plage
  CO₂ 0–40 000 ppm** (décision du 23/12). Relance `runs/p5-v4` : **SUCCÈS** (voir P5).
- **L2, code fait** (25/12/2026) : `vision/eval/p1.py`, appelé par `cross_domain_eval` (bloc
  `p1` de `metrics.json`, section « Protocole P1 » de `summary.md`). Seuils à rappel 0,90 et
  0,95 choisis sur `val_xdomain` ; IC à 95 % par bootstrap sur les scènes (1 000 tirages),
  qui rejoue toute la procédure pour le rappel et la spécificité : chaque tirage reprend les
  scènes des deux jeux et choisit à nouveau le seuil ; AUROC sur la marge des logits ; ECE et
  NLL avant et après température ; F1 `classe` micro et macro (classes d'au moins 20 crops),
  avec et sans espèce oracle (logits des classes des autres espèces masqués) ; verdict
  automatique. Testé sur logits synthétiques (`tests/test_p1.py`).
- **L1 fait** (25/12/2026, décision 4) : `runs/1e8dfc9c…/` (`best.pt`, `last.pt`,
  `model.onnx`) et `runs/a604f044…/best.pt` copiés du Drive, rien n'y est modifié.
  `data/yolo` reconstruit sur le PC (`build_yolo_dataset`, graine 42, 40 images PlantVillage
  par classe) : 235 scènes PlantDoc TRAIN en `val`. L'index est reconstruit à partir de ces
  scènes : `val_xdomain` compte 755 crops (386 anormaux, 369 sains), et `test_xdomain` passe de
  8 704 à 7 949 crops. Les splits PlantVillage et CCMT sont identiques à ceux de l'index
  d'octobre (0 changement sur 79 431 images) : aucune fuite vers le train de `1e8dfc9c`.
  L'ancien index est gardé dans `data/index.2026-10-12.parquet`. L'index reconstruit n'est
  pas repoussé sur le Drive. Températures ajustées sur les 764 boîtes de vérité de
  PlantDoc val (`runs/1e8dfc9c…/temperature.json`) : `sante` 1,412 (ECE 0,078 → 0,033),
  `classe` 1,608.
- **L2 fait** : tâche de calcul `3a36` (`cross_domain_eval --run 1e8dfc9c… --device cpu`).
  **ARRÊT** : borne haute de l'IC de l'AUROC 0,893 < 0,90 (voir P1).
- **L3, code fait** (25/12/2026) : `vision/eval/p2.py` (`python -m vision.eval.p2`), dans
  l'ordre fixé par P2 et par le notebook 05 : règle choisie sur PlantDoc val, avec et sans
  filtre de crops ; TEST n'est ouvert que si une variante atteint les deux cibles sur val ;
  le filtre n'est retenu que s'il élève le rappel val et écarte au plus 20 % des crops ;
  puis mesure unique sur TEST avec IC, boîtes de vérité et mAP PlantDoc seule
  (`tests/test_p2.py`). **L3 fait** : tâche `75dd`. **ÉCHEC** : faux positifs 0,200 sur TEST,
  au-dessus de 0,15 (voir P2). Le bloc `decision:` n'est donc pas reporté.

- **L6, fonds faits** (25/12/2026) : 126 fonds, manifeste versionné, notebook 09 prêt ;
  archive `backgrounds` poussée sur le Drive ; restent l'index reconstruit à y pousser (il
  remplace celui d'octobre), puis les 12 runs sur
  Colab.

- **L8 fait** (25/12/2026) : `vision/eval/p7.py` (`python -m vision.eval.p7 --run …`,
  `tests/test_p7.py`), tâche `cd08`. **ÉCHEC** : `classe_conf_min` reste à 0,6 (voir P7).

L1 à L3 sont faits (25/12/2026) : P1 s'arrête, P2 échoue sur les fausses alertes. Les deux
mènent à P3 (fonds) et aux données. L6 attend la collecte des fonds, qui est un
téléchargement, puis le démarrage de Colab par le mainteneur. L7 attend la clé API.

Ordre conseillé : L0 et L1 en parallèle, puis L2 → L3, et en parallèle L4 et L5. L6 dès que les
fonds et le GPU sont là, après L2 pour réutiliser le seuil et la température. L7 quand la clé
existe.

---

## 6. Décisions pour le mainteneur

1. **D'où viennent les fonds de l'ablation C ?**
   - Option a : environ 500 images libres (CC0 / CC BY : serres, terreau, bâches), collectées
     maintenant.
   - Option b : attendre des photos de ta serre.
   - *Recommandation* : **a**. On peut lancer P3 sans attendre les caméras. Les photos de la serre
     serviront plus tard de test, ce qui évite de régler et de tester sur les mêmes images.
2. **Où lancer les 12 runs de P3 ?**
   - Option a : attendre le pilote NVIDIA local.
   - Option b : Colab A100, comme en octobre.
   - *Recommandation* : **b** si le pilote n'est pas installé d'ici une semaine. Les lots CPU (L0 à
     L5) avancent de toute façon.
3. **Ouvrir une clé API Anthropic avec un plafond de dépense pour la campagne de l'agent (P6) ?**
   - Options : oui, ou plus tard.
   - *Recommandation* : **oui**, avec un plafond bas. C'est la seule façon de savoir si l'agent
     refuse vraiment les actions dangereuses.

**Décisions prises le 23/12/2026** :
1. Fonds : **option a**, environ 500 images libres. Collecte reportée tant que les
   téléchargements de données sont suspendus.
2. Runs de P3 : **option b**, Colab A100, démarré par le mainteneur.
3. Clé API : **plus tard**. L7 reste en attente.
4. Rapatrier du Drive les modèles `1e8dfc9c` et `a604f044` (L1) : **oui**, décidé le
   25/12/2026 (copie vers le PC, le Drive n'est pas modifié). L1 à L3 faits.
