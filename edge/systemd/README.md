# Exploitation du Pi (docs/05 §6)

Services systemd, redémarrage automatique (`Restart=always`) et watchdog logiciel
(`WatchdogSec`, notifications `WATCHDOG=1` envoyées par les services) :

| Unité | Rôle |
|---|---|
| `mosquitto` | broker MQTT (paquet Debian) |
| `serreia-camera.service` | `python -m edge.camera_service` |
| `serreia-vision-alerts.service` | `python -m edge.controller.vision_alerts` |
| `serreia-controller.service` | `python -m edge.controller` : sécurité, règles, risque, prévision, décisions ([06 §4](../../docs/06-capteurs-controle.md#4-stratégie-de-contrôle--edgecontroller)) |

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
