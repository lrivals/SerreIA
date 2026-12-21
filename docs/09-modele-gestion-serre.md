# 09 — Modèle de gestion de serre

Ce document décrit la **serre physique** telle que le logiciel la connaît : zones, emplacements, plantes, contenants, mode de culture, capteurs, actionneurs, caméras, recettes et consommations.
C'est la référence commune au contrôleur ([06](06-capteurs-controle.md)), au journal de décisions ([10](10-decisions-tracabilite.md)), à l'agent ([11](11-agent-decision.md)) et à l'interface ([12](12-interface-utilisateur.md)).

> Statut : **modèle implémenté hors UI** : tables, seed depuis `serre.yaml` (zones, emplacements, contenants, plantes, cuves, capteurs, actionneurs, caméras et régions), contrôles de cohérence (§2, §3), ingestion MQTT et consommation avec intrants (§5, §7), export versionné de la configuration vers le Pi (§8). Le constructeur de serre (UI, API) est fait ([12](12-interface-utilisateur.md), G2) ; schéma versionné par Alembic (§7).

## 1. Hiérarchie

```
Serre ─┬─ Zone z1 ─┬─ Emplacement A1 ── Plante (tomate « Cœur de bœuf », floraison)
       │           ├─ Emplacement A2 ── Plante (fraisier, croissance)
       │           ├─ Emplacement B1 ── (vide)
       │           ├─ Capteurs  : SHT41, BMP280, GY-302, SCD41, LD2450   (air de la zone)
       │           ├─ Sondes sol : capacitives sur A1, A2        (une par emplacement en terre)
       │           ├─ Actionneurs : ventilo, led, brumisateur, chauffage
       │           └─ Caméras : cam-z1-a (voit A1, A2, B1)
       └─ Zone z2 (hydroponie NFT) ─┬─ Emplacements G1…G12
                                    ├─ Cuve ── capteurs pH, EC, temp_eau, niveau_cuve
                                    └─ Actionneurs : pompe_nutri, pompe_ph_down, led
```

| Entité | Rôle | Identifiant |
|---|---|---|
| **Serre** | conteneur racine (nom, localisation pour la météo, fuseau horaire) | `serre_id` |
| **Zone** | volume d'air ou circuit d'eau commun ; **unité de contrôle** et segment `<zone>` des topics MQTT | `z1`, `z2`… (regex `^z\d+$` de `common/mqtt/topics.py`) |
| **Emplacement** | position physique d'une plante dans la zone : grille `(rangée, colonne)` ou étagère/niveau | `z1-A1` (zone + code) |
| **Plante** | individu cultivé, rattaché à un emplacement à un instant donné | `plante_id` (UUID) |
| **Cuve** (optionnelle) | réservoir de solution nutritive partagé par une ou plusieurs zones hydro | `cuve_id` |

Règles :
- une zone = un ensemble d'actionneurs qui agissent ensemble (une ventilation, une rampe LED) ; si deux parties de la serre ont des besoins différents, ce sont deux zones ;
- un emplacement accueille **au plus une plante active** ; l'historique (plantes précédentes, rotations) est conservé ;
- déplacer une plante = clôturer son affectation à l'ancien emplacement et en ouvrir une nouvelle (les décisions passées restent liées à l'ancien emplacement).

## 2. Plante

| Champ | Type | Exemple | Remarque |
|---|---|---|---|
| `espece` | clé de `vision/datasets/taxonomy.yaml` | `tomate` | permet de comparer la classification vision à l'espèce déclarée |
| `variete` | texte libre | `Cœur de bœuf` | |
| `date_semis`, `date_plantation` | date | | |
| `stade` | `semis \| croissance \| floraison \| fructification \| recolte` | `floraison` | choisit la ligne de **recette** (§6) |
| `recette_id` | référence | `tomate-standard` | par défaut la recette de l'espèce |
| `emplacement_id` | référence | `z1-A1` | affectation courante |
| `etat_sante` | `sain \| a_surveiller \| malade \| isolee \| retiree` | | mis à jour par les décisions ([10](10-decisions-tracabilite.md)) ou à la main |
| `notes`, `photos` | | | photos manuelles en plus des captures caméra |

Espèces actuellement reconnues par le classifieur : `anacardier, cerisier, courge, fraisier, framboisier, mais, manioc, myrtillier, oranger, pecher, poivron, pomme_de_terre, pommier, soja, tomate, vigne`.
Une plante d'une espèce **hors taxonomie** (salade, basilic… avant l'ajout de nos propres images) est acceptée : ses classifications vision sont alors affichées mais **ne déclenchent aucune décision automatique** (seul `score_anomalie` est exploité, en alerte simple).

Implémentation : `Greenhouse.vision_auto(camera)` (`edge/controller/config.py`) est faux pour une caméra déclarée dont toutes les plantes visibles sont hors taxonomie (`vision/datasets/taxonomy.yaml`). Ses résultats ne comptent pas dans la confirmation vision de la règle mildiou (`risk.confirmed`), et `vision_alerts` les lisse sur `score_anomalie` au lieu de la santé du classifieur, sans jamais dépasser le niveau `warning`. Une caméra non déclarée garde le comportement par défaut.

## 3. Contenant et mode de culture

Contenants et supports imprimables (tours, embouts NFT, couvercles DWC et de cuve) : [20 §4.A](20-impression-3d-structures.md#a-hydroponie).

### Pot / contenant
| Champ | Exemple |
|---|---|
| `type` | `pot`, `jardiniere`, `sac_de_culture`, `godet`, `canal_NFT`, `bac_DWC`, `pleine_terre` |
| `volume_l` | `11` |
| `materiau` | `plastique`, `terre_cuite`, `geotextile` |
| `drainage` | booléen |

### Mode de culture
Il est porté par l'**emplacement** (une zone peut mélanger terre et substrat, mais une zone hydro partage sa cuve).

| `mode_culture` | Substrat | Mesures pertinentes | Actionneurs typiques |
|---|---|---|---|
| `terre` | terreau, pleine terre | humidité substrat (capacitif), T°/HR air | `pompe_nutri` (arrosage goutte-à-goutte) |
| `substrat` | coco, laine de roche, perlite | humidité substrat, EC du drainage (option) | arrosage fertirrigué |
| `hydro_nft` | aucun (film nutritif) | pH, EC, `temp_eau`, `niveau_cuve` | `pompe_nutri` (continue ou cyclique), `pompe_ph_down` |
| `hydro_dwc` | aucun (racines immergées) | pH, EC, `temp_eau`, `niveau_cuve`, O₂ dissous (option) | bulleur, `pompe_ph_down` |
| `ebb_flow` | billes d'argile | pH, EC, `niveau_cuve` | `pompe_nutri` (cycles marée) |
| `aeroponie` | aucun | pH, EC, pression | pompe haute pression (cycles courts) |

Le mode de culture sert à :
- **filtrer** dans l'interface les capteurs et actionneurs proposés pour un emplacement ;
- **choisir les règles** actives du contrôleur (pas de dosage pH sur un emplacement en terre, pas d'arrosage cyclique sur du DWC) ;
- **contrôler la cohérence** : un emplacement `hydro_*` sans capteur pH/EC dans sa cuve déclenche un avertissement de configuration.

Implémentation : `edge/controller/coherence.py` produit des **avertissements** (la configuration reste chargée), journalisés au chargement par le contrôleur, le seed et l'export (`Greenhouse.warnings`) : emplacement hydro sans `ph`/`ec` déclaré dans sa zone ou sa cuve, pompe doseuse dans une zone sans emplacement hydro, caméra qui voit plusieurs emplacements sans région, espèce hors taxonomie. Côté règles, `hydro.circulation` ne tourne pas sur une zone dont les emplacements hydro sont tous en `hydro_dwc`, et `sol.arrosage` ne concerne que les zones sans emplacement hydro (la `pompe_nutri` d'une zone hydro est celle de la solution). Les erreurs bloquantes (emplacement d'une autre zone dans une caméra ou un capteur, région hors de [0, 1], cuve inconnue, deux capteurs sur le même canal) sont refusées par `SerreCfg`.

> Les sondes capacitives d'humidité du sol publient `humidite_sol` avec le champ `emplacement` (une mesure par sonde) ; `pression` et `presence` sont aussi dans le contrat ([06 §6](06-capteurs-controle.md#6-implémentation-et-test-sur-pc)).

## 4. Équipements

### Capteur
| Champ | Exemple | Remarque |
|---|---|---|
| `id` | `sht41-z1` | |
| `modele` | `SHT41`, `BMP280`, `GY-302`, `HLK-LD2450`, `capacitif-sol`, `SCD41`, `EZO-pH`, `EZO-EC`, `DS18B20`, `JSN-SR04T` | BOM de [06 §1.2](06-capteurs-controle.md#12-capteurs-bom) |
| `mesures` | liste de `SensorType` (`temperature`, `humidite`…) | un SHT41 publie `temperature`, `humidite` ; un SCD41 publie `co2`, `temperature`, `humidite` (deux mesures du même type sur un même nœud partagent un canal : n'en déclarer qu'une) |
| `noeud` | `esp32-01` | champ `noeud` du message `SensorReading` |
| `zone`, `cuve` | `z1`, `true` | `cuve: true` : le capteur mesure la cuve de sa zone |
| `emplacement` | `z1-A1` | sonde de sol : champ `emplacement` de ses mesures |
| `emplacements_couverts` | `[z1-A1, z1-A2]` ou `*` (toute la zone, par défaut) | sert à rattacher une mesure à une plante |
| `etalonnage` | date, méthode, coefficients | rappel dans l'UI (pH : mensuel) |
| `plage` | min / max | cohérent avec la validation `qualite` du firmware |

En base, un capteur déclaré donne une ligne `capteur` **par canal** `<noeud>-<mesure>[-<emplacement>]` (l'id que l'ingestion reconnaît), regroupées par `materiel` (l'`id` déclaré), et une ligne `capteur_emplacement` par emplacement couvert.

### Actionneur
| Champ | Exemple | Remarque |
|---|---|---|
| `id` / `type` | `led-z1` / `Actuator.LED` | type ∈ `Actuator` de `common/mqtt/topics.py` |
| `noeud`, `zone` | `esp32-04`, `z1` | |
| `puissance_w` | `240` | puissance nominale à 100 % ; base du calcul d'énergie |
| `debit_l_h` | `120` | pompes uniquement |
| `ppfd_max` | `450` µmol/m²/s au niveau de la canopée | LED uniquement ; base de l'estimation DLI |
| `duree_max_s` | `60` | pompes ; doit être ≤ la limite firmware |
| `commande` | `on_off \| pwm` | |

### Caméra
| Champ | Exemple |
|---|---|
| `id` | `cam-z1-a` (segment `<camera_id>` du topic vision) |
| `zone` | `z1` |
| `emplacements_visibles` | `[z1-A1, z1-A2, z1-B1]` |
| `regions` | bbox normalisée `[x, y, w, h]` par emplacement dans l'image (polygone : plus tard) |

Les `regions` permettent de rattacher un résultat vision à un emplacement :
- **phase 1** (classifieur, `bbox: null`) : on classe une tuile par emplacement, découpée selon `regions` → un `VisionResult` par tuile ;
- **phase 2** (YOLO) : le centre de chaque `bbox` détectée est affecté à la région qui le contient.

Si aucune région ne convient (image entière, centre hors des régions), le résultat va au seul emplacement visible, s'il n'y en a qu'un ; sinon il reste sans emplacement. Le découpage en tuiles sur le Pi utilise encore les ROI en pixels de `edge/config.yaml` (`plantes[].roi`) ; ces ROI seront générées à partir des `regions` avec l'export G2.

## 5. Consommations

Aucune mesure électrique dédiée n'est prévue au départ : la consommation est **estimée** à partir des états d'actionneurs (`serre/<zone>/etat/<actionneur>`, retain) et des caractéristiques déclarées. Un wattmètre (ex. prise Shelly, PZEM-004T) pourra ensuite remplacer l'estimation.

| Grandeur | Calcul | Granularité |
|---|---|---|
| **Énergie** (kWh) | Σ `puissance_w` × facteur d'état (`on` = 1, `pwm` = `valeur`/100, `off` = 0) × durée de l'état | actionneur, zone, jour |
| **Eau** (L) | Σ `debit_l_h` × durée `on` des pompes ; recoupé avec la variation de `niveau_cuve` | pompe, cuve, jour |
| **Lumière** (DLI, mol/m²/j) | lumière artificielle : `ppfd_max` × `valeur`/100 × durée ; lumière naturelle : lux × 0,0185 (facteur indicatif lumière du jour, à remplacer par un capteur PAR) | zone, jour |
| **Intrants** (mL) | `debit_ml_min` × durée `on` de `pompe_ph_down`, `pompe_nutri_a`, `pompe_nutri_b` (= volume par impulsion × nombre d'impulsions) | pompe, zone (cuve), jour |
| **Coût** (€) | kWh × tarif déclaré dans la serre (option heures pleines / creuses) | serre, mois |

Implémentation (`backend/consumption.py`, table `consommation_jour` par actionneur et `lumiere_jour` par zone, jours **locaux** du fuseau de la serre) :
- un état est supposé tenir jusqu'au suivant (topic `etat/` en retain) ; avant le premier état reçu, rien n'est compté ; la journée en cours est comptée jusqu'à l'instant du calcul ;
- `puissance_w`, `debit_l_h`, `ppfd_max` viennent de `serre.yaml` (actionneurs) et `tarif_kwh` de la serre ;
- le lux mesuré **inclut** déjà les LED : `dli_total` = intégrale de `lux × lux_vers_ppfd` (trapèzes, trous > 15 min ignorés, champ `couverture` = part de la journée couverte), `dli_led` = estimation à partir des états LED, `dli_naturel` = différence ;
- eau recirculée : une pompe `recirculation: true` (NFT) déplace l'eau de la cuve sans en consommer. Son volume va dans `litres_circules`, jamais dans `litres` (eau apportée aux plantes). Les appoints de cuve ne sont pas mesurés ;
- intrants (mL) : `debit_ml_min` des pompes doseuses (pompe péristaltique, à mesurer une fois au verre doseur), colonne `ml` ; ils ne comptent pas dans les `litres` d'eau.

**Récoltes et indicateurs par kg** ([22 L15](22-idees-litterature.md#l15--leçons-de-lautonomous-greenhouse-challenge-p2)) : table `recolte` (jour local, plante, masse en g, notes), saisie dans la page Consommation. La zone et l'emplacement sont ceux de la plante ce jour-là, gardés si elle est déplacée ensuite. `recolte` dans `GET /api/consommation` donne la masse de la période et la consommation de la même période par kg : kWh, MJ, L d'eau, mL d'intrants, €. L'indicateur n'a de sens que sur une période qui couvre la culture (`trimestre`, 90 jours) : sur une semaine, il oublie la consommation des semaines d'avant. Les intrants sont en mL de solution mère, pas en grammes de nutriments.

**Humectation des feuilles** ([22 L6](22-idees-litterature.md#l6--seuil-dhumectation-calibré-sur-le-site-p1)) : table `humectation` (zone, `mouillee` ou `seche`, instant vu, notes), saisie dans la carte « Humectation des feuilles » du tableau de bord d'une zone. Noter `mouillee` quand les gouttelettes apparaissent et `seche` quand au moins 80 % de la canopée est sèche. Un couple forme un épisode (48 h au plus). À partir de 5 épisodes couverts à 90 % par la mesure d'HR, `backend/humectation.py` compare pour chaque seuil de 80 à 95 % la durée estimée à la durée vue, et propose le seuil d'erreur moyenne minimale. « Appliquer » l'écrit dans `risque.hr_humectation_zones` des paramètres de la serre, transmis au contrôleur à la prochaine publication (§8). En ligne de commande, sans rien écrire : `python -m tools.calibrer_humectation --zone z1`.

**Étalonnage d'une sonde de sol** ([22 L10](22-idees-litterature.md#l10--irrigation-en-tension-ou-en-fraction-deau-disponible-p1)). Le % d'une sonde capacitive dépend de la sonde et du substrat. Sans étalonnage, l'arrosage part sous le min `humidite_sol` de la recette, pour une durée fixe. Avec un bloc `eau_sol` dans `serre.yaml` (ou dans les paramètres de la serre en base), il part quand plus de `eau_consommee_max` (0,3) de l'eau facilement disponible est consommée, et la durée est calculée : eau manquante × volume du contenant / (1 − `drainage`), où `drainage` (0,2) est la part de l'eau apportée qui s'écoule. Elle est donnée au débit du goutteur de l'emplacement (`debit_l_h`) ou, s'il n'est pas mesuré, au débit de la pompe partagé entre les emplacements de la zone, et plafonnée par `duree_max_s` :

```yaml
eau_sol:
  z1-A1: {points: [[20, 0.20], [40, 0.30], [80, 0.50]], capacite: 0.45, teneur_10kpa: 0.25, debit_l_h: 30}
```

Procédure par pesée, plante en place ou pot témoin du même substrat (les valeurs ci-dessus sont un exemple, pas une mesure) :
1. Peser le pot rempli de substrat **sec** (étuve ou séchage long), noter son volume de substrat V en litres.
2. Arroser à saturation, laisser drainer 1 à 2 h, peser : teneur = (masse − masse sèche) / V (1 kg d'eau = 1 L). C'est `capacite`. Noter le % de la sonde au même moment.
3. Laisser sécher en notant deux ou trois fois la masse et le %, jusque sous `teneur_10kpa`. Cette teneur à −10 kPa se lit sur la fiche du substrat ou au tensiomètre.
4. Reporter les couples (% sonde, teneur) dans `points`, du plus sec au plus humide. La courbe doit couvrir de `teneur_10kpa` à `capacite`, sinon la configuration est refusée.
5. Mesurer le débit du goutteur : récipient dessous, pompe en marche 1 min, volume × 60 (L/h), à noter dans `debit_l_h`.

Dans l'interface, « Étalonner la sonde » (fiche d'un emplacement, constructeur) fait les calculs : pesée du substrat sec, puis une pesée par étape, la valeur de la sonde étant lue automatiquement (médiane des 15 dernières minutes) si elle n'est pas saisie. Les pesées sont gardées (table `pesee`), car le séchage dure plusieurs jours. `backend/etalonnage_sol.py` en tire la courbe : des pesées contradictoires sont moyennées, la plus humide donne `capacite`, et l'écran dit ce qui manque (sécher encore, teneur à −10 kPa…). « Appliquer » écrit `eau_sol` dans les paramètres de la serre, transmis au contrôleur à la prochaine publication (§8). Une courbe de deux points, ou dont une pesée s'écarte de plus de 3 points, est « à confirmer ».

**Un goutteur par besoin.** Une seule pompe arrose toute la zone : chaque pot reçoit de l'eau à chaque arrosage, même s'il n'est pas sec. Dans le simulateur (`arrosage_substrat`, une tomate en 11 L et un basilic en 3 L qui consomme six fois moins), deux goutteurs de même débit font drainer 87 % de l'eau du basilic. Avec 30 et 5 L/h, les deux pots drainent de 20 à 25 %. Choisir les débits en proportion de la consommation des plantes.


L'écart entre DLI obtenu et DLI cible de la recette alimente la règle de complément lumineux ([06 §4](06-capteurs-controle.md#niveau-1--règles-et-régulateurs-rulespy)).

## 6. Recettes de culture

Une recette fixe les consignes **par espèce et par stade**. Elle formalise `edge/controller/recettes.yaml` annoncé en doc 06.

```yaml
# edge/controller/recettes.yaml (exemple)
tomate-standard:
  espece: tomate
  stades:
    croissance:
      temperature: {jour: [20, 26], nuit: [16, 18]}
      humidite: [60, 75]
      co2_max: 1200
      photoperiode_h: 16
      dli_cible: 20
      ph: [5.8, 6.3]        # hydro uniquement
      ec: [2.0, 3.0]        # mS/cm, hydro uniquement
    floraison:
      temperature: {jour: [21, 27], nuit: [16, 19]}
      humidite: [55, 70]
      photoperiode_h: 14
      dli_cible: 25
      ph: [5.8, 6.3]
      ec: [2.5, 3.5]
```

Quand une zone contient plusieurs plantes de recettes différentes, la **consigne de zone** est l'intersection des plages ; si elle est vide, l'UI le signale (« plantes incompatibles dans z1 ») et la recette de la plante désignée *prioritaire* de la zone l'emporte.

## 7. Persistance

PostgreSQL + extension TimescaleDB (serveur, cf. [01](01-architecture.md)). Tables de configuration classiques, séries temporelles en hypertables.

```
serre 1─┬─* zone 1─┬─* emplacement 1──* affectation *──1 plante *──1 recette
        │          │        │ *
        │          │        └──1 contenant
        │          ├─* capteur  ─* capteur_emplacement *─ emplacement
        │          ├─* actionneur
        │          └─* camera   ─* camera_region *─ emplacement
        └─* cuve 1─* zone (zones hydro)

Hypertables (ts dans la clé primaire, pas de clé étrangère : l'ingestion ne rejette jamais un message
parce que la configuration est en retard) :
  mesure(ts, capteur_id, zone, type, noeud, emplacement, valeur, unite, qualite)
  vision_resultat(ts, image_id, idx, zone, camera, emplacement_id, modele, espece, espece_conf,
                  sante, sante_conf, classe, classe_conf, bbox, score_anomalie, surface_verte_px)
  etat_actionneur(ts, zone, actionneur, actionneur_id, action, valeur)
  commande(ts, zone, actionneur, action, valeur, duree_s, source, raison, decision_id, camera)
  alerte(ts, id, zone, niveau, message, source, acquittee)
  noeud_status(ts, noeud, status)              (ts = heure de réception : le payload n'en a pas)

Tables classiques :
  decision(id, ts, zone, …, preuves, actions, ordres, statut, expire)   upsert par id (doc 10 §2)
  action(id, decision_id, zone, type, cible, label, commande, resultat, ts_debut, ts_fin)
                                                        dérivée des décisions et commandes (doc 10 §3)
  consommation_jour(jour, actionneur_id, zone, type, duree_on_s, kwh, litres, litres_circules, ml, dli, cout)
  lumiere_jour(jour, zone, dli_total, dli_led, dli_naturel, couverture)
  config_export(version, ts, sha256, contenu)          versions exportées vers le Pi (§8)
  regles_brouillon(document, ts, contenu)              brouillons de l'éditeur de règles (§8)
  regles_version(document, version, ts, sha256, contenu, config_version)
                                                        versions publiées des règles et recettes (§8)
```

Code : `backend/db/models.py` (SQLAlchemy 2, types portables : les tests tournent sur SQLite), `backend/db/migrations/` (révisions Alembic ; hypertables dans la révision initiale, sur PostgreSQL seulement), `backend/db/seed.py` (`python -m backend.db.seed` : charge `serre.yaml` et les recettes, idempotent ; un déplacement de plante clôt l'affectation). Les champs du contrôleur sans colonne dédiée sont stockés en JSON (`serre.parametres` : hystérésis, sécurité, risque, lumière, prévision ; `actionneur.parametres` : `duree_s`, `impulsion_s`, `melange_s`, `delai_min_s`, `marche_min_s` ; `zone.presence_autorisee`), si bien que l'export (§8) reconstruit `serre.yaml` à partir de la base seule. **Migrations (Alembic)**. Le schéma est versionné dans `backend/db/migrations/versions/` : `0001` (schéma initial et hypertables TimescaleDB), `0002` (index de [18 D3](18-ameliorations-logicielles.md#d3--index-manquants-p1)), `0003` (rétention, compression et agrégats continus, ci-dessous), `0004` (résumé des conversations de l'agent, 18 G2), `0005` (brouillons et versions de l'éditeur de règles, 18 U8, §8). `init_db`, appelé au démarrage de chaque service, fait `alembic upgrade head` (sans effet si la base est à jour). Une base créée avant Alembic (tables présentes, pas de table `alembic_version`) est adoptée par ce même chemin : la révision initiale ne crée que ce qui manque (tables, colonnes nullables, index, hypertables) et garde les données. Modifier le modèle :

1. changer `backend/db/models.py` ;
2. `make db-revision MSG="ajout colonne x"` (autogénération contre la base de `$SERREIA_DB`, à jour) ;
3. relire le fichier produit (types portables SQLite et PostgreSQL, `downgrade`) ;
4. `make db-check` (aucune différence modèle/base) et `make test-pg` (`tests/test_migrations.py` sur SQLite et TimescaleDB).

`make db-migrate` applique les révisions seul ; l'URL vient de `$SERREIA_DB`, ou de `-x db=<url>` avec `python -m alembic -c alembic.ini`.

**Rétention, compression, agrégats continus** ([18 D2](18-ameliorations-logicielles.md#d2--rétention-compression-agrégats-continus-p1), révision `0003`, TimescaleDB seulement, sans effet sur SQLite). Les chunks de `mesure` de plus de 7 jours sont compressés (segmentés par `zone, type, capteur_id`, triés par `ts DESC`) ; ceux de plus d'un an sont supprimés. Deux agrégats continus, `mesure_1h` et `mesure_1j`, donnent par seau et par `(zone, type, emplacement)` : `n`, `somme`, `moyenne`, `min`, `max`, `unite`, sans les mesures `erreur`. Ils sont en temps réel (`materialized_only = false` : les seaux pas encore matérialisés sont calculés depuis la table brute) et rafraîchis par une politique (`mesure_1h` : toutes les 30 min sur [-3 j, -1 h] ; `mesure_1j` : toutes les 6 h sur [-7 j, -1 j]). Leur fenêtre de rafraîchissement reste loin de la rétention : les agrégats gardent l'historique au-delà d'un an. Ne jamais lancer `refresh_continuous_aggregate(…, NULL, NULL)` sur une base de plus d'un an : les seaux dont les données brutes ont disparu seraient vidés. Les agrégats continus ne se créent pas dans une transaction : la révision les crée dans un `autocommit_block` d'Alembic, et `env.py` ouvre une transaction par révision (`transaction_per_migration`), d'où `engine.connect()` et non `engine.begin()` autour de `command.upgrade`. `downgrade` retire les politiques, les agrégats, décompresse les chunks et désactive la compression.

**Séries agrégées** ([18 D4](18-ameliorations-logicielles.md#d4--séries-agrégées-en-sql-code-partagé-p1), `backend/series.py`). Un seul module calcule les séries pour l'API (`GET /api/mesures`, mini-courbes du tableau de bord d'une zone) et pour l'agent (`get_mesures`), en SQL : statistiques (`n`, `min`, `max`, moyenne) puis un point par seau, la moyenne de ses mesures, daté de son début. Largeur d'un seau : `max(pas, fenêtre / max_points)` ; sur la table brute la grille part de `debut` (comme l'ancien `_resample` en Python). Indice de seau : `time_bucket(largeur, ts, origine)` sur TimescaleDB ; sur SQLite, arithmétique entière sur l'époque en microsecondes (`strftime('%s')` et la fraction du texte stocké). Source choisie selon la fenêtre (`source_for`, renvoyée dans `source` par `GET /api/mesures`) : jusqu'à 48 h, et toujours sur SQLite, la table `mesure` ; jusqu'à 90 jours `mesure_1h` ; au-delà `mesure_1j`. Sur un agrégat, la largeur est arrondie à un nombre entier de seaux sources, la grille part de `debut` arrondi au seau source (UTC) et la fenêtre couvre les seaux sources qui chevauchent [debut, fin) : au plus un seau de plus à chaque bout, pour les points comme pour les statistiques. La moyenne d'un seau large est `sum(somme) / sum(n)`, exacte. Parité vérifiée par `tests/test_series.py` (ancien calcul Python contre SQL sur un historique figé, SQLite et TimescaleDB ; agrégats contre la table brute groupée de même, sous `SERREIA_TEST_PG`). Sur TimescaleDB, une requête de 7 jours (agrégat `mesure_1h`) prend environ 25 ms en médiane (16 ms sur des chunks compressés ; 123 ms en lisant la table brute) sur 4,1 millions de lignes synthétiques (180 jours, 16 séries à la minute).

Zones, emplacements, capteurs, actionneurs, caméras et cuves portent un champ JSON optionnel **`disposition`** (`{x, y, largeur?, hauteur?, orientation?, sprite?}`, en tuiles) : la position dans la vue jeu ([13 §3](13-interface-jeu-pixel-art.md#ajout-au-modèle--disposition)). Purement visuel, il n'est pas exporté vers le contrôleur.

Les capteurs déclarés dans `serre.yaml` (§4) sont créés par le seed. Un canal inconnu (capteur non déclaré) est créé par l'ingestion au premier message (`<noeud>-<type>[-<emplacement>]`, sans `materiel`) et relié à son emplacement (sondes de sol) ; il n'apparaît pas dans l'export tant qu'il n'est pas déclaré.

L'ingestion (`backend/ingestion/`, `python -m backend.ingestion`) s'abonne aux `SUBSCRIPTIONS` de `common/mqtt/topics.py`, valide avec `decode` et écrit dans ces tables par lots ; les messages invalides sont comptés et journalisés, les doublons (redélivrance QoS 1, retain rejoué) ignorés. `Command.raison` donne `commande.decision_id` (doc 10 §3) ; après chaque lot, `backend/traceability.py` dérive les `action`, les confirme par `etat_actionneur` et applique les changements d'`etat_sante` décidés (doc 10 §3–4). Les résultats vision sont rattachés à un emplacement par les `camera_region` (centre de la bbox, ou seul emplacement visible en phase 1).

La consommation n'est **pas** un agrégat continu TimescaleDB : la durée d'un état demande une fonction fenêtre, interdite dans un continuous aggregate. Elle est recalculée toutes les heures par l'ingestion (jour courant et veille) ou à la demande (`python -m backend.consumption --jour …`).

Dashboard : `backend/docker-compose.yml` (TimescaleDB, Grafana, mosquitto de développement) et `backend/grafana/` (source de données, dashboard « Système » ([18 A5](18-ameliorations-logicielles.md)) et dashboard « Serre » provisionnés : climat, sol, solution, états des actionneurs, nœuds, alertes, décisions, consommation). `make stack-up && make db-init && make sim-demo` remplit la base avec 24 h simulées.

## 8. Configuration exportée vers le contrôleur

Le Pi doit rester autonome ([01 §1](01-architecture.md#principes)) : il ne lit pas la base du serveur en continu. L'interface **publie une configuration versionnée** de la serre :

```
UI ──► API ──► serre_config_v<N>.yaml ──► Pi : edge/config/serre.yaml (copie locale)
                                           └─ controller recharge à chaud, journalise la version
```

Contenu : zones, emplacements et plantes actives (espèce, stade, recette), capteurs et actionneurs (avec `duree_max_s`, `puissance_w`), régions caméra, recettes.
Chaque décision enregistre la `config_version` utilisée, ce qui rend les décisions rejouables.
Transport : topic retain `serre/config` (proposition, hors contrat actuel) ou simple copie `rsync` dans un premier temps.

Implémentation (`backend/config/export.py`, `make config-export [INSTALL=…] [PI_CONFIG=…]`) :

```
python -m backend.config.export                      # data/serre_config/serre_config_v<N>.yaml
python -m backend.config.export --install edge/controller/serre.yaml
python -m backend.config.export --rsync pi@serre.local:SerreIA/edge/controller/serre.yaml
```

- `build_config` reconstruit un `serre.yaml` **autonome** depuis la base (recettes en ligne : `recettes:` accepte un chemin ou un dictionnaire) ; il est validé comme le contrôleur le chargera (`SerreCfg`, recette et stade de chaque plante), avec les avertissements de cohérence. Une configuration invalide est refusée et aucune version n'est créée.
- La **version suit le contenu** : `sha256` du contenu hors version ; si rien n'a changé depuis le dernier export, le numéro est conservé, sinon N + 1, enregistré dans `config_export` (contenu complet, pour rejouer une décision) et dans `serre.config_version`.
- `--install` écrit le fichier de manière atomique (fichier temporaire + `os.replace`) : le `ConfigWatcher` du contrôleur recharge le fichier quand sa date change et ne lit jamais un fichier tronqué. `--rsync` copie la version vers le Pi.
- Depuis l'UI (G2) : bouton « Publier la configuration » du constructeur (`POST /api/config/publier`, avec `python -m backend.api --install … / --rsync …`). Sans l'UI, le cycle est : éditer `serre.yaml` → `make db-init` → `make config-export PI_CONFIG=pi@serre.local:SerreIA/edge/controller/serre.yaml` (ou `INSTALL=<chemin>` pour un contrôleur local). Sur le PC, ne pas installer par-dessus l'exemple versionné `edge/controller/serre.yaml`, qui reste la source du seed.
- **Règles et recettes** ([18 U8](18-ameliorations-logicielles.md), page « Règles et recettes » de l'UI, `/api/regles/{regles|recettes}`, `backend/config/regles.py`) : `regles.yaml` et les recettes s'éditent en YAML (brouillon dans `regles_brouillon`). « Vérifier » les valide avec les modèles du contrôleur, contre les limites `securite` et les plantes déclarées, puis valide la configuration complète comme elle serait publiée ; une erreur refuse la publication. Publier enregistre une version numérotée par document (`regles_version`, le numéro suit le texte), écrit les recettes dans la table `recette` ou met les seuils en ligne dans `serre.yaml` (`regles:` ; avant toute publication, le contrôleur lit `edge/controller/regles.yaml`), puis exporte et installe la configuration comme ci-dessus : la version de `serre.yaml` obtenue est notée dans l'historique.
