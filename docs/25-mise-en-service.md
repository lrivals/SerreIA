# 25 — Mise en service : le jour du matériel

Les gestes dans l'ordre, chacun avec un contrôle. Ne pas passer au suivant tant que le contrôle
n'est pas bon. Commencer par z1 et par un seul nœud ; le 230 V vient en dernier.

> **Déjà répété sans matériel (30/12/2026)**, dans un conteneur Debian Trixie avec les vrais
> artefacts, un vrai mosquitto à mots de passe et le vrai contrôleur : installation, mise à jour,
> version cassée annulée seule, `--rollback`. systemd était simulé. Les paquets existent pour le
> processeur du Pi (ARM, Python 3.13). **Jamais essayé** : Pi, Hailo, caméra, cartes ESP32.

## 1. Sur le PC, avant

| Geste | Contrôle |
|---|---|
| `python -m tools.mqtt_passwords` | `backend/mosquitto/passwd` et `credentials.env` existent (ne jamais les committer) |
| `cd firmware && pio test -e native && pio run` | les 6 nœuds compilent |
| `cd frontend && npm ci && npm run build`, puis `make artefacts` | `dist/` contient la wheel, le front et `SHA256SUMS` |
| Adapter `edge/controller/serre.yaml` : retirer les capteurs et actionneurs qui ne sont pas là | sinon une alerte « jamais reçu » par capteur absent |

## 2. Le Pi

Carte ou SSD : **Raspberry Pi OS 64 bits Trixie**. Pas Bookworm : son Python 3.11 fait échouer
l'installation. Utilisateur `serre`, SSH activé, adresse IP fixe.

```bash
python3 --version                                   # 3.12 ou plus
sudo apt update && sudo apt install git mosquitto mosquitto-clients python3-picamera2
curl -LsSf https://astral.sh/uv/install.sh | sh     # puis rouvrir la session
git clone https://github.com/lrivals/SerreIA.git ~/SerreIA
```

## 3. Le broker

Depuis le PC : `scp backend/mosquitto/{passwd,acl,credentials.env} serre@<IP du Pi>:/tmp/`. Sur le Pi :

```bash
sudo install -o mosquitto -g mosquitto -m 640 /tmp/passwd /tmp/acl /etc/mosquitto/
sudo install -D -m 600 /tmp/credentials.env /etc/serreia/mqtt.env
sudo tee /etc/mosquitto/conf.d/serreia.conf <<'FIN'
listener 1883
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/acl
FIN
rm /tmp/passwd /tmp/acl /tmp/credentials.env
sudo systemctl enable mosquitto && sudo systemctl restart mosquitto
```

**Contrôle** : `systemctl is-active mosquitto` répond `active`, et `mosquitto_sub -h localhost -t test -W 2`
est refusé (« not authorised »).

## 4. La première version

Les unités et leurs surcharges d'abord, l'installation ensuite : elle redémarre les services.
Contrôleur seul pour commencer, car la caméra ne démarre pas sans modèle.

```bash
cd ~/SerreIA
sudo install -d -o serre -g serre /opt/serreia
for u in controller camera vision-alerts; do
    sudo cp edge/systemd/serreia-$u.service /etc/systemd/system/
    sudo install -D -m 644 edge/systemd/release/serreia-$u.conf \
        /etc/systemd/system/serreia-$u.service.d/release.conf
done
sudo systemctl daemon-reload

# Le script lit le statut du contrôleur : sans ce compte, il croit à un échec.
export SERREIA_MQTT_USER=controleur
export SERREIA_MQTT_PASSWORD=$(sudo sed -n 's/^SERREIA_MQTT_CONTROLEUR_PASSWORD=//p' /etc/serreia/mqtt.env)
export SERREIA_DEPLOY_SERVICES=serreia-controller
edge/install_release.sh v0.1.0 --depuis /tmp/dist   # dist/ copié du PC (scp -r) ; ou une release publiée
sudo systemctl enable serreia-controller
```

Puis copier le `serre.yaml` adapté dans `/opt/serreia/site/edge/controller/` et redémarrer
`serreia-controller`.

**Contrôle** : le script finit par « en service : 0.1.0 », et
`mosquitto_sub -h localhost -u $SERREIA_MQTT_USER -P $SERREIA_MQTT_PASSWORD -t serre/pi-controller/status -C 1`
répond `online`. En cas d'échec : `journalctl -u serreia-controller -n 50`, corriger, relancer la
même commande.

## 5. Les nœuds, un par un

Ordre conseillé : `air` (aucun danger), `sol`, puis `actionneurs`. Pour chacun, dans
`firmware/include/secrets.h` : Wi-Fi, `MQTT_HOST` (IP du Pi), `OTA_PASSWORD`, `MQTT_USER` (l'id du
nœud, par exemple `esp32-01`) et `MQTT_PASSWORD` (sa ligne dans `credentials.env`). `MQTT_USER`
change à chaque nœud.

```bash
cd firmware && pio run -e air -t upload && pio device monitor
```

**Contrôle**, sur le Pi, avec le compte du contrôleur :
`mosquitto_sub -h localhost -u … -P … -t 'serre/esp32-01/status' -t 'serre/z1/capteur/#' -v`
montre `online`, puis une mesure de chaque capteur toutes les 30 s, sans `"qualite":"erreur"`.

- **Sol** : étalonner chaque sonde sur le port série, sèche (`cal sec 0`), dans l'eau
  (`cal eau 0`), puis `cal show`. Contrôle : près de 0 % à l'air, près de 100 % dans l'eau.
- **CO₂** : dehors ou fenêtre ouverte, une valeur vers 400 à 450 ppm.

## 6. Les actionneurs

**12 V seulement, pompe dans un seau, chauffage débranché.** Contrôler avant de brancher :

| Essai | Attendu |
|---|---|
| Démarrer le nœud | toutes les sorties à l'arrêt, `serre/z1/etat/#` publié |
| Mettre le flotteur en position « cuve vide » pendant que la pompe tourne | la pompe s'arrête aussitôt |
| Couper le contrôleur plus de 2 min (`sudo systemctl stop serreia-controller`) | mode dégradé annoncé sur le port série ; tout redevient normal au redémarrage |
| Débrancher un capteur d'air 5 min | alerte « capteur … muet » |

Le chauffage et tout le 230 V viennent après ces quatre essais, avec différentiel et boîtier
fermé ([23](23-audit-materiel.md)).

## 7. Caméra et modèle

1. Sur le PC, faire le bundle ([05 §7](05-edge-deploiement.md#7-implémentation-et-test-sur-pc)). Commencer en `backend: onnx`, sans Hailo.
2. Le copier dans `/opt/serreia/site/edge/models/<version>`, puis `ln -sfn <version> /opt/serreia/site/edge/models/current`.
3. Dans `/opt/serreia/site/edge/config.yaml` : `source: csi:0`, et `hailo` seulement plus tard.
4. `sudo systemctl enable --now serreia-camera serreia-vision-alerts`. Aux mises à jour suivantes,
   ne plus définir `SERREIA_DEPLOY_SERVICES` : les trois services sont alors contrôlés.

**Contrôle** : un message sur `serre/z1/vision/#` dans les 10 min, et une image dans l'archive.

Hailo ensuite : `sudo apt install dkms hailo-all`, redémarrer, `hailortcli fw-control identify`
trouve la carte ; compiler sur PC ([export Hailo](../vision/export/hailo/README.md)), et passer à
`backend: hailo`.

## 8. Laisser tourner

48 h sans rien toucher, puis lire les alertes. Ensuite 7 jours sans intervention, l'objectif de
la [feuille de route](07-roadmap.md). Garder les mesures : elles servent à recaler le simulateur
et à entraîner la prévision ([24](24-protocoles-experimentaux.md)).
