# 03 — Phase 1 : classifieur spécialisé

**But** : un modèle léger, déployable sur Hailo, qui dit pour une image de feuille ou de plante **quelle espèce**, **saine ou anormale**, et **quelle maladie ou quel nuisible**, et qui reste fiable **hors des conditions de laboratoire**.

## 1. Modèle — `vision/models/multihead.py`

```
image 224×224 ──► backbone timm (sans tête) ──► features (pool) ──┬─► tête espece   (16)
                                                                  ├─► tête sante    (2)
                                                                  └─► tête classe   (~55)
```

| Backbone | Paramètres | Rôle |
|---|---|---|
| `efficientnet_b0` | 5,3 M | **choix principal**, bien supporté par Hailo |
| `mobilenetv3_large_100` | 5,5 M | alternative plus rapide |
| `convnext_nano` | 15 M | référence haute (plafond de performance, pas forcément déployé) |

Poids pré-entraînés ImageNet. Têtes : `Dropout(0.2)` + `Linear`.

**Opérateurs** : n'utiliser que des couches compatibles avec le Hailo Dataflow Compiler (conv, BN, ReLU/SiLU/HardSwish, pooling, linear). Vérifier tôt avec un export ONNX de test (voir [05](05-edge-deploiement.md)).

## 2. Entraînement — `vision/train/train_classifier.py`

| Élément | Valeur de départ |
|---|---|
| Loss | `L = 1.0·CE(classe) + 0.5·CE(espece) + 1.0·CE(sante)`, label smoothing 0,1 |
| Classes ambiguës | exclues de la loss `classe` (cible `-100`), conservées pour `espece` et `sante` ; la tête `classe` ne les prédit pas (53 sorties) |
| Étiquettes contradictoires | tout `groupe` de quasi-doublons portant plusieurs `classe` est écarté (715 images : 612 CCMT, 64 PV, 39 PlantDoc) |
| Déséquilibre | `WeightedRandomSampler` (poids ∝ 1/√effectif de la classe) |
| Optimiseur | AdamW, lr 1e-3 (têtes) / 3e-4 (backbone), weight decay 0,05 |
| Planning | 2 epochs avec backbone gelé (sans gradient **et** en mode `eval` : BatchNorm figée, [18 V4](18-ameliorations-logicielles.md)), puis fine-tuning complet ; cosine + warmup ; 25–30 epochs |
| Batch | 64, AMP fp16 (adapté aux 6 Go de VRAM) |
| Résolution | 224 (puis essai à 256 / 288 si le gain cross-domain le justifie) |
| Sélection du modèle | meilleur **F1 macro `sante` sur `val`** + suivi du F1 `classe` |
| Seed | fixée, enregistrée |

Configuration en YAML (`configs/clf_effnet_b0.yaml`, chargée par `vision/train/config.py` : héritage `_base_`, surcharges `--set cle=valeur`). Chaque run est enregistré dans **MLflow** : config, version de la taxonomie, hash de l'index, métriques et artefacts (matrices, Grad-CAM, poids).

## 3. Écart de domaine : le cœur du travail

PlantVillage montre une feuille isolée sur fond uni, sous une lumière homogène. La serre offre au contraire un feuillage dense, un fond encombré et un éclairage LED horticole (rose/violet). Un modèle naïf atteint environ 99 % sur PlantVillage et s'effondre sur des images réelles. Trois leviers permettent de l'éviter.

### 3.1 Augmentations (`vision/datasets/augment.py`, albumentations)
- géométriques : `RandomResizedCrop(scale=0.3–1.0)`, flips, rotation ±30°, perspective ;
- photométriques : `ColorJitter` fort, **variation de teinte simulant les LED** (gain R/B), **balance des blancs « carte grise » simulée** (gains RGB aléatoires, saturation, puis correction de `gray_card_wb` estimée avec 3 % d'erreur : le réseau voit le résidu de la correction faite sur le Pi ; `augment.grey_card`, p 0,3, [18 V9](18-ameliorations-logicielles.md)), `RandomGamma`, `CLAHE` ;
- dégradations : flou de mouvement ou gaussien, bruit ISO, compression JPEG (qualité 30–90), ombres aléatoires ;
- `CoarseDropout` (occlusions par d'autres feuilles).

Les workers du DataLoader (CPU) ne font que le décodage, le remplacement de fond, la géométrie, les ombres et le CLAHE, et rendent des images uint8. Les opérations pixel par pixel (couleur, LED, gamma, flou, bruit, JPEG, `CoarseDropout`) et la normalisation tournent par batch sur le GPU (`vision/datasets/batch_augment.py`), avec des paramètres tirés pour chaque image. Le bruit ISO y est une approximation de celui d'albumentations.

### 3.2 Remplacement de fond (contribution originale) — `BackgroundPaster` dans `augment.py`
PlantVillage fournit `segmented/`, des versions détourées qui permettent d'extraire les masques.
1. Constituer `data/backgrounds/` : photos de serre, de feuillage, de terreau, de bacs hydroponiques (les nôtres, plus des images libres de droits).
2. Avec une probabilité p = 0,5, coller la feuille masquée sur un fond aléatoire (léger flou des bords, harmonisation des couleurs).
3. Variante « multi-feuilles » : coller 2 à 4 feuilles ; seule la feuille principale porte l'étiquette.

C'est l'ablation la plus importante à mesurer (avec et sans), voir §4.

Implémentation : masque = seuil sur le fond noir de `segmented/` + ouverture/fermeture + plus grande composante, trous remplis (les lésions sombres restent « feuille »). L'harmonisation ne touche que la luminance (L de LAB) : la chrominance porte les symptômes (jaunissement, taches). Sans fonds dans `data/backgrounds/`, `BackgroundPaster` se désactive alors avec un avertissement (`remplacement de fond DÉSACTIVÉ`) au lieu de lever une erreur, pour que chaque config de `configs/` reste exécutable ([18 V1](18-ameliorations-logicielles.md), vérifié par `tests/test_vision_configs.py`). Le run enregistre `background_effective=False` dans MLflow : un tel run **n'est pas** une ablation « avec fond » ([14 §4.2](14-resultats-phase1.md)). Le notebook 04 garde son contrôle `ensure_backgrounds`, qui refuse de lancer C–E sans fonds.

#### Constitution de `data/backgrounds/` (non versionné ; jeu du 25/12/2026 : 126 fonds, critères figés dans [24 P3](24-protocoles-experimentaux.md))
Collecte : `python -I tools/collect_backgrounds.py search|download|check|sheets|select|verify` (Wikimedia Commons, CC0 et CC BY) ; manifeste versionné `tools/backgrounds_manifest.csv`, rejets et motifs dans `tools/backgrounds_rejets.csv`. Les lignes ci-dessous décrivent l'intention d'origine.

- **Contenu visé** : environ 500 images sans feuille au premier plan : intérieurs de serre, terreau, bâches et paillages plastiques, banquettes, bacs hydroponiques, sols et allées ; de préférence nos propres photos de la serre (Pi Camera), sous LED et en lumière du jour.
- **Sources libres** : Wikimedia Commons, Openverse, Unsplash, Pexels, en ne gardant que les licences qui autorisent la modification et l'entraînement (CC0, CC BY, CC BY-SA, licences Unsplash/Pexels). Pas d'image sans licence explicite, pas de NC ni de ND.
- **Traçabilité**, sur le modèle de `frontend/public/sprites/LICENCES.md` : un `data/backgrounds/LICENCES.md` livré avec l'archive, une ligne par image ou par lot (`fichier | source (URL) | auteur | licence | date`). Nos photos y figurent comme « photo du projet ».
- **Préparation** : JPEG, côté long ≤ 1024 px, sous-dossiers libres (`serre/`, `terreau/`, `bache/`…) car `BackgroundPaster` les parcourt récursivement ; écarter les doublons (`vision/datasets/near_duplicates.py`).
- **Diffusion** : `tools/get_datasets.sh push backgrounds` (jeu `backgrounds` de [data-drive](data-drive.md)).

### 3.3 Grad-CAM comme garde-fou
Si les cartes d'attention tombent sur le fond ou les bords, le modèle exploite un raccourci : il faut renforcer le remplacement de fond.

## 4. Évaluation — `vision/eval/cross_domain_eval.py` (métriques : `vision/eval/metrics.py`)

| Jeu | Rôle |
|---|---|
| `test` (PV + CCMT) | performance in-domain |
| `val_xdomain` (crops PlantDoc des scènes de réglage) | choix du checkpoint et du seuil `sante` ([18 V2](18-ameliorations-logicielles.md)) |
| `test_xdomain` (PlantDoc, crops des bounding boxes) | **métrique de référence** : généralisation au réel |

**Réglage hors domaine** ([18 V2](18-ameliorations-logicielles.md)). Le val in-domain est saturé (≈ 0,99) et ne départage pas les epochs sur ce qui compte. Chaque epoch est donc évaluée aussi sur `val_xdomain` ([02 §3](02-donnees.md)), et le meilleur checkpoint est celui du meilleur **rappel « anormal » à spécificité 0,85** sur ce jeu (`train.select_split: val_xdomain`, `select_metric: sante/rappel_spec85` ; seuil réglé sur le jeu lui-même, donc une mesure optimiste, utile seulement pour comparer les epochs). Avec un index sans `val_xdomain`, la sélection revient sur `val` avec un avertissement (`select_split_effective` dans MLflow). `cross_domain_eval` choisit ensuite le seuil `sante` sur `val_xdomain` (le plus bas qui garde 85 % des crops sains sains, sur les probabilités calibrées par `temperature.json` s'il existe) et le mesure sur `test_xdomain` : `sante/seuil_val_xdomain`, `sante/recall_seuil`, `sante/specificite_seuil` (`seuil_sante` dans `metrics.json`). La température ([15 B4](15-ameliorations-detection.md)) est ajustée sur les boîtes de vérité des mêmes scènes : checkpoint, seuil et température viennent du même jeu de réglage, disjoint du test.

Métriques rapportées :
- `sante` : **rappel « anormal »** (on ne veut pas rater une plante malade), spécificité, précision, F1, AUROC, et rappel et spécificité au seuil réglé sur `val_xdomain` ;
- `espece` : accuracy, F1 macro ;
- `classe` : F1 macro, top-3 accuracy, sur les classes communes à PlantDoc ;
- matrices de confusion **par source** ;
- calibration (ECE) : les seuils d'alerte de la phase 3 s'appuient sur les confiances.

### Ablations prévues
| # | Variante | Question |
|---|---|---|
| A | baseline, augmentations légères | référence |
| B | + augmentations fortes | gain photométrique |
| C | + remplacement de fond | **gain cross-domain attendu le plus fort** |
| D | B/C + CCMT en plus de PV | apport des images « terrain » de CCMT |
| E | ConvNeXt-Nano | plafond de performance |

Configurations : `configs/ablations/{A_baseline,B_strong_aug,C_background,D_ccmt,E_convnext}.yaml` (chacune hérite de la précédente ; D = configuration principale).

**Variance** ([18 V3](18-ameliorations-logicielles.md)) : l'écart entre deux runs identiques (≈ 0,02, [14 §1](14-resultats-phase1.md)) est du même ordre que la plupart des effets mesurés. Chaque ablation se lance donc sur plusieurs graines (`--seeds 42 43 44`, ou une liste `seeds:` dans la config), un run par graine, inscrits sous le même nom dans `reports/ablations.json` (`"B_strong_aug": ["<run 42>", "<run 43>", "<run 44>"]`, `add_run` de `ablation_report.py` ; une chaîne seule reste acceptée). Le rapport affiche « moyenne ± écart-type » et un IC bootstrap 95 % de la moyenne sur la métrique de décision (par défaut AUROC `sante` sur PlantDoc, `--metric split:métrique`). Une ablation n'est **retenue** que si son IC ne recouvre pas celui de la base (`--base`, défaut `A_baseline`) ; avec moins de 2 graines d'un côté, elle est « non décidable ». Avec 3 graines, l'IC reste grossier (il ne sort pas de l'étendue des valeurs) : c'est un garde-fou contre les faux gains, pas une mesure fine.

Sorties de l'évaluation : `reports/<run_id>/metrics.json`, `summary.md` (tableau prêt à coller), matrices de confusion `sante` et `classe` par jeu et par source. Les classes ambiguës sont rapportées à part (`sante`, `espece`). Sur `test_xdomain`, la métrique `classe` ne porte que sur les classes communes à PlantDoc et aux sources d'entraînement du run.

Livrable : `reports/phase1.md`, avec le tableau des ablations, les matrices et une planche Grad-CAM.
Analyse des premiers résultats et pistes d'amélioration : [14](14-resultats-phase1.md).

## 5. Explicabilité — `vision/eval/gradcam.py`
- Grad-CAM sur la dernière couche convolutive **spatiale** (détectée automatiquement : le `conv_head` de MobileNetV3, appliqué après le pooling, est ignoré), pour chaque tête ;
- planche de 32 exemples par source (bonnes et mauvaises prédictions) ;
- `--save-cams` enregistre les cartes brutes (`.npz`), réutilisées comme **pré-annotations** pour YOLO (voir [04](04-detection-yolo.md#2-annotation-semi-automatique)).

## 6. Critères de sortie de la phase 1
- F1 `sante` in-domain ≥ 0,97 ;
- **rappel « anormal » sur PlantDoc ≥ 0,80** (objectif réaliste ; la littérature rapporte de fortes chutes cross-domain) ;
- **spécificité `sante` sur PlantDoc ≥ 0,85 au seuil réglé sur `val_xdomain`** ([18 V2](18-ameliorations-logicielles.md)), pour que le rappel ne s'obtienne plus en prédisant « anormal » partout ;
- export ONNX validé (écart < 0,5 point par rapport à PyTorch) : `vision/export/to_onnx.py`.

Les critères d'origine (F1, rappel, ONNX) sont atteints mais insuffisants (le rappel seul récompense un biais « anormal ») : voir [14](14-resultats-phase1.md) §5 et §7. Le critère de spécificité, ajouté par V2, est vérifié par `ablation_report.py` ; il demande de réévaluer les runs sur un index reconstruit.

## 7. Commandes et notebooks

Les entraînements réels se font sur GPU, via les notebooks de `notebooks/` (Colab : badge en tête de chaque notebook ; données servies par Google Drive, voir [data-drive](data-drive.md)) :

| Notebook | Rôle |
|---|---|
| `01_donnees.ipynb` | effectifs, exemples, aperçu des augmentations et du remplacement de fond |
| `02_entrainement.ipynb` | un run (`CONFIG`, `SET`) : entraînement, évaluation, Grad-CAM, ONNX |
| `03_evaluation.ipynb` | évaluation d'un run existant (`RUN_ID`, défaut : le plus récent) |
| `04_ablations.ipynb` | A–E à la suite, reprise via `reports/ablations.json`, puis `reports/phase1.md` |

Les notebooks sont générés par `tools/notebooks/build.py` (`make notebooks`, vérifié par `tests/test_notebooks.py`) : modifier le générateur, pas les `.ipynb`. Sur Colab, les sorties (`runs/`, `reports/`, `mlruns/colab/`) sont copiées sur le Drive toutes les 10 min ; sur le PC, `make harvest`.

En ligne de commande :
```bash
python -m vision.train.train_classifier --config configs/clf_effnet_b0.yaml
python -m vision.train.train_classifier --config configs/ablations/A_baseline.yaml
python -m vision.eval.cross_domain_eval --run <run_id>      # reports/<run_id>/
python -m vision.eval.gradcam --run <run_id> [--save-cams]
python -m vision.export.to_onnx --run <run_id>              # runs/<run_id>/model.onnx
python -m vision.train.train_classifier --config configs/ablations/B_strong_aug.yaml --seeds 42 43 44
python -m vision.eval.ablation_report [--base A_baseline]   # reports/ablations.json → reports/phase1.md
# smoke test CPU : --subset 512 --limit-batches 5 --device cpu --set train.epochs=2
```
Chaque run écrit `runs/<run_id>/{best,last}.pt` (poids, config, vocabulaires des têtes, version de taxonomie) et enregistre dans MLflow (SQLite `mlruns/mlflow.db`, le stockage fichier étant refusé par MLflow 3) la config aplatie, la version de la taxonomie, le sha256 de `index.parquet` et le commit git.
