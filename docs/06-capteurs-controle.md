# 06 — Capteurs, électronique et contrôle

> Statut : **implémenté et testé sur PC** (contrôleur, simulateur, contrat MQTT). Firmware **compilé** pour les 6 nœuds (17/12/2026), pas encore flashé. Voir [§6](#6-implémentation-et-test-sur-pc).

## 1. Matériel des nœuds

Matériel choisi par LitWin. Tous les modules (capteurs comme actionneurs) utilisent le même microcontrôleur : un seul firmware de base, une seule carte en stock de rechange.

### 1.1 Microcontrôleur : Seeed Studio XIAO ESP32-C6

Référence : [wiki Seeed — XIAO ESP32C6](https://wiki.seeedstudio.com/xiao_esp32c6_getting_started/).

| Caractéristique | Valeur | Conséquence pour la serre |
|---|---|---|
| Processeur | ESP32-C6, RISC-V 160 MHz + cœur basse consommation 20 MHz | largement suffisant pour lire des capteurs et publier en MQTT |
| Mémoire | 512 Ko SRAM, 4 Mo flash | place pour l'OTA (deux partitions applicatives) |
| Radio | Wi-Fi 6 (2,4 GHz), Bluetooth LE 5, IEEE 802.15.4 (Zigbee, Thread, Matter) | on reste en **Wi-Fi + MQTT** vers mosquitto sur le Pi ; Thread/Zigbee gardés en option |
| Antenne | céramique intégrée (~80 m) ou externe U.FL (GPIO3 à LOW, puis GPIO14 sélectionne l'antenne) | antenne externe si la serre est loin du point d'accès ou derrière une paroi métallique |
| E/S | 11 GPIO (PWM), 7 entrées ADC (dont D0, D1, D2) | peu de broches : **un nœud = un rôle** |
| Bus | 1 I²C (SDA = D4/GPIO22, SCL = D5/GPIO23), 1 UART (TX = D6/GPIO16, RX = D7/GPIO17), 1 SPI, + LP_I²C et LP_UART | tous les capteurs I²C d'un nœud partagent le même bus |
| Alimentation | 5 V USB-C ou batterie Li-ion 3,7 V (chargeur intégré), sortie 3V3 | logique en **3,3 V** : jamais de 5 V sur une broche |
| Consommation | deep sleep ≈ 15 µA, light sleep ≈ 3 mA, modem sleep ≈ 30 mA | un nœud sol sur batterie peut dormir entre deux mesures |
| Format | 21 × 17,8 mm, −40 à 85 °C | tient dans un boîtier étanche de petite taille |

Logiciel : core Arduino `esp32` **≥ 3.0.0** (carte `XIAO_ESP32C6`). Sous PlatformIO, la plateforme officielle `espressif32` n'embarque pas encore le core 3.x : utiliser la plateforme communautaire **pioarduino** avec `board = seeed_xiao_esp32c6`.

### 1.2 Capteurs (BOM)

| Mesure | Capteur | Interface | Statut | Remarques |
|---|---|---|---|---|
| Température / humidité air | Sensirion **SHT41** | I²C (0x44) | acheté | ±0,2 °C, ±1,8 % HR ; abri ventilé contre le soleil direct |
| Pression atmosphérique | Bosch **BMP280** | I²C (0x76 ou 0x77) | acheté | tendance barométrique (arrivée de pluie, coup de froid) ; sa température est perturbée par l'échauffement de la carte, on garde celle du SHT41 |
| Présence / mouvement | Hi-Link **HLK-LD2450** (radar 24 GHz) | UART (256 000 bauds) | acheté | suit jusqu'à 3 cibles (position X/Y, vitesse) ; alimenté en 5 V, sorties en 3,3 V ; voir l'usage en §4 |
| Lumière | **GY-302** (puce BH1750, lux) ; plus tard un capteur PAR | I²C (0x23) | acheté | le lux est mal adapté aux LED horticoles ; le PAR (µmol/m²/s) est préférable |
| Humidité du sol | sondes **capacitives** v1.2 / v2.0 | ADC | acheté | une sonde par emplacement en terre ; étalonnage sec / dans l'eau ; alimentation commutée par un GPIO pour ne l'allumer qu'à la mesure ; jamais résistif (corrosion) |
| CO₂ | Sensirion **SCD41** | I²C (0x62) | prévu | photoacoustique, mesure aussi T/HR |
| pH solution | **Atlas Scientific EZO-pH** + sonde | I²C / UART | prévu (zone hydro) | étalonnage 3 points mensuel |
| EC solution | **Atlas Scientific EZO-EC** + sonde K1.0 | I²C / UART | prévu (zone hydro) | |
| T° dehors (`temperature_ext`) | **DS18B20** étanche, à l'ombre, sous abri | 1-Wire | facultatif | pour l'historique et l'entrée `t_ext` de la prévision ; un second SHT41 sur le même nœud ne convient pas (même adresse 0x44). Contrat, contrôleur et simulateur prêts ; lecture par le firmware à écrire une fois la sonde choisie |
| T° eau | **DS18B20** étanche | 1-Wire | prévu (zone hydro) | compensation de température pour le pH et l'EC |
| Niveau cuve | flotteur ou ultrason **JSN-SR04T** | GPIO | prévu (zone hydro) | sécurité « cuve vide » pour les pompes |

Abri ventilé, boîtiers étanches et supports de sondes à imprimer : [20 §4.D](20-impression-3d-structures.md#d-électronique-et-capteurs).

Les adresses I²C de SHT41, BMP280, SCD41 et BH1750 sont toutes différentes : les quatre capteurs se partagent le bus du nœud air sans multiplexeur.

⚠️ **Isolation galvanique obligatoire** entre les sondes pH et EC plongées dans la même cuve (cartes d'isolation Atlas, ou alimentations isolées). Sans elle, les mesures se perturbent mutuellement.

### 1.3 Répartition des nœuds

| Nœud | Rôle | Matériel | Broches utilisées |
|---|---|---|---|
| `esp32-01` | air de la zone | SHT41, BMP280, GY-302, SCD41 (prévu) + HLK-LD2450 | I²C D4/D5, UART D6/D7 |
| `esp32-02` | sol | sondes capacitives (jusqu'à 6 à 7 par nœud, limite des ADC) | ADC + 1 GPIO d'alimentation des sondes |
| `esp32-03` | solution nutritive (prévu) | EZO-pH, EZO-EC, DS18B20, niveau cuve | I²C, 1-Wire, GPIO |
| `esp32-04` | actionneurs de z1 | relais / MOSFET | 5 sorties (GPIO / PWM) + flotteur D9 |
| `esp32-05` | air de z2 | SHT41, BMP280, GY-302 | I²C D4/D5 |
| `esp32-06` | actionneurs de z2 (hydro) | MOSFET : ventilo, LED, pompe NFT, 3 pompes doseuses | 6 sorties (GPIO / PWM) + flotteur D9 |

Un nœud actionneurs par zone : les deux zones demandent 13 broches et le XIAO en a 11. Détail des broches : [firmware/README](../firmware/README.md#nœuds).

## 2. Actionneurs

| Actionneur | Commande | Remarques |
|---|---|---|
| Pompe nutritive / arrosage | relais ou MOSFET | durée max imposée par le firmware |
| Pompes doseuses pH−, nutriments A/B (`pompe_ph_down`, `pompe_nutri_a`, `pompe_nutri_b`) | MOSFET (péristaltiques 12 V) | dosage par impulsions + temps de mélange |
| Ventilation / extraction | relais ou PWM (ventilos 4 fils) | |
| LED horticoles | driver avec entrée PWM / 0-10 V | photopériode + intensité |
| Brumisateur, chauffage | relais (SSR pour les charges secteur) | ⚠️ **230 V** : boîtier, disjoncteur différentiel, électricien si doute |

Alimentation : séparer la **logique** (5 V / 3,3 V) de la **puissance** (12 / 24 V), avec des masses reliées en étoile ; diodes de roue libre sur les charges inductives.

## 3. Firmware ESP32 — `firmware/` (PlatformIO, Arduino ou ESP-IDF)

Un nœud = un rôle (répartition en [§1.3](#13-répartition-des-nœuds)). Toutes les cartes sont des XIAO ESP32-C6 : PlatformIO avec la plateforme pioarduino, `board = seeed_xiao_esp32c6`.
- lecture des capteurs toutes les 30 s → publication sur `serre/<zone>/capteur/<type>` ;
- radar HLK-LD2450 : lecture continue des trames UART, publication de `presence` (nombre de cibles, 0 à 3) **à chaque changement** d'état, plus un rappel toutes les 30 s ;
- sondes de sol : sonde alimentée seulement pendant la mesure, moyenne de plusieurs lectures ADC, conversion en % avec l'étalonnage sec / eau stocké dans le nœud ;
- validation locale (plage physique → `qualite: erreur`) ;
- abonnement à `serre/<zone>/cmd/#` → exécution → publication de l'état (retain) ;
- **sécurités locales indépendantes du Pi** :
  - toute commande de pompe sans `duree_s`, ou au-delà d'une durée max, est refusée ou coupée (30 min, et 30 s pour les pompes doseuses) ;
  - cuve vide → pompes interdites ;
  - perte MQTT, contrôleur absent (statut `serre/pi-controller/status` pas `online`) ou figé (compteurs `serre/pi-controller/sante` inchangés) pendant plus de 2 min → **mode dégradé** (programme horaire minimal pour l'arrosage et la ventilation ; en NFT, cycles de circulation 15 min / 30 min ; hors gel du chauffage, [18 C4](18-ameliorations-logicielles.md)) ;
- LWT `serre/<noeud>/status = offline` ; watchdog ; mises à jour OTA.

## 4. Stratégie de contrôle — `edge/controller/`

Le « réseau de neurones » de pilotage s'introduit **progressivement**, sans jamais remplacer les sécurités.

Chaque commande émise par le contrôleur est précédée d'une **décision** enregistrée avec ses preuves (classification vision, mesures, règle, consignes) et référencée dans `Command.raison` — voir [10 — Décisions et arbre des actions](10-decisions-tracabilite.md). La configuration de la serre (zones, plantes, recettes, équipements) provient de l'interface ([09 §8](09-modele-gestion-serre.md#8-configuration-exportée-vers-le-contrôleur)).

### Niveau 0 — sécurité (`safety.py`)
Limites dures, toujours actives : T° max et min, durée max des pompes, cuve vide, pH hors [4,5 ; 8], absence de mesure depuis plus de 5 min → alerte.
Présence détectée par le radar → brumisation et traitements suspendus tant que quelqu'un est dans la serre.

### Niveau 1 — règles et régulateurs (`rules.py`)
- température et humidité : hystérésis → ventilation, brumisation, chauffage ;
- pH : dosage par impulsions (dose, attente du mélange, re-mesure), jamais en continu ;
- EC : ajout de nutriments A/B selon la même logique ;
- lumière : photopériode par culture + complément si la lumière naturelle est insuffisante (intégrale lumineuse journalière, DLI) ;
- humidité du sol : arrosage des emplacements en terre sous un seuil par culture, avec une durée max et un délai minimal entre deux arrosages ;
- présence : une présence la nuit ou hors des plages déclarées → **alerte intrusion** (humain ou animal) ; les présences en journée sont journalisées (visites, entretien) ;
- consignes par culture et par stade dans `edge/controller/recettes.yaml` ([09 §6](09-modele-gestion-serre.md#6-recettes-de-culture)), configuration de la serre dans `edge/controller/serre.yaml`.

### Niveau 2 — prévision par réseau de neurones (`forecast.py`)
- modèle **GRU** (puis Temporal Fusion Transformer si les données suffisent), entraîné sur l'historique TimescaleDB ;
- entrées : capteurs (fenêtre de 24 h, dont la tendance de pression du BMP280), état des actionneurs, T° extérieure (sonde `temperature_ext` si elle existe), heure et saison, **sorties vision** (score de santé, surface verte) ;
- sorties : T°, HR, pH et EC à +1 h / +6 h ;
- usage : **anticipation** (ex. HR prévue > 85 % la nuit → ventilation préventive contre le mildiou) et **détection d'anomalie capteur** (écart entre mesure et prévision).
- Pré-requis : plusieurs semaines de données réelles. D'ici là, on entraîne sur le simulateur pour valider la mécanique.

### Niveau 3 — optimisation (plus tard)
- **MPC** s'appuyant sur le modèle appris (minimiser énergie + écart aux consignes) ;
- ou **RL** entraîné dans le simulateur, puis déployé en mode « conseil » avant toute action réelle.

### Indice de risque maladie
`risque = f(heures d'humectation foliaire estimées, T° moyenne, détections vision récentes)`.
Feuilles supposées mouillées au-dessus de `risque.hr_humectation` (90 %), ou du seuil de la zone dans `risque.hr_humectation_zones` une fois calibré sur observations ([09 §5](09-modele-gestion-serre.md#5-consommations)).
On commence avec des règles agronomiques connues, puis on les apprend sur nos données. Les paramètres sont par pathogène et par espèce, avec leur source, dans `edge/controller/pathogenes.yaml` ([22 L5 et L7](22-idees-litterature.md#l5--mildiou--infection-incubation-et-préavis-p0)) :
- **mildiou** : HR > 90 % assez longtemps, à une T° favorable **pendant** l'humectation. Tomate et toute espèce sans source : 10 h à 10–25 °C, pas d'incubation. Concombre : 2 h, 5–30 °C et 40 h·°C, puis incubation (67 h à 20 °C) avec la date attendue des symptômes ;
- **Botrytis** : de nuit, moyennes sur 1 h de 15–22 °C, HR > 90 % et VPD < 0,5 kPa → alerte ; dans les 2 h avant le jour, chauffage et ventilation de 15 min ;
- **oïdium** : pas d'alerte climatique seule, ses seuils servent à la règle vision.

## 5. Simulateur — `sim/`
Permet de développer le logiciel **avant** l'électronique :
- modèle thermique simple de la serre (1er ordre : T° intérieure en fonction de la T° extérieure, du rayonnement, de la ventilation et du chauffage) ;
- dynamique HR, pH et EC simplifiée ; bruit et pannes injectables (capteur figé, valeur aberrante, déconnexion) ;
- publie sur les **mêmes topics MQTT** que les ESP32 et réagit aux commandes, via `common.mqtt` (`sensor_topic`, `encode`, `decode`) ;
- sert aussi d'environnement d'entraînement pour le niveau 3.

## 6. Implémentation et test sur PC

Tout se teste sans électronique : le simulateur publie sur les mêmes topics que les ESP32 et émule leur logique locale. Avec `--mqtt none`, simulateur et contrôleur partagent un bus en mémoire (`edge/publisher.py`, `LoopbackBus`), sans broker.

### Contrat MQTT (`common/mqtt/`)

- Nouveaux types de capteurs : `pression` (hPa), `presence` (nombre de cibles 0–3) et `humidite_sol` (%). Ce dernier porte le champ optionnel `emplacement` de `SensorReading`, une mesure par sonde.
- Nouveaux actionneurs : `pompe_nutri_a`, `pompe_nutri_b` (EC). Ce sont des pompes, donc `duree_s` est obligatoire.
- Topic `serre/<zone>/decision` et schéma `Decision` de [10 §2](10-decisions-tracabilite.md#2-enregistrement-decision) : preuves capteurs, vision, prévision et consignes, `regle` versionnée, `config_version`, `explication`, `statut`, `ordres` structurés et `expire` (décisions proposées). `Command.raison` vaut `"<decision_id> | <texte>"` (`command_raison`, `parse_raison`).
- `ranges.py` : plages physiques et unités par type, la même table que le firmware.

### Contrôleur (`edge/controller/`, `python -m edge.controller`)

| Fichier | Rôle |
|---|---|
| `serre.yaml`, `config.py` | configuration exportée ([09 §8](09-modele-gestion-serre.md#8-configuration-exportée-vers-le-contrôleur)) : zones, emplacements (mode de culture, contenant), plantes, cuves, actionneurs (`duree_max_s`, `impulsion_s`, `melange_s`, `delai_min_s`, `marche_min_s`, `debit_ml_min`), capteurs déclarés, caméras et régions, limites de sécurité ; recettes par chemin ou en ligne. Rechargée à chaud ; une version invalide garde la précédente |
| `coherence.py` | avertissements de configuration ([09 §3](09-modele-gestion-serre.md#mode-de-culture)) : hydro sans pH/EC, pompe doseuse hors hydro, caméra sans régions, espèce hors taxonomie (`Greenhouse.vision_auto` : pas de décision vision automatique) ; pas de cycles `hydro.circulation` en DWC |
| `recettes.yaml`, `recipes.py` | recettes par espèce et stade. Consigne de zone = intersection des plages, à défaut la plante prioritaire ; pH et EC seulement en zone hydro |
| `stages.py` | trace des stades automatiques (`stade: auto`) : règle `recette.stade`, décision et alerte info quand l'âge d'une plante change ses consignes |
| `state.py` | état issu du flux MQTT : mesures, états réels `etat/`, status des nœuds, vision récente, durée HR > seuil, T° moyenne sur 12 h, DLI du jour ; filtre de saut (`securite.saut_max` : une lecture qui saute plus que le plausible en 30 s est écartée des règles jusqu'à ce que la suivante la confirme, [24 P5 L5-a](24-p5-pannes.md)) |
| `safety.py` | niveau 0 : `check()` sur chaque ordre, `watch()` pour les limites dures. Ajout : alerte « capteur figé » (même valeur pendant 30 min ; « saturé », info, si la valeur est une borne de sa plage), alerte « valeur incohérente » sur un saut écarté ; un refus de sécurité reste tracé une fois tant que sa limite dure ([24 P5 L5-a, b, d](24-p5-pannes.md)) |
| `rules.py` | niveau 1 : règles à id stable (`climat.temperature.ventilation`, `ph.dosage`, `sol.arrosage`, `presence.intrusion`…) |
| `risk.py` | indices de risque mildiou et Botrytis, règles `maladie.mildiou.ventilation` (preuves vision si confirmée sur 3 captures, suivi de l'incubation) et `maladie.botrytis.chauffage_ventilation` ; la ventilation mildiou ne tourne jamais avec le chauffage, Botrytis seule chauffe et ventile exprès ([24 P5 L5-c](24-p5-pannes.md)) |
| `pathogenes.yaml`, `pathogenes.py` | paramètres de risque par pathogène et par espèce, avec sources et force |
| `forecast_baselines.py` | persistance et LightGBM face au GRU (`forecast evaluate`), LightGBM utilisable sur le Pi sans torch |
| `vision_rules.py`, `regles.yaml` | règles « classification → action » de [10 §5](10-decisions-tracabilite.md#5-routines-et-actions-exceptionnelles) : confirmation par emplacement, contrôle d'espèce, recaptures, état des plantes, propositions à valider |
| `forecast.py` | niveau 2 : GRU (torch) → ONNX (onnxruntime sur le Pi), ventilation préventive, anomalie capteur (écart à la prévision > 4 σ) |
| `decisions.py`, `service.py` | arbitrage, `Decision` puis `Command`, alertes verrouillées tant que la condition dure, puis info de fin ; cycle de vie de [10 §4](10-decisions-tracabilite.md#4-cycle-de-vie) : décisions `proposee` (expiration), exécution des décisions `validee` reçues sur `serre/+/decision` |
| `edge/systemd/serreia-controller.service` | service du Pi |

Choix d'implémentation :
- **Arbitrage**. Un « off » du niveau sécurité l'emporte toujours ; sinon c'est le « on » de plus haute priorité (sécurité > manuel > exceptionnel > routine). Un ordre identique à l'état réel, ou à une commande non confirmée depuis moins de 2 min, est ignoré : une décision par cycle de régulation, pas par mesure.
- **Arrêt d'un actionneur**. Seule la règle qui a allumé un actionneur peut l'éteindre, et pas avant `marche_min_s` (300 s par défaut, contre les cycles courts). Exception : une ventilation s'arrête tout de suite quand la zone refroidit (sous T min + hystérésis pour `climat.temperature.ventilation`), car l'air d'hiver fait perdre 10 °C en 5 min. Une régulation ne le rallume qu'après `arret_min_s` (300 s).
- **Chauffage borné**. Chaque ordre `on` porte une durée (`duree_max_s`, 2 h) que la règle renouvelle à mi-parcours. Le nœud coupe à l'échéance, même si le contrôleur est mort. Sans T° valide depuis `capteur_muet_s` (5 min), le chauffage est coupé et refusé (`securite.chauffage_sans_sonde`, critique).
- **Chauffage sans effet**. Chauffage en marche depuis `securite.chauffage_effet_s` (15 min), zone à plus de `hysteresis.temperature` sous le min de la recette, et moins de `securite.chauffage_effet_min` (0,5 °C) gagnés sur ces 15 min : alerte `warning` `securite.chauffage_sans_effet` (relais collé, résistance coupée, porte ouverte ou puissance insuffisante). Le chauffage reste demandé. L'effet n'est pas jugé si la ventilation a tourné pendant ces 15 min (HR critique, mildiou) : l'air extérieur suffit à expliquer une zone froide. L'alerte tient jusqu'à ce que la T° revienne au min, même après un redémarrage ([18 S4](18-ameliorations-logicielles.md), scénario `hiver_gel`).
- **Irrigation absente**. Arrosage attendu et pompe jamais vue en marche (`etat/pompe_nutri`) : alerte `securite.irrigation_absente`. Attendu veut dire cycles NFT, ou sol sous le min de la recette, pendant `securite.irrigation_manquee` arrosages (3 × `delai_min_s`), ou sonde de sol muette depuis `securite.irrigation_sonde_h` (12 h : la règle d'arrosage est alors aveugle). `critique` en hydroponie, `warning` en terre. Aucun ordre envoyé. Pas d'attente en DWC ([22 L15](22-idees-litterature.md#l15--leçons-de-lautonomous-greenhouse-challenge-p2)).
- **Limites de T° tenues**. Au-dessus de `securite.t_max` (35 °C), le chauffage est coupé et refusé, avec une alerte critique `securite.t_max` ; sous `securite.t_min` (5 °C), de même pour la ventilation (`securite.t_min`). Une fois ouverte, l'alerte et le refus tiennent jusqu'à ce que la T° soit revenue de `hysteresis.temperature` (1 °C) à l'intérieur de la limite : une alerte par épisode de gel ou de canicule, pas une par passage d'une mesure bruitée sur le seuil ([18 S4](18-ameliorations-logicielles.md), scénarios `hiver_gel` et `canicule`). L'état tenu (`ZoneState.t_limite`) survit à un redémarrage.
- **Chauffage et ventilation d'humidité s'excluent**. La ventilation démarre au-dessus de `min + 2 × hystérésis` et s'arrête sous `min + hystérésis`, ou dès que la zone passe sous le min. Exception : HR au-dessus de `risque.hr_critique` (95 %), où l'air est renouvelé même en chauffant.
- **Épisodes de maladie**. Les conditions mildiou, Botrytis et oïdium ont une hystérésis (mildiou : HR `risque.hr_vision` 85 % / `hr_vision_fin` 80 %). L'alerte se ferme `fin_sans_cause_s` (1 h) après la fin de la cause, et les mêmes captures ne donnent jamais une seconde décision. Les infections en cours (`ZoneState.infections`) survivent à un redémarrage.
- **Décision rattachée**. Si l'actionneur voulu tourne déjà pour une autre règle, la décision le dit (`maintien:ventilo …`) et cette autre règle ne l'arrête pas avant la durée demandée.
- **Erreur isolée**. Une exception dans une règle n'arrête ni les autres zones ni la sécurité de la zone. Au bout de 3 cycles de suite, alerte `controleur.erreur`. Le watchdog systemd n'est plus nourri si toutes les zones échouent.
- **Dosage pH / EC**. Une impulsion, puis une nouvelle impulsion seulement après `melange_s` **et** une mesure postérieure. Sans pompe pH+, un pH bas donne une alerte.
- **Lumière**. LED seulement dans la photopériode. Avec un capteur de lux et une cible DLI, il s'agit d'un complément : DLI mesuré + lumière naturelle actuelle (lux × 0,0185, contribution LED retirée) × durée restante < cible. Chaque décision est maintenue au moins 30 min (bruit, nuages).
- **Ventilation d'humidité**. Elle ne démarre pas si T° < min de la recette, et s'arrête sous min − hystérésis.
- **Refus de sécurité**. Il est tracé une fois (`bloquee_securite` + alerte `warning`), puis plus tant que la cause ne change pas.

### Simulateur (`sim/`, `python -m sim`)

| Fichier | Rôle |
|---|---|
| `weather.py` | météo synthétique : saison, jour, soleil, nuages, pression (fronts) |
| `model.py` | `ZoneModel` du 1er ordre : T°, HR, CO₂, lux, sol par emplacement, pH, EC, T° eau, niveau de cuve, présence. `step()` sert d'API pour le niveau 3. `ZoneModelPhysique` (`--modele physique`, [16 §2](16-test-systeme-simule.md)) : humidité absolue, chaleur latente, retards des actionneurs, évaporation et appoint de la cuve |
| `nodes.py` | nœuds émulés : bruit, `qualite`, présence au changement, nœud actionneurs (refus sans `duree_s`, échéance, flotteur local), caméras (`VisionResult` sans image toutes les 10 min et sur `cmd/capture`) |
| `faults.py` | `fige:z1/temperature@30-90`, `aberrant:z1/humidite@60`, `deconnexion:esp32-02@10-40`, `muet:pi-controller@60-80` (contrôleur figé mais connecté : `online`, ni cycle ni compteurs), `cuve_vide:z2@120`, `valeur:z1/humidite=92@0-240` (valeur forcée), `maladie:z1-A1/tomate/maladie/mildiou@30-180` (classe vue par la caméra), `actionneur_hs:z1/chauffage@60-600` (actionneur en panne : état `on`, sans effet sur la zone) |
| `simulation.py` | disposition de `serre.yaml` (z1 terre : esp32-01, 02 ; z2 hydro : esp32-03, 05 ; actionneurs : esp32-04 pour z1, esp32-06 pour z2) |
| `dataset.py` | historique simulé (pas de 60 s, sans MQTT) pour entraîner le GRU |
| `scenario.py`, `scenarios/` | scénarios scriptés ([16](16-test-systeme-simule.md)) : météo, forçages de l'état d'une zone, pannes, `VisionResult` factices ; `run_fast` les rejoue au plus vite avec le contrôleur |
| `attendus.py`, `figer.py` | vérification d'un scénario contre `<nom>.attendus.yaml` et les invariants de traçabilité ; historique figé (SQLite, JSON de la vue jeu) |
| `campagne.py` | campagne de pannes du protocole P5 ([24](24-protocoles-experimentaux.md)) : pannes tirées au hasard (type, cible, instant, durée), runs de plusieurs jours, rappel et délai de détection par type, fausses alertes, violations de sécurité, verdict (`python -m sim.campagne`, rapport [24-p5](24-p5-pannes.md)) |

### Firmware (`firmware/`)

Un environnement PlatformIO par nœud, plus `native` pour les tests de la logique pure (voir [firmware/README](../firmware/README.md)). La logique de `lib/serre_logic` (trames LD2450, commandes et sécurités pompes, mode dégradé, sondes de sol) est testée avec Unity. La cohérence avec le contrat est vérifiée par `tests/test_firmware_contract.py`.

### Commandes

```bash
uv sync --extra controle

# Simulateur + contrôleur dans un processus, sans broker, 2 h simulées au plus vite
uv run python -m sim --mqtt none --avec-controleur --accel 0 --duree-h 2 --debut 2026-07-15T06:00
uv run python -m sim --mqtt none --avec-controleur --accel 0 --duree-h 3 \
    --panne cuve_vide:z2@30 --panne deconnexion:esp32-02@10-40 --panne fige:z1/temperature@60-100

# Scénario scripté rejoué et vérifié (docs/16), ou figé pour l'UI et l'agent
uv run python -m sim --scenario journee --mqtt none --accel 0
uv run python -m sim --scenario mildiou --figer data/scenarios/mildiou

# Avec mosquitto : simulateur et contrôleur séparés (comme sur le Pi)
uv run python -m sim --accel 60
uv run python -m edge.controller

# Niveau 2 : entraînement (torch, extra vision) puis export ONNX dans edge/models/forecast
uv run python -m edge.controller.forecast train --sim-jours 60      # mécanique seulement
uv run python -m edge.controller.forecast train --donnees historique.parquet
```

Tests : `tests/test_mqtt_contract.py`, `test_recipes.py`, `test_safety.py`, `test_rules.py`, `test_risk.py`, `test_forecast.py` (GRU non entraîné, sans apprentissage), `test_sim.py`, `test_controller.py` (simulateur + contrôleur de bout en bout), `test_firmware_contract.py`.

Reste à faire :
- flasher le firmware (compilation faite) ;
- entraîner le GRU (simulateur, puis plusieurs semaines de données réelles) ;
- T° extérieure : lire la sonde `temperature_ext` dans le firmware (modèle à choisir). Sans elle, l'entrée `t_ext` de la prévision reste vide ;
- construire le niveau 3 (la traçabilité côté serveur est faite : [10 §8](10-decisions-tracabilite.md#8-implémentation-et-test-sur-pc)).
