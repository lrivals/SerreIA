# Exploitation du Pi (docs/05 §6)

Première installation, dans l'ordre et avec un contrôle à chaque étape : [docs/25](../../docs/25-mise-en-service.md).

Services systemd, redémarrage automatique (`Restart=always`) et watchdog logiciel
(`WatchdogSec`, notifications `WATCHDOG=1` envoyées par les services) :

| Unité | Rôle |
|---|---|
| `mosquitto` | broker MQTT (paquet Debian) |
| `serreia-camera.service` | `python -m edge.camera_service` |
| `serreia-vision-alerts.service` | `python -m edge.controller.vision_alerts` |
| `serreia-controller.service` | `python -m edge.controller` : sécurité, règles, risque, prévision, décisions ([06 §4](../../docs/06-capteurs-controle.md#4-stratégie-de-contrôle--edgecontroller)) |
| `serreia-api.service` | `python -m backend.api` sur 127.0.0.1:8000 (API, ingestion, interface), là où l'API tourne : voir plus bas |

Installation (une fois, sur le Pi, utilisateur `serre`, dépôt dans `/home/serre/SerreIA`) :

```bash
sudo apt install mosquitto mosquitto-clients hailo-all python3-picamera2
uv venv --system-site-packages        # picamera2 et hailo_platform viennent d'apt
uv sync --extra edge --extra controle
sudo cp edge/systemd/serreia-*.service /etc/systemd/system/
sudo install -D -m 600 backend/mosquitto/credentials.env /etc/serreia/mqtt.env  # broker authentifié (docs/05 §6)
echo 'SERREIA_UPLOAD_TOKEN=…' | sudo tee -a /etc/serreia/mqtt.env  # même valeur que l'API (docs/18 A2)
sudo systemctl daemon-reload
sudo systemctl enable --now mosquitto serreia-camera serreia-vision-alerts serreia-controller
```

Watchdog matériel du Pi 5 (redémarre la carte si le système se fige) :

```bash
# /etc/systemd/system.conf
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
```
puis `sudo systemctl daemon-reexec`.

Journaux : `journalctl -u serreia-camera -f`. Les échecs répétés d'une caméra sont publiés en
alerte `warning` sur `serre/<zone>/alerte` (remontée des erreurs au serveur).

Mise à jour : `edge/deploy.sh [--tag vX] [bundle]` (dernier tag par défaut, uv sync, bascule du modèle,
redémarrage, contrôle de santé, retour arrière automatique). Retour à la main : `edge/deploy.sh --rollback`.

## Pont vers le broker du serveur (docs/18 M2)

Seulement si le serveur a son propre broker (`SERREIA_MOSQUITTO_CONF=mosquitto.conf make
stack-up`) ; sinon l'API et l'ingestion se connectent à celui du Pi. Sur le PC :

```bash
python -m tools.mqtt_passwords --pont <nom ou IP du serveur>   # --pont-tls : port 8883
```

Copier `backend/mosquitto/pont.conf` sur le Pi (il contient un mot de passe), puis sur le Pi :

```bash
sudo install -o root -g mosquitto -m 640 pont.conf /etc/mosquitto/conf.d/serreia-pont.conf
sudo mosquitto_passwd -D /etc/mosquitto/passwd pont   # ce compte n'existe que sur le serveur
# avec --pont-tls : sudo install -m 644 ca.crt /etc/mosquitto/serreia-ca.crt
sudo systemctl restart mosquitto
journalctl -u mosquitto -n 20                         # « Connecting bridge serreia-pont »
```

Le mosquitto du Pi doit garder `persistence true` (réglage de Debian) : la file d'attente
survit alors à un redémarrage.

## TLS des nœuds (docs/18 M2, facultatif)

Chiffre le trafic Wi-Fi des nœuds, mots de passe MQTT compris. Sur le PC :

```bash
tools/mqtt_certs.sh <nom ou IP du serveur> <IP du Pi>   # l'IP du Pi = MQTT_HOST des nœuds
cp backend/mosquitto/certs/mqtt_ca.h firmware/include/
```

Copier `serveur.crt`, `serveur.key` et `ca.crt` sur le Pi (pas `ca.key`), puis sur le Pi :

```bash
sudo install -o root -g mosquitto -m 640 serveur.key /etc/mosquitto/certs/serreia.key
sudo install -m 644 serveur.crt /etc/mosquitto/certs/serreia.crt
sudo install -m 644 ca.crt /etc/mosquitto/serreia-ca.crt
sudo tee /etc/mosquitto/conf.d/serreia-tls.conf <<'FIN'
listener 8883
cafile /etc/mosquitto/serreia-ca.crt
certfile /etc/mosquitto/certs/serreia.crt
keyfile /etc/mosquitto/certs/serreia.key
FIN
sudo systemctl restart mosquitto
mosquitto_sub -h <IP du Pi> -p 8883 --cafile /etc/mosquitto/serreia-ca.crt \
    -u controleur -P … -t 'serre/+/status' -W 5        # vérifie le certificat et le compte
```

Les deux ports restent ouverts pendant le passage. Nœud par nœud : `MQTT_TLS 1` et
`MQTT_PORT 8883` dans `secrets.h`, mise à jour OTA, puis `serre/<nœud>/status` à `online`. Un nœud
qui ne se connecte pas reste joignable en OTA : remettre 1883, ou lire la cause sur le port série.
Une fois tous les nœuds passés, réserver 1883 aux services du Pi : `listener 1883 127.0.0.1` dans
`/etc/mosquitto/conf.d/serreia.conf`. Si l'API et l'ingestion du serveur se connectent
directement au broker du Pi (sans pont), les passer d'abord sur 8883 avec `SERREIA_MQTT_CA`.

## Mise à jour par release (docs/18 O4)

Le Pi installe une version construite par la CI au lieu de faire `git checkout` et `uv sync`
sur place. Les deux modes coexistent : ce sont les surcharges systemd de `edge/systemd/release/`
qui font tourner les services sur la release ; les retirer revient au mode git (`edge/deploy.sh`).

**Publier une version** (sur le PC) :

```bash
# version = "X.Y.Z" dans pyproject.toml, commit sur main (CI verte), puis :
git tag vX.Y.Z && git push origin vX.Y.Z
```

`.github/workflows/release.yml` construit la wheel `serreia-X.Y.Z-py3-none-any.whl` (code et
données lues à l'exécution), `serreia-front-X.Y.Z.tar.gz` (le front construit, sous `dist/`) et
`SHA256SUMS`, puis crée la release GitHub `vX.Y.Z`. Un tag différent de la version de
`pyproject.toml` est refusé. Lancé à la main (onglet Actions), le workflow construit seulement,
sans rien publier. En local, `make artefacts` produit les mêmes fichiers dans `dist/`.

**Mise en place** (une fois, sur le Pi) :

```bash
sudo install -d -o serre -g serre /opt/serreia
# Fichiers de la serre, hors des versions ($SERREIA_ROOT, common/paths.py) :
mkdir -p /opt/serreia/site/edge /opt/serreia/site/data
cp ~/SerreIA/edge/config.yaml /opt/serreia/site/edge/
install -D ~/SerreIA/edge/controller/serre.yaml /opt/serreia/site/edge/controller/serre.yaml
cp -a ~/SerreIA/edge/models /opt/serreia/site/edge/          # bundles et lien current
cp -a ~/SerreIA/data/controleur /opt/serreia/site/data/ 2>/dev/null || true  # état du contrôleur
~/SerreIA/edge/install_release.sh vX.Y.Z                       # 1re installation
for u in controller camera vision-alerts; do
    sudo install -D -m 644 ~/SerreIA/edge/systemd/release/serreia-$u.conf \
        /etc/systemd/system/serreia-$u.service.d/release.conf
done
sudo systemctl daemon-reload && sudo systemctl restart serreia-controller serreia-camera serreia-vision-alerts
```

`serre.yaml` et `config.yaml` absents du site y sont copiés depuis la release (exemples à
adapter) ; ceux présents ne sont jamais remplacés. `regles.yaml` et `recettes.yaml` viennent de
la release, sauf si le site en a sa propre copie. La cible de `make config-export` devient
`PI_CONFIG=serre@serre.local:/opt/serreia/site/edge/controller/serre.yaml`.

**Mettre à jour, revenir en arrière** :

```bash
bash /opt/serreia/current/lib/python3*/site-packages/edge/install_release.sh vX.Y.Z  # ou ~/SerreIA/edge/…
edge/install_release.sh vX.Y.Z --depuis /tmp/dist   # fichiers copiés à la main (make artefacts)
edge/install_release.sh --rollback                  # version d'avant
edge/install_release.sh --etat
```

Le script télécharge les trois fichiers de la release (dépôt public), refuse la version si une
somme est fausse ou absente, ou si le tarball du front sort de `dist/`, installe un venv neuf
dans `/opt/serreia/releases/<version>` (`uv`, `--system-site-packages` sur `/usr/bin/python3`
pour picamera2 et hailo, extras `edge,controle`), bascule le lien `current` de façon atomique,
redémarre les services, puis attend qu'ils soient actifs et stables, que le contrôleur soit
`online` sur MQTT s'il est déployé, et que l'API réponde sur `GET /healthz` si elle l'est (même
contrôle que `edge/deploy.sh`) ; sinon `current` revient sur la version d'avant. Les unités se
choisissent par `SERREIA_DEPLOY_SERVICES` (les trois du Pi par défaut), l'URL par
`SERREIA_HEALTHZ_URL` (`http://127.0.0.1:8000/healthz`, 10 essais à 3 s). Les trois versions les plus récentes
restent sur le disque (`SERREIA_GARDER`), dont `precedent` pour `--rollback`. Racines et URL
se changent par `SERREIA_PREFIX`, `SERREIA_ROOT` et `SERREIA_RELEASES_URL` (tests :
`tests/test_release.py`).

**API en service systemd** (`serreia-api.service`, sur le Pi ou un serveur ; adapter `User` et
les chemins) : secrets dans `/etc/serreia/api.env` (`SERREIA_DB`, `SERREIA_UI_PASSWORD`,
`SERREIA_UPLOAD_TOKEN`, clé de l'agent ; `SERREIA_ENV=prod` refuse de démarrer sans eux), écoute
sur 127.0.0.1:8000 derrière le proxy HTTPS. Mise à jour en mode release :

```bash
sudo install -D -m 600 /dev/null /etc/serreia/api.env   # puis le remplir
sudo cp edge/systemd/serreia-api.service /etc/systemd/system/
sudo install -D -m 644 edge/systemd/release/serreia-api.conf \
    /etc/systemd/system/serreia-api.service.d/release.conf
sudo systemctl daemon-reload && sudo systemctl enable --now serreia-api
SERREIA_DEPLOY_SERVICES=serreia-api SERREIA_EXTRAS=backend,controle \
    edge/install_release.sh vX.Y.Z                      # serveur : API seule, contrôlée sur /healthz
```

Sur un Pi qui fait aussi tourner l'API : `SERREIA_DEPLOY_SERVICES="serreia-controller
serreia-camera serreia-vision-alerts serreia-api"` et `SERREIA_EXTRAS=edge,controle,backend`.

Les bundles de modèle ne sont pas dans la release : en mode release, `edge/deploy.sh` ne
s'applique plus, et un bundle se copie à la main dans `/opt/serreia/site/edge/models/<version>`
(porte anti-régression vérifiée sur le PC, docs/05 §5) avant de basculer `current`, puis de
redémarrer `serreia-camera`.
