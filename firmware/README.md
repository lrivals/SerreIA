# Firmware ESP32

Projets PlatformIO des nœuds capteurs et actionneurs (voir [doc 06](../docs/06-capteurs-controle.md)). Toutes les cartes sont des **Seeed XIAO ESP32-C6** : un firmware de base commun, un programme par rôle et un environnement par nœud (`air` et `actionneurs` servent chacun z1 et z2).
Les messages respectent le contrat MQTT de [doc 01](../docs/01-architecture.md#2-contrat-mqtt). La cohérence avec `common/mqtt/` (types de capteurs, plages physiques, actionneurs, formes des topics) est vérifiée côté Python par `tests/test_firmware_contract.py`.

> Statut : **les 6 nœuds compilent** (17/12/2026, PlatformIO 6.2, flash 55 à 58 %, RAM 15 %) et les tests natifs passent. Avec `MQTT_TLS 1` ils compilent aussi (21/12/2026, flash 60 à 63 %). Rien n'est encore flashé ni essayé sur une carte.

## Organisation

| Chemin | Contenu |
|---|---|
| `platformio.ini` | plateforme **pioarduino** `55.03.312-1` (core Arduino 3.x), `board = seeed_xiao_esp32c6`, envs `air`, `sol`, `solution`, `actionneurs`, `air_z2`, `actionneurs_z2`, `native` |
| `include/node_config.h` | brochage et réglages de chaque nœud (sondes, actionneurs, limites, mode dégradé) |
| `include/secrets.example.h` | Wi-Fi, broker, TLS, mot de passe OTA, fuseau : à copier en `secrets.h` (ignoré par git) |
| `include/mqtt_ca.h` | seulement avec `MQTT_TLS 1` : CA du broker, écrite par `tools/mqtt_certs.sh` (ignorée par git) |
| `lib/serre_logic/` | logique pure, sans Arduino : plages → `qualite` (`ranges.h`), trames HLK-LD2450 (`ld2450.h`), commandes et sécurités pompes (`command.h`), programme du mode dégradé (`degraded.h`), conversion des sondes de sol (`soil.h`) |
| `lib/serre_net/` | socle `serre::Node` : Wi-Fi, MQTT avec LWT `serre/<noeud>/status`, NTP (horodatage UTC), OTA, watchdog matériel, `publishReading()` |
| `src/<rôle>/main.cpp` | programme de chaque rôle |
| `test/test_logic/` | tests Unity de `serre_logic` (`pio test -e native`) |

## Nœuds

| Env | Nœud | Matériel | Broches | Publie |
|---|---|---|---|---|
| `air` | `esp32-01` | SHT41 (0x44), BMP280 (0x76), GY-302/BH1750 (0x23), SCD41 (0x62, `HAS_SCD41`), HLK-LD2450 | I²C D4/D5, UART RX D7 / TX D6 (256 000 bauds), radar en 5 V | `temperature`, `humidite`, `pression`, `lux`, `co2` toutes les 30 s ; `presence` à chaque changement + toutes les 30 s |
| `sol` | `esp32-02` | sondes capacitives v1.2 / v2.0 | ADC D0, D1… (`SOIL_PROBES`), alimentation D3 | `humidite_sol` par emplacement (champ `emplacement`) |
| `solution` | `esp32-03` | EZO-pH (0x63), EZO-EC (0x64), DS18B20, flotteur ou JSN-SR04T | I²C, 1-Wire D3, flotteur D8 | `ph`, `ec` (mS/cm), `temp_eau`, `niveau_cuve` (%) |
| `actionneurs` | `esp32-04` (z1) | relais / MOSFET / PWM (`ACTUATOR_PINS`) | ventilo D0 (PWM), chauffage D1, brumisateur D2, LED D3 (PWM), `pompe_nutri` D8 ; flotteur local D9 | `etat/<actionneur>` (retain) |
| `air_z2` | `esp32-05` | SHT41, BMP280, GY-302/BH1750 (ni SCD41 ni radar : `HAS_SCD41=0`, `HAS_LD2450=0`) | I²C D4/D5 | `temperature`, `humidite`, `pression`, `lux` de z2 toutes les 30 s |
| `actionneurs_z2` | `esp32-06` | MOSFET / PWM (`ACTUATOR_PINS`) | ventilo D0 (PWM), `pompe_ph_down` D1, `pompe_nutri_a` D2, LED D3 (PWM), `pompe_nutri` (NFT) D8, `pompe_nutri_b` D10 ; flotteur local D9 | `etat/<actionneur>` de z2 (retain) |

**Un nœud actionneurs par zone** : z1 occupe 6 broches et z2 en demande 7, pour 11 disponibles sur un XIAO. Pour ajouter une zone : un bloc `ACTUATORS_Z3` dans `node_config.h`, un environnement dans `platformio.ini` et les lignes de `serre.yaml`. `tests/test_firmware_contract.py` vérifie que les trois concordent.

Câblage des sorties : résistance de rappel à la masse (10 kΩ) sur chaque grille de MOSFET, car les broches ne sont pas pilotées pendant le démarrage. Rien sur D6 : la ROM y écrit ses messages de démarrage.

Logique en **3,3 V** : jamais de 5 V sur une broche. Le radar est alimenté en 5 V mais ses sorties sont en 3,3 V.

## Sécurités locales (indépendantes du Pi)

- Commande de pompe sans `duree_s`, ou au-delà de `MAX_PUMP_S` (30 min), **refusée**. Les pompes doseuses (pH−, nutriments A/B) ont leur propre maximum, `MAX_DOSE_S` (30 s).
- L'échéance `duree_s` des sorties tout ou rien est coupée par une minuterie du nœud (toutes les 50 ms), même quand une reconnexion MQTT bloque la boucle principale.
- Chauffage : coupé au bout de `MAX_HEAT_S` (2 h) sans nouvel ordre `on`, même si la commande n'a pas de durée.
- Commande périmée : un ordre dont le `ts` a plus de 60 s (`kMaxCommandAgeS`) est **refusé** (journal série « perimee »), pour qu'un ordre resté en file pendant une coupure ne démarre rien des minutes plus tard. Un `off` est toujours appliqué ; sans `ts`, ou tant que l'heure NTP n'est pas valide, la commande n'est pas jugée. Le contrôleur signale un nœud dont l'horloge s'écarte de plus de 30 s de la sienne (docs/18 M3).
- Cuve vide : pompes interdites et coupées. La détection passe par le flotteur câblé sur le nœud actionneurs, et en secours par le dernier `niveau_cuve` reçu.
- Perte MQTT supérieure à 2 min → **mode dégradé**. z1 : arrosage `DEGRADED_WATER_S` aux heures `DEGRADED_WATER_HOURS`. z2 : circulation NFT 15 min toutes les 30 min dès la perte, sans besoin de l'heure, car les racines sèchent vite. Les deux : ventilation 10 min par heure entre 10 h et 18 h, tout le reste (dosage compris) à l'arrêt. Sans heure NTP valide, ni arrosage horaire ni ventilation.
- Démarrage : toutes les sorties à l'arrêt avant toute connexion. Les états réels sont republiés à chaque (re)connexion.
- Watchdog matériel de 30 s sur la boucle principale, LWT `offline` publié par le broker.
- Validation : une valeur hors plage physique est publiée avec `qualite: erreur`. Une lecture échouée n'est pas publiée : le contrôleur signale le capteur muet au bout de 5 min.

Limite connue : PubSubClient publie en QoS 0 (la souscription est en QoS 1). Les états `etat/` sont retenus et republiés à la reconnexion, ce qui compense une perte.

## Mise en route

```bash
pip install platformio                       # ou l'extension VS Code
cp include/secrets.example.h include/secrets.h && $EDITOR include/secrets.h   # OTA_PASSWORD obligatoire
pio test -e native                           # logique pure, sur le PC
pio run -e air -t upload                     # première programmation en USB-C
pio device monitor                           # 115200 bauds
pio run -e air -t upload --upload-port esp32-01.local   # mises à jour suivantes en OTA
```

`OTA_PASSWORD` n'a pas de valeur par défaut : sans lui, ou avec moins de 12 caractères, la compilation échoue.

Pour l'OTA, ajouter `upload_protocol = espota` et `upload_flags = --auth=<OTA_PASSWORD>` à l'environnement, ou passer par l'extension.

## Étalonnage

- **Sondes de sol**, sur le port série du nœud `sol`. Sonde sèche à l'air : `cal sec 0`. Sonde dans l'eau jusqu'au trait : `cal eau 0`. Contrôle : `cal show`. Les valeurs sont gardées en NVS.
- **pH**, étalonnage 3 points mensuel : `ezo ph Cal,mid,7.00`, puis `ezo ph Cal,low,4.00`, puis `ezo ph Cal,high,10.00`.
- **EC** : `ezo ec Cal,dry`, puis `ezo ec Cal,1413` (solution 1 413 µS/cm, sonde K1.0).
- ⚠️ **Isolation galvanique** obligatoire entre les sondes pH et EC plongées dans la même cuve.
