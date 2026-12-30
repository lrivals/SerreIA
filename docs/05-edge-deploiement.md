# 05 — Edge et déploiement (Raspberry Pi 5 + Hailo)

## 1. Matériel

| Élément | Choix | Remarque |
|---|---|---|
| Calcul | Raspberry Pi 5, 8 Go | |
| Accélérateur | Raspberry Pi AI Kit (Hailo-8L, 13 TOPS) ou AI HAT+ 26 TOPS (Hailo-8) | le 26 TOPS laisse de la marge pour YOLO + classifieur + PatchCore |
| Stockage | SSD NVMe (via HAT) ou USB | éviter la carte SD pour les écritures d'images |
| Caméras | Camera Module 3 (CSI, ×2 ports) + webcams USB si besoin | NoIR possible plus tard (NDVI) |
| Alimentation | 27 W officielle | |
| OS | Raspberry Pi OS 64 bits (**Trixie**, Python 3.13), `hailo-all` | pas Bookworm : son Python 3.11 est refusé par `serreia` (3.12 au moins) ; ordre des gestes : [25](25-mise-en-service.md) |

## 2. Chaîne d'export — `vision/export/`

```
PyTorch (.pt) ──to_onnx.py──► ONNX (opset 17, entrée fixe 1×3×224×224)
     │                           │ onnxruntime : vérification de l'écart < 0,5 pt
     │                           ▼
     │                 Hailo Dataflow Compiler (sur PC x86, Docker « Hailo AI SW Suite »)
     │                   parse → optimize (quantification INT8, calibration) → compile
     │                           ▼
     │                         .hef ──► Pi 5 (HailoRT / hailo-apps)
```

- **Calibration INT8** : 512 à 1 024 images représentatives, *incluant des images de serre* dès que possible (sinon un mélange des splits `val`).
- Un modèle multi-têtes produit 3 sorties : vérifier leur nom et leur ordre dans le HEF.
- Pour YOLO : partir de la configuration du **Hailo Model Zoo** (`yolov8n`) avec post-processing NMS sur la puce.
- Critère : écart de précision **HEF vs ONNX < 2 points** sur `test` et `test_xdomain`, et **hausse de l'ECE ≤ 0,05** pour `sante` et `classe` (`evaluate_backend --max-ece`, [22 L12](22-idees-litterature.md#l12--vision--calibration-par-tête-et-après-int8-p0)). L'ECE est bruitée sur un petit jeu : élargir `--max-ece` si la porte compare moins de quelques centaines d'images.
- Températures : la quantification change les logits. Après compilation, `python -m vision.export.calibrate_bundle edge/models/<v> --backend har:<v>/clf.q.har` réajuste T sur `val_xdomain` et l'écrit dans `temperature_hef` du manifest, utilisé par le backend Hailo à la place de `temperature`. À lancer avant `evaluate_backend`.
- Benchmark sur le Pi : latence et FPS (`hailortcli benchmark`), température du SoC.

## 3. Service caméra — `edge/camera_service.py`

Boucle (service systemd) :
1. **Planification** : capture toutes les 10 min (paramétrable), plus des captures à la demande via `serre/<zone>/cmd/capture`.
2. **Éclairage maîtrisé** : si les LED horticoles sont colorées, publier `cmd/led` → blanc (ou couper) pendant 2 s, puis capturer. Cela améliore beaucoup la cohérence des images.
3. Pré-traitement : correction de la balance des blancs (mire grise fixe dans le champ), redimensionnement.
4. Inférence : YOLO → crops → classifieur → PatchCore (si disponible) → indicateurs de croissance.
5. Publication MQTT `serre/<zone>/vision/<camera>` (schéma en [01](01-architecture.md#schémas-json), sérialisé avec `common.mqtt.VisionResult` et `encode`).
6. Archivage : JPEG + JSON localement (tampon circulaire de 7 jours), puis upload asynchrone vers le serveur.

Configuration `edge/config.yaml` : caméras (id, zone, résolution, ROI par plante), période, seuils, chemins des HEF.

## 4. De la prédiction à l'alerte (dans `controller`)
- **Règle par capture** : bloc `decision:` de `edge/config.yaml` (`common/decision.py`), la même que l'évaluation hors ligne (`vision.eval.two_stage`) : agrégation des `p_anormal` des feuilles (`max`, `k_feuilles`, `topk_moyenne`, `pondere`), capture anormale si score ≥ `seuil`. Réglée sur PlantDoc val par le notebook 05 ([15](15-ameliorations-detection.md) §4). Bloc `filtre_crops:` : crops trop petits, flous ou au bord écartés avant classification (inactif par défaut).
- **Lissage temporel** : une plante n'est déclarée « anormale » que si le score de la règle est ≥ `seuil` sur **N = 3 captures consécutives** (ou moyenne glissante). Cela supprime les faux positifs dus aux reflets ou aux ombres. `--replay` compte les alertes par jour et par caméra.
- **Fusion avec les capteurs** : par exemple, une détection de mildiou combinée à une humidité supérieure à 85 % pendant plus de 6 h élève le niveau d'alerte.
- Niveaux : `info` (journal), `attention` (dashboard), `critique` (notification).

## 5. Boucle d'apprentissage actif
```
captures ──► incertitude (entropie, conf < 0,6) ou anomalie élevée ──► file Label Studio
   ▲                                                                       │ annotation
   │                                                                       ▼
déploiement HEF ◄── export ◄── ré-entraînement (RTX) ◄── index.parquet (source = serre)
```
- Échantillonnage : 50 images par semaine maximum (incertaines, diversifiées par plante et par heure).
- Chaque nouveau modèle est **évalué sur un jeu de serre figé** avant déploiement, puis déployé uniquement s'il n'y a pas de régression.
- Versionnage du modèle dans les messages MQTT (`"modele": "clf-effb0-v3"`) et dans MLflow.
- C'est ainsi qu'on ajoute **fraise, salades et aromatiques** : nouvelles entrées de taxonomie, puis annotation, puis ré-entraînement.

## 6. Exploitation
- Services systemd : `mosquitto`, `camera_service`, `vision_alerts`, `controller` (la validation des mesures est faite par le firmware, [06 §3](06-capteurs-controle.md#3-firmware-esp32--firmware-platformio-arduino-ou-esp-idf)), avec redémarrage automatique.
- Watchdog matériel du Pi activé.
- Logs : journald + envoi des erreurs au serveur.
- Mises à jour : `edge/deploy.sh [--tag vX] [bundle]` déploie un **tag**, redémarre les trois services, puis attend qu'ils soient actifs et que le contrôleur soit `online` sur MQTT. Sinon, il revient seul à la version précédente (code et modèle). `--rollback` fait ce retour à la main. `SERREIA_DEPLOY_SERVICES` change la liste des unités ; si elle contient `serreia-api`, l'API doit aussi répondre sur `GET /healthz` (`SERREIA_HEALTHZ_URL`, `http://127.0.0.1:8000/healthz` par défaut, `HEALTHZ_ESSAIS` essais à `HEALTHZ_DELAI_S` s), et le contrôle MQTT n'est fait que si `serreia-controller` est déployé ([18 A5](18-ameliorations-logicielles.md)). `SERREIA_LOG_FORMAT=json` (dans `/etc/serreia/mqtt.env` par exemple) fait écrire aux services une ligne JSON par événement dans journald (`common/journaux.py`).
- Mises à jour par release ([18 O4](18-ameliorations-logicielles.md)), qui remplacent à terme `git pull` + `uv sync` sur le Pi : pousser un tag `vX.Y.Z` égal à la version de `pyproject.toml` fait construire par la CI (`.github/workflows/release.yml`) la wheel `serreia` (code et données lues à l'exécution : `regles.yaml`, `recettes.yaml`, migrations, scénarios), le front construit et `SHA256SUMS`, publiés en release GitHub ; `make artefacts` produit les mêmes fichiers dans `dist/`. Sur le Pi, `edge/install_release.sh vX.Y.Z [--depuis dossier]` vérifie les sommes, installe un venv dans `/opt/serreia/releases/<version>`, bascule le lien `current`, redémarre les services choisis (`SERREIA_DEPLOY_SERVICES`, les trois du Pi par défaut, `serreia-api` en plus ou seul là où tourne l'API) avec le même contrôle de santé que `deploy.sh` (MQTT pour le contrôleur, `GET /healthz` pour l'API), et revient seul à la version précédente en échec ; `--rollback` à la main. Les fichiers propres à la serre (`serre.yaml`, `config.yaml`, modèles, état du contrôleur) vivent dans `/opt/serreia/site` (`SERREIA_ROOT`, `common/paths.py`), hors des versions. Mise en place et passage du mode git au mode release : [edge/systemd/README.md](../edge/systemd/README.md#mise-à-jour-par-release-docs18-o4).
- Broker authentifié ([18 M2](18-ameliorations-logicielles.md)) : un compte par rôle (`controleur`, `api`, `ingestion`, `camera`) et par nœud ESP32 (`esp32-01` à `esp32-06`), droits dans `backend/mosquitto/acl` (versionné). Seul `controleur` publie `serre/+/cmd/#` (`camera` : `cmd/led` seulement, pour couper les LED pendant une capture) ; seuls `controleur` et `api` publient `serre/+/decision`, le statut n'étant pas visible de l'ACL : le contrôleur n'exécute une décision `validee` d'une règle que s'il l'a proposée, avec ses propres ordres ; les décisions manuelles et de l'agent naissent `validee` dans l'API. Le compte `ingestion` n'écrit que son statut, ses compteurs et `serre/+/alerte` (contrôleur absent ou muet depuis 2 min, [18 C2](18-ameliorations-logicielles.md)). Chaque nœud n'écrit que les topics de sa zone (`capteur/` ou `etat/`) et son `status`.
  - `python -m tools.mqtt_passwords` écrit `backend/mosquitto/passwd` (empreintes, format de `mosquitto_passwd`) et `credentials.env` (mots de passe en clair, mode 0600), tous deux ignorés par git. Un nouveau passage garde les mots de passe, `--renouveler` les tire à nouveau, `SERREIA_MQTT_<COMPTE>_PASSWORD` en impose un.
  - Serveur : `SERREIA_MOSQUITTO_CONF=mosquitto.conf make stack-up` (sans la variable, `mosquitto.dev.conf` reste anonyme pour le développement). Pi (mosquitto d'apt) : `password_file`, `acl_file` et `allow_anonymous false` dans `/etc/mosquitto/conf.d/serreia.conf`, fichiers copiés dans `/etc/mosquitto/` (propriétaire `mosquitto`, mode 0640).
  - Pont vers le broker du serveur ([01 §1](01-architecture.md#pont-pi--serveur)) : `python -m tools.mqtt_passwords --pont <serveur>[:port] [--pont-tls]` écrit aussi `backend/mosquitto/pont.conf` (mode 0600, ignoré par git) depuis le modèle versionné `edge/mosquitto/pont.conf`, avec le mot de passe du compte `pont` ; à copier dans `/etc/mosquitto/conf.d/` du Pi ([edge/systemd/README.md](../edge/systemd/README.md#pont-vers-le-broker-du-serveur-docs18-m2)). Ce compte relaie `cmd/` vers le serveur, pour l'historique : il ne doit exister que sur le broker du serveur, pas sur celui du Pi. Tout y passe en QoS 1 (`upgrade_outgoing_qos`), mesures comprises : rien n'est perdu pendant une coupure tant que la file n'est pas pleine. `queue_qos0_messages` ne convient pas : mosquitto 2.0.20 bloque une file qui mélange QoS 0 et QoS 1.
  - Services : `credentials.env` copié en `/etc/serreia/mqtt.env` (root, 0600), lu par les unités systemd (`EnvironmentFile`) ; `MqttPublisher` prend `SERREIA_MQTT_<ROLE>_USER` / `_PASSWORD`, sinon `SERREIA_MQTT_USER` / `SERREIA_MQTT_PASSWORD`, sinon se connecte en anonyme. Côté serveur, l'API et l'ingestion lisent ces comptes par `backend/settings.py` (doc 18 A4), et refusent de démarrer sans eux avec `SERREIA_ENV=prod`. `edge/deploy.sh` lit `SERREIA_MQTT_USER` / `SERREIA_MQTT_PASSWORD`. Nœuds : `MQTT_USER` (id du nœud) et `MQTT_PASSWORD` dans `firmware/include/secrets.h`.
  - TLS (facultatif) : `tools/mqtt_certs.sh <nom ou IP du broker>` crée une CA auto-signée et le certificat du serveur dans `backend/mosquitto/certs/` ; décommenter le `listener 8883` de `backend/mosquitto.conf`, et poser `SERREIA_MQTT_CA` (chemin de `ca.crt`) côté clients Python, port 8883. Un certificat sert aux deux brokers : donner le nom ou l'IP du serveur et du Pi. La CA est gardée d'un passage à l'autre, car les nœuds la portent ; `--renouveler` en crée une nouvelle, et il faut alors reflasher tous les nœuds. Garder `ca.key` sur le PC seulement.
  - TLS des nœuds (facultatif) : `MQTT_TLS 1` et `MQTT_PORT 8883` dans `secrets.h`, `mqtt_ca.h` (écrit par `tools/mqtt_certs.sh`) copié dans `firmware/include/`. Le nœud refuse un broker dont le certificat ne vient pas de cette CA ou ne porte pas exactement `MQTT_HOST`. Il ne vérifie pas les dates du certificat (réglage du core Arduino), donc il se connecte même sans heure NTP. Sans TLS, il reste sur 1883 en clair, dans le réseau local. Passage nœud par nœud : [edge/systemd/README.md](../edge/systemd/README.md#tls-des-nœuds-docs18-m2-facultatif).
  - Vérification : `SERREIA_TEST_BROKER=1 pytest tests/test_mqtt_auth.py` lance `eclipse-mosquitto` dans Docker avec cette configuration (client anonyme refusé, `ingestion` et `api` sans effet sur `cmd/`). `make test-broker` y ajoute le pont entre deux brokers (`tests/test_mqtt_pont.py`), en clair et en TLS ; job `broker` de la CI.
- Modèle : HEF copiés dans `edge/models/<version>` avec un lien `current`. Le bundle doit porter `porte.json`, le résultat de la porte anti-régression (§5) calculé **sur le PC** contre le modèle en service, car le Pi n'a ni torch ni le jeu figé.

## 7. Implémentation et test sur PC

Sans Pi ni Hailo, tout tourne sur PC : les modèles passent par **ONNX Runtime** derrière la même interface que HailoRT (`edge/vision/backends.py`), et `--mqtt none` remplace le broker (messages journalisés et archivés).

| Fichier | Rôle |
|---|---|
| `vision/export/to_onnx.py` | ONNX du classifieur + `clf.json` (taille, labels, ordre des sorties) |
| `vision/export/yolo_onnx.py` | ONNX du détecteur (sans NMS) et vérification contre Ultralytics |
| `vision/export/package.py` | bundle `edge/models/<version>/` (`manifest.json`), lien `current`, `--add-hef` |
| `vision/export/calibration.py` | jeu de calibration INT8 (serre d'abord, puis `val`) |
| `vision/export/hailo/` | `compile_clf.py`, `clf.alls`, `compile_yolo.sh` (Docker Hailo AI SW Suite, x86) |
| `vision/export/evaluate_backend.py` | écart ONNX / INT8 (émulateur DFC ou HEF) en exactitude et en ECE, et porte anti-régression (§5) |
| `vision/export/calibrate_bundle.py` | températures réajustées sur les sorties du modèle quantifié (`temperature_hef`) |
| `edge/vision/` | backends ONNX / Hailo, YOLO (letterbox, NMS), classifieur, balance des blancs, pipeline → `VisionResult` |
| `edge/camera_service.py` | planification, `cmd/capture`, LED, inférence, publication, archive (`edge/archive.py`) |
| `edge/controller/vision_alerts.py` | lissage N = 3, fusion humidité, niveaux `info` / `warning` / `critique` ; caméra ne voyant que des espèces hors taxonomie (`--config serre.yaml`, [09 §2](09-modele-gestion-serre.md#2-plante)) : lissage sur `score_anomalie`, plafonné à `warning` |
| `vision/labeling/active_learning.py` | sélection ≤ 50 captures incertaines → tâches Label Studio |
| `edge/systemd/`, `edge/deploy.sh`, `edge/install_release.sh` | services (dont `serreia-api`), watchdog, mise à jour (tag git, ou release : `edge/systemd/release/`) |

Écarts au texte ci-dessus :
- le contrat `Command` n'a pas de couleur : l'éclairage maîtrisé implémente « couper » (LED éteintes, puis état retenu `etat/led` restauré) ; sans état connu, les LED ne sont pas touchées ;
- le niveau « attention » est `warning` dans le contrat ;
- `score_anomalie` = score PatchCore ramené dans [0, 1] par `min(1, s / 2·seuil)` (seuil calibré ↦ 0,5) ; 0 sans banque pour l'espèce.

```bash
uv sync --extra vision --extra detection --extra edge

# 1. Bundle depuis un run (checkpoint rapatrié : make harvest-all) ; YOLO et PatchCore optionnels
python -m vision.export.package --classifier <run_id> --version clf-effb0-v1 \
    [--detector runs/<yolo_run>/best.pt] [--patchcore tomate=runs/patchcore/tomate.pt]

# 2. Service caméra sur PlantDoc test (edge/config.yaml), une capture puis sortie
python -m edge.camera_service --once --mqtt none        # JSON dans le journal, JPEG + JSON dans edge/archive/
python -m edge.camera_service --mqtt none               # en boucle (période de config.yaml)

# 3. Alertes et apprentissage actif sur l'archive produite
python -m edge.controller.vision_alerts --replay edge/archive
python -m vision.labeling.active_learning --archive edge/archive --days 0

# 4. Plus tard : compilation Hailo (vision/export/hailo/README.md), puis sur le Pi --backend hailo
```
