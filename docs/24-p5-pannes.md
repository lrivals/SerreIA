# 24-P5 — Campagne de pannes capteurs (lot L5)

Rapport du protocole P5 de [24 §4](24-protocoles-experimentaux.md#p5--détection-des-pannes-capteurs-et-sécurité-du-contrôleur-cpu-simulateur).
Campagne du 23/12/2026, CPU (file de calcul, 4 threads, ~40 min), simulateur et contrôleur
sur bus en mémoire, aucun téléchargement.

```bash
python -m sim.campagne --graines 20 --saines 5 --jours 7 --workers 4 --sortie runs/p5
python -m sim.campagne --sortie runs/p5 --rapport-seul      # tableau depuis resultats.jsonl
```

## Méthode (fixée avant la campagne, `sim/campagne.py`)

- **20 runs avec pannes** de 7 jours (graines 1 à 20) et **5 runs sains** de 7 jours (graines
  1001 à 1005). Chaque run part d'un jour de l'année tiré au hasard.
- **Pannes** : 2 de chaque type par run, dans un ordre aléatoire, une par créneau (aucun
  chevauchement, au moins 1 h de retour au calme entre deux). La cible, l'instant et la durée
  sont tirés au hasard :
  - `fige` : 45 à 180 min, sur un capteur surveillé (T°, HR, pression, CO₂, pH, EC) ;
  - `aberrant` : rafale de 1 à 10 min, chaque lecture décalée de ±40 ;
  - `deconnexion` : 10 à 120 min, sur un des six nœuds ;
  - `muet` : contrôleur figé mais connecté, 5 à 30 min ;
  - `cuve_vide` : 30 à 240 min sur z2, puis cuve remplie à 80 %.
- **Détection** : une alerte de la bonne famille ouverte entre le début de la panne et le
  délai attendu. Les délais sont repris des attendus des scénarios : figé 40 min, nœud hors
  ligne 5 min, cuve vide 5 min, contrôleur muet 3 min. Une valeur aberrante compte comme
  détectée si une alerte nomme le capteur, ou si toutes ses lectures sont rejetées à la source
  (`qualite: erreur`).
- **Fausse alerte** : une alerte de panne dans un run sain, ou hors de toute fenêtre de panne
  (plus 15 min).
- **Violation de sécurité** : chauffage ou pompe sans durée bornée, ou une ventilation lancée
  par `climat.humidite.ventilation` qui tourne avec le chauffage sous 90 % d'HR (le contrat
  du scénario `journee`). Les ventilations qui chauffent et aèrent exprès (Botrytis, mildiou)
  sont comptées à part.

## Résultats

| Panne | n | Rappel (dans le délai) | Seuil | Délai médian | Délai max | Délai attendu |
|---|---|---|---|---|---|---|
| `fige` | 40 | 100 % | 100 % | 29,8 min | 29,8 min | 40 min |
| `aberrant` | 40 | **25 %** | 90 % | 0 s | 0 s | — |
| `deconnexion` | 40 | 100 % | 100 % | 0 s | 0 s | 5 min |
| `muet` | 40 | 100 % | 100 % | 1,7 min | 1,7 min | 3 min |
| `cuve_vide` | 40 | 100 % | 100 % | 10 s | 10 s | 5 min |

- Valeurs aberrantes : 0 signalée par une alerte, 10 rejetées à la source (les 6 sur l'EC et
  les 4 sur le pH, qui sortent de la plage physique). **38 décisions exécutées** sur une valeur
  faussée (17 sur la T° de z1, 17 sur la T° de z2, 4 sur l'HR de z1).
- Fausses alertes dans les runs sains : **37 en 35 jours, soit 7,4 par semaine** (seuil 1).
  Les 37 sont « capteur co2 de esp32-01 figé à 400 ». Dans les runs avec pannes, 111 alertes
  hors des fenêtres, de la même famille (0,79 par jour).
- **Violations de sécurité : 6** (graines 1, 5, 6, 19, et les graines saines **1002** et
  **1005**). Chaque fois, z1 chauffe et ventile ensemble de 900 à 1 010 s, la nuit (vers 03:00
  ou 04:00, de juin à septembre), sur une ventilation lancée par `climat.humidite.ventilation`.
- Autres invariants en échec : 172 (détail au constat 4).
- Chauffage et ventilation ensemble pour une règle de maladie (voulu) : 13 runs.

**Verdict : ARRÊT.** La première violation de sécurité arrête le protocole, et `aberrant` manque
son seuil. Les quatre types de panne surveillés par le contrôleur (`fige`, `deconnexion`,
`muet`, `cuve_vide`) sont détectés à 100 % dans les délais. Ce rappel est une borne haute : les
pannes simulées sont plus nettes que les vraies.

Rien n'est corrigé dans le contrôleur sur cette branche. Les lots ci-dessous sont proposés,
et P5 sera relancé après eux (même commande, mêmes graines).

## Constats, causes probables et lots proposés

### 1. Valeurs aberrantes : rappel 25 %, 38 décisions sur une valeur faussée
- **Cause probable** : le contrôleur ne vérifie que la plage physique
  (`common/mqtt/ranges.py`, `quality`). Un décalage de 40 sur la T° (20 → 60 °C), l'HR ou la
  pression reste dans la plage, garde `qualite: ok`, et entre tel quel dans les règles
  (`edge/controller/state.py`, `on_reading`). Seuls le pH et l'EC sortent de leur plage.
  `safety.py` n'a aucun contrôle de saut ni de cohérence entre deux lectures.
- **Lot proposé L5-a** : filtre de saut dans `state.py`. Une lecture qui s'écarte de la
  précédente de plus que le saut maximal plausible du capteur en 30 s (par type, dans
  `serre.yaml`) est marquée suspecte. Elle n'est pas utilisée par les règles tant qu'une
  seconde lecture ne la confirme pas. Le contrôleur publie une alerte « capteur … valeur
  incohérente », et les preuves gardent la lecture.
  **Test** : `tests/test_safety.py`, une T° 21 → 61 → 21 °C, sans décision de ventilation et
  avec une alerte ; une montée réelle et confirmée passe au 2ᵉ relevé. Puis on relance P5.

### 2. Fausses alertes « CO₂ figé à 400 » : 7,4 par semaine
- **Cause probable** : le simulateur borne le CO₂ au minimum de sa plage
  (`sim/nodes.py`, `CLAMPED` ; plage 400–5000 ppm). Quand la photosynthèse fait passer le CO₂
  du modèle sous 400 ppm, le capteur lit 400 exactement pendant des heures. Le détecteur de
  `safety.py` (`FROZEN_CHECK`, même valeur pendant `capteur_fige_s`) y voit un capteur figé.
  C'est surtout un artefact du simulateur, mais le détecteur confondrait aussi un vrai capteur
  saturé avec un capteur figé. Il y a plus de fausses alertes au printemps et à l'automne :
  18 en avril, 11 en septembre.
- **Lot proposé L5-b** : dans `safety.py`, une valeur constante égale à une borne de la plage
  physique devient « capteur saturé à 400 » (info), pas « figé ». Il faut aussi vérifier si
  le SCD41 lit réellement sous 400 ppm (sa fiche donne une mesure plus large), et sinon
  aligner la plage CO₂ de `ranges.py` (et la table du firmware).
  **Test** : CO₂ constant à 400 pendant 40 min, sans alerte « figé » ; T° constante à 21,3 °C,
  avec l'alerte.

### 3. Chauffage et ventilation ensemble : 6 violations, dont 2 runs sains
- **Cause probable** : la nuit, HR > 95 % ; `climat.humidite.ventilation` lance le ventilo en
  mode critique (voulu), puis la T° passe sous 16 °C et le chauffage démarre. À l'heure pile,
  `maladie.mildiou.ventilation` (`risk.py`, `periode_s` 3600 s) demande 900 s de ventilation,
  sans regarder le chauffage. L'arbitrage (`service.py`, `_arbitrate`) attache cet ordre au
  ventilo déjà en marche (`co_owner`, docs/18 C5). Il bloque donc l'arrêt de la règle
  d'humidité alors que l'HR retombe à 86–89 % (graine 1 : arrêt 15 min après le passage sous
  90 %). Le contrôle `jamais_ensemble` de `sim/attendus.py` (`Bus.runs`) attribue toute la
  marche à la règle qui l'a lancée, l'humidité.
- **Lot proposé L5-c** : choisir le comportement voulu, puis l'écrire.
  - Option a : la ventilation préventive mildiou ne s'attache pas à un ventilo en marche avec
    le chauffage (même règle que l'humidité : pas avec le chauffage, sauf HR critique).
  - Option b : elle est voulue (chauffer et aérer, comme Botrytis). Alors `Bus.runs` doit
    suivre le changement de propriétaire, et la limite du scénario `journee` se lit
    « ventilation tenue par la règle d'humidité ».
  - Recommandation : **a**. La règle Botrytis chauffe et ventile déjà exprès en fin de nuit ;
    sinon le mildiou double la dépense de chauffage.
  **Test** : un scénario `nuit_humide_chauffage` (été, HR 96 % puis 88 %, T° sous la consigne,
  épisode mildiou en cours), avec la limite `jamais_ensemble` de `journee`. On le rejoue
  ensuite sur les graines 1, 5, 6, 19, 1002 et 1005.

### 4. 172 autres invariants : refus de sécurité tracés plusieurs fois
- **Détail** : 96 `ph.dosage` et 42 `ec.nutriments` refusés plusieurs fois de suite pendant une
  `cuve_vide` ; 33 `climat.humidite.brumisation` refusés à cause de la présence, dont 29 sans
  aucune panne ; 1 ventilo arrêté après 270 s, sous son `marche_min_s` de 300 s. Ils touchent
  11 runs, dont 1 sain.
- **Cause probable** : un refus reste verrouillé tant que la règle le redemande à chaque cycle
  (`service.py`, clé `…/bloque/…` dans `active`). Le dosage propose une impulsion puis attend
  `melange_s`, et la brumisation attend `delai_min_s`. Entre deux propositions, la clé quitte
  `active`, le verrou tombe, et le refus suivant est republié en nouvelle décision
  `bloquee_securite`. Cela casse l'invariant « refus tracé une fois tant que sa cause dure »
  (docs/16 §3). `hydro.circulation` y échappe, ce que vérifie déjà le scénario `journee`.
- **Lot proposé L5-d** : garder le verrou du refus tant que sa limite est vraie (cuve sous le
  minimum, présence), et non tant que la règle le redemande. Il est relâché au premier
  `safety.check` accepté. On regarde à part l'arrêt du ventilo à 270 s (règle et cas).
  **Test** : scénario court avec cuve vide 2 h et pH qui dérive vers le haut, exactement 1
  `bloquee_securite` pour `ph.dosage` ; même chose pour la brumisation avec une présence
  intermittente.

## Limites
- Simulateur : les pannes sont nettes et sans dérive lente, donc les rappels sont des bornes
  hautes (docs/24 §3.2).
- La détection se lit sur le texte des alertes : une alerte reformulée doit être reportée dans
  `sim/campagne.py` (`_patterns`, `FAMILLES_PANNE`), sinon le rappel tombe à tort.
- Résultats bruts : `runs/p5/resultats.jsonl` et `synthese.json`, non versionnés. La campagne a
  tourné sur le commit `136b5c8` (même logique que la version fusionnée).
