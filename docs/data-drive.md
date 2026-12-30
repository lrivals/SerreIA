# Données sur Google Drive

Les datasets ne passent pas par git. Pour les retrouver sur une autre machine ou sur Colab, chaque jeu prêt est archivé en un tar puis copié sur Google Drive, dans `MyDrive/SerreIA/data/`. Les notebooks (`notebooks/`) et `tools/notebooks/drive_data.py:prepare_data` vont le chercher là.

```
MyDrive/SerreIA/
  data/   <jeu>.tar      un tar non compressé par jeu, liens suivis (arborescence de data/)
          <jeu>.tar.sha256   son manifest SHA-256 (format sha256sum)
  runs/   runs/ reports/ mlruns/colab/   sorties des notebooks Colab, même chemin que dans le dépôt
```

Système repris d'EmbeddedComputervision (skill `drive-data-archives`).

## Mise en place de rclone (une fois par PC)

```bash
sudo apt install rclone
rclone config create gdrive drive scope=drive   # ouvre le navigateur : connexion Google
rclone lsd gdrive:                              # dossiers du Drive
rclone about gdrive:                            # espace libre
```

Les archives vont dans `gdrive:SerreIA/data`. Pour changer de destination : variable `DRIVE_REMOTE` (ex. `DRIVE_REMOTE=autre:Dossier/data`), lue par `tools/get_datasets.sh` et `drive_data.prepare_data`.

## Exporter un jeu

Sur le PC qui a le jeu (marqueur présent, `tools/get_datasets.sh check`) :

```bash
tools/get_datasets.sh push <jeu>…
rclone ls gdrive:SerreIA/data   # tailles sur le Drive
ls -l data_archives/            # doivent être identiques ; data_archives/ peut ensuite être vidé
```

`push` lance `pack` (chemins du jeu sous `data/` → `data_archives/<jeu>.tar`, liens suivis, `*.zip`, `*.tar`, `*.part` et les chemins de `EXCLUDE` exclus), puis `rclone copy` de l'archive et de son manifest. `data_archives/` est ignoré par git.

## Manifest SHA-256

Chaque archive a son manifest `<jeu>.tar.sha256` (une ligne `<somme>  <jeu>.tar`, vérifiable avec `sha256sum -c`), qui l'accompagne sur le Drive.

| Commande | Effet |
|---|---|
| `pack` (et donc `push`) | hache l'archive pendant son écriture et écrit le manifest à côté |
| `unpack` (et donc `pull`, `prepare_data`) | hache le tar pendant l'unique lecture, extrait dans un dossier d'attente `data/.unpack-<jeu>.*`, et ne le fusionne dans `data/` que si la somme correspond. Sinon : `SHA-256 MISMATCH`, code 1, `data/` inchangé |
| `verify <dossier> <jeu>…` | compare l'archive à son manifest, sans extraire |
| `manifest <dossier> <jeu>…` | (ré)écrit le manifest d'après l'archive telle qu'elle est |

Une archive sans manifest (poussée avant le 20/12/2026) est extraite avec un avertissement ; `REQUIRE_SHA256=1` la refuse. Pour équiper une archive déjà sur le Drive sans la reconstruire :

```bash
tools/get_datasets.sh manifest data_archives <jeu>    # archive locale identique à celle du Drive
rclone copy data_archives/<jeu>.tar.sha256 gdrive:SerreIA/data
```

| Jeu | Contenu archivé (`data/…`) | Taille | Marqueur (`data/…`) | Sur le Drive | Remarque |
|---|---|---|---|---|---|
| `index` | `index.parquet`, `index_rejets.txt` | 7,4 Mo | `index.parquet` | 30/12/2026 | à repousser après chaque `build_index` |
| `plantvillage` | `plantvillage/{color,segmented}` | 1,53 Go | `plantvillage/segmented/Tomato___healthy` | 30/12/2026 | `grayscale/` exclu (inutilisé) |
| `ccmt` | `ccmt/raw` | 1,36 Go | `ccmt/raw/Tomato/healthy` | 12/10/2026 | `augmented/` (6,9 Go, fuite) exclu |
| `plantdoc` | `plantdoc/{train,test,crops}` | 1,71 Go | `plantdoc/crops/test` | 30/12/2026 | images VOC + crops du classifieur |
| `backgrounds` | `backgrounds` | 45,6 Mo | `backgrounds` | 25/12/2026 | 126 fonds (docs/24 P3) |
| `yolo` | `yolo` | — | `yolo/data.yaml` | — | jeu de détection (docs/04 §2), liens suivis ; reconstructible en ~1 min (`build_yolo_dataset`) |

`plantvillage` et `plantdoc`, retirées du Drive le 23/12/2026 pour faire de la place, y sont revenues le 30/12 avec l'index à jour. Ce jour-là, les cinq archives du Drive (hors `yolo`) étaient identiques à celles du PC (MD5) et ont toutes leur manifest.

Tailles : taille des archives (`ls -l data_archives/`). Après un envoi, remplir la colonne « Sur le Drive » avec la date. Vérifier l'espace avec `rclone about gdrive:` avant un gros envoi.

## Accès

**Un jeu présent est utilisé tel quel ; sinon il est récupéré sur le Drive.** Aucun jeu n'a de téléchargement direct : les sources ont été préparées à la main (docs/02-donnees.md §1).

| Où | Jeu absent |
|---|---|
| PC, ligne de commande | `tools/get_datasets.sh pull <jeu>` |
| PC, notebook | la cellule d'environnement lance `pull` (rclone) ; sinon elle s'arrête avec la commande |
| Colab | Drive monté + `unpack` (lecture séquentielle du tar, extraction sur le disque local) |

```python
drive_data.prepare_data("plantvillage")  # "ready" | "drive" | "rclone" | "download"
drive_data.ensure(["index", "plantvillage"])  # comme les notebooks (Colab ou PC)
```

## Sorties des notebooks

Sur Colab, l'entraînement tourne dans `drive_data.PeriodicSync(drive_data.OUTPUTS)` : `runs/` (checkpoints), `reports/` (évaluations, planches) et `mlruns/colab/` (base MLflow de Colab) sont copiés dans `MyDrive/SerreIA/runs/<même chemin>` toutes les 10 min et à la fin. La cellule d'environnement appelle `restore_all` : une nouvelle session retrouve les runs précédents (notebook 03, reprise du notebook 04).

Sur le PC :

```bash
make harvest       # json, csv, md, png, txt, base MLflow (sans les poids), puis runs-report
make harvest-all   # tout, checkpoints compris, puis runs-report
make runs-report   # reports/runs.md seul
mlflow ui --backend-store-uri sqlite:///mlruns/colab/mlflow.db   # runs faits sur Colab
```

`reports/runs.md` (`python -m tools.runs_report`) liste chaque run de `mlruns/mlflow.db` (PC) et de `mlruns/colab/mlflow.db` (Colab) : id, nom, expérience, début, durée, statut, paramètres clés de la configuration et métriques principales (meilleur score de validation, métriques finales du détecteur, évaluation croisée). Les bases sont lues en lecture seule, sans MLflow : aucune migration de schéma, aucune écriture dans une base récupérée. Il est régénéré en entier à chaque appel ; d'autres bases : `--store NOM=chemin.db`.

Colab écrit dans une base MLflow séparée (`mlruns/colab/mlflow.db`) : la récupération n'écrase jamais `mlruns/mlflow.db` du PC. Les artefacts MLflow enregistrés sur Colab pointent vers `/content/SerreIA/…` ; les checkpoints utiles sont dans `runs/<run_id>/`.

## Pièges

- Seul le tar est lu sur le Drive, d'un bloc ; jamais les fichiers à travers le montage.
- `pack` écrit `<jeu>.tar.part` puis le renomme : un `.tar` est complet. Un `.part` restant peut être supprimé.
- `unpack` interrompu (Ctrl-C, session Colab coupée) peut laisser un dossier `data/.unpack-<jeu>.*` : il peut être supprimé, le jeu n'a pas été marqué prêt.
- Comparer sans télécharger : `rclone hashsum MD5 gdrive:SerreIA/data` contre `md5sum data_archives/*.tar`. Le SHA-256 côté Drive n'est pas disponible avec toutes les versions de rclone (« hash type not supported »).
- `SHA-256 MISMATCH` après `pull` : relancer `pull` (téléchargement abîmé). Si l'archive du Drive a été reconstruite sans son manifest, le réécrire (`manifest`) et le repousser.
- Gros envoi : renvoyer aussi le manifest (`rclone copy data_archives/<jeu>.tar.sha256 gdrive:SerreIA/data`).
- Gros envoi (> 10 Go) : le Drive met plusieurs minutes à finaliser ; rclone peut renvoyer tout le fichier sans le dire. Ne pas relancer `push` (il reconstruit l'archive) : renvoyer le tar existant puis comparer les tailles :
  `rclone copy data_archives/<jeu>.tar gdrive:SerreIA/data --progress --timeout 30m`.
- `rateLimitExceeded` dans les logs rclone (`-vv`) : limite de l'identifiant client partagé de rclone ; rclone réessaie seul. Pour l'éviter, créer son propre client OAuth (`rclone config`, `client_id`).
- Un jeu modifié localement (nouvel index, nouveaux fonds) doit être repoussé ; `pull` ne remplace jamais un jeu présent.
- L'index référence des chemins de `plantvillage`, `ccmt` et `plantdoc` : repousser `index` en même temps qu'un jeu reconstruit.
