// Configuration matérielle des nœuds (docs/06 §1.3). NODE_ID et NODE_ZONE viennent de
// platformio.ini ; le reste se règle ici selon le câblage.
#pragma once

#ifndef NODE_ID
#define NODE_ID "esp32-00"
#endif
#ifndef NODE_ZONE
#define NODE_ZONE "z1"
#endif

// --- commun ------------------------------------------------------------------------
#define READ_PERIOD_MS 30000UL       // lecture des capteurs toutes les 30 s
#define WATCHDOG_TIMEOUT_MS 30000UL  // watchdog matériel (tâche loop)
#define MQTT_LOST_DEGRADED_MS 120000UL  // perte MQTT > 2 min -> mode dégradé

// Abonnements MQTT d'un nœud, tableau dimensionné à la compilation. Les actionneurs en
// prennent trois par zone (cmd/#, niveau_cuve, temperature) et le statut du contrôleur,
// vérifié par un static_assert.
#ifndef NODE_MAX_SUBS
#define NODE_MAX_SUBS 8
#endif

// Brochage XIAO ESP32-C6 : D0=GPIO0 D1=GPIO1 D2=GPIO2 D3=GPIO21 D4=GPIO22 (SDA)
// D5=GPIO23 (SCL) D6=GPIO16 (TX) D7=GPIO17 (RX) D8=GPIO19 D9=GPIO20 D10=GPIO18.

// --- nœuds air (esp32-01 pour z1, esp32-05 pour z2) -----------------------------------
// Matériel optionnel, réglé par environnement dans platformio.ini.
#ifndef HAS_SCD41
#define HAS_SCD41 0                  // CO₂
#endif
#ifndef HAS_LD2450
#define HAS_LD2450 0                 // radar de présence
#endif
#define BMP280_ADDR 0x76            // 0x77 si SDO à VCC
#define BH1750_ADDR 0x23
#define LD2450_BAUD 256000
#define PRESENCE_REMINDER_MS 30000UL  // rappel de `presence` même sans changement

// --- nœud sol (esp32-02) -------------------------------------------------------------
// Une sonde capacitive par emplacement : broche ADC et emplacement (docs/09).
struct SoilProbe {
  int pin;
  const char* emplacement;
};
#define SOIL_PROBES {{D0, "z1-A1"}, {D1, "z1-A2"}}
#define SOIL_POWER_PIN D3            // alimentation commutée des sondes (MOSFET / GPIO)
#define SOIL_WARMUP_MS 200
#define SOIL_SAMPLES 16
// Valeurs brutes par défaut (mV) avant étalonnage `cal sec <i>` / `cal eau <i>`.
#define SOIL_DEFAULT_DRY_MV 2600
#define SOIL_DEFAULT_WET_MV 1100

// --- nœud solution (esp32-03) --------------------------------------------------------
#define EZO_PH_ADDR 0x63
#define EZO_EC_ADDR 0x64
#define ONEWIRE_PIN D3               // DS18B20 (résistance de tirage 4,7 kΩ)
#define FLOAT_PIN D8                 // flotteur : fermé (LOW) = niveau suffisant
#define FLOAT_LOW_IS_OK 1
// Option ultrason JSN-SR04T (niveau en %) au lieu du flotteur : décommenter.
// #define TANK_TRIG_PIN D9
// #define TANK_ECHO_PIN D10
#define TANK_EMPTY_CM 60.0f          // distance capteur -> fond
#define TANK_FULL_CM 10.0f           // distance capteur -> niveau plein

// --- nœuds actionneurs (esp32-04 pour z1, esp32-06 pour z2) ---------------------------
// Un nœud par zone : z1 (5 sorties + flotteur) et z2 (6 sorties + flotteur) ne tiennent pas
// sur les 11 broches d'un seul XIAO. platformio.ini choisit avec ACTUATORS_Z1 / ACTUATORS_Z2.
// type = segment <actionneur> du topic (common/mqtt/topics.py) ; pwm : LEDC 0..100 %.
//
// Câblage : résistance de rappel à la masse (10 kΩ) sur chaque grille de MOSFET, les broches
// n'étant pas pilotées pendant le démarrage. Pas de sortie sur D6 : la ROM y écrit ses
// messages de démarrage (UART0 TX), ce qui ferait tourner une pompe par à-coups.
struct ActuatorPin {
  const char* zone;
  const char* type;
  int pin;
  bool pwm;
};
#if defined(ACTUATORS_Z2)
#define ACTUATOR_PINS                    \
  {                                      \
    {"z2", "ventilo", D0, true},         \
    {"z2", "pompe_ph_down", D1, false},  \
    {"z2", "pompe_nutri_a", D2, false},  \
    {"z2", "led", D3, true},             \
    {"z2", "pompe_nutri", D8, false},    \
    {"z2", "pompe_nutri_b", D10, false}, \
  }
#elif defined(ACTUATORS_Z1)
#define ACTUATOR_PINS                    \
  {                                      \
    {"z1", "ventilo", D0, true},         \
    {"z1", "chauffage", D1, false},      \
    {"z1", "brumisateur", D2, false},    \
    {"z1", "led", D3, true},             \
    {"z1", "pompe_nutri", D8, false},    \
  }
#endif
#define MAX_PUMP_S 1800.0f           // limite firmware, >= duree_max_s de serre.yaml
#define MAX_DOSE_S 30.0f             // pompes doseuses (pH-, nutriments A/B) : idem, en impulsions
#define MAX_HEAT_S 7200.0f           // chauffage : coupé sans nouvel ordre `on` après ce délai
#define CUT_PERIOD_MS 50             // contrôle des échéances, indépendant de loop()
#define PUMP_FLOAT_PIN D9            // flotteur de la cuve câblé en local (-1 : aucun)
#define TANK_MIN_PCT 10.0f           // secours : niveau_cuve reçu par MQTT
#define MQTT_VALUE_MAX_AGE_MS 300000UL  // niveau_cuve et T° reçus : oubliés après 5 min
#define PWM_FREQ_HZ 25000            // ventilateurs 4 fils ; LED : fréquence du driver
#define PWM_BITS 10

// Mode dégradé (perte MQTT > 2 min, ou contrôleur absent ou figé > 2 min, docs/18 C4).
// Ventilation et arrosage en terre : programme horaire minimal, heure locale. NFT : les
// racines sèchent en moins d'une heure sans circulation, donc `pompe_nutri` tourne par cycles
// comptés depuis la perte, sans avoir besoin de l'heure. Hors gel : `chauffage` sous
// FROST_BELOW_C (t_hors_gel), sur la T° de la zone reçue par MQTT (nœud air) : sans broker,
// pas de T°, donc pas de hors gel ; le thermostat antigel du radiateur reste la défense
// matérielle (docs/23).
#define CONTROLLER_STATUS_TOPIC "serre/pi-controller/status"  // NODE de edge/controller
#define CONTROLLER_SANTE_TOPIC "serre/pi-controller/sante"    // compteurs, toutes les 10 s
#define CONTROLLER_LOST_MS 120000UL  // pas `online`, ou compteurs figés, depuis 2 min -> dégradé
#define FROST_BELOW_C 5.0f           // t_hors_gel
#define FROST_HYSTERESIS_C 1.0f      // arrêt à 6 °C
#define FROST_MAX_ON_S 1800          // marche continue au plus 30 min,
#define FROST_REST_S 600             // puis 10 min d'arrêt forcé
#define DEGRADED_WATER_HOURS {7, 13, 19}
#define DEGRADED_VENT_FROM_H 10      // ventilation 10 min par heure entre 10 h et 18 h
#define DEGRADED_VENT_TO_H 18
#define DEGRADED_VENT_MIN 10
#if defined(ACTUATORS_Z2)
#define DEGRADED_WATER_S 0           // pas d'arrosage horaire : cycles ci-dessous
#define DEGRADED_CYCLE_S 1800        // comme pompe-nft-z2 de serre.yaml : delai_min_s
#define DEGRADED_CYCLE_ON_S 900      // et duree_s
#else
#define DEGRADED_WATER_S 30
#define DEGRADED_CYCLE_S 0           // 0 : pas de cycle
#define DEGRADED_CYCLE_ON_S 0
#endif
