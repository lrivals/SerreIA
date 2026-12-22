// Nœuds actionneurs (esp32-04 pour z1, esp32-06 pour z2, docs/06 §2–3) : relais, MOSFET et
// PWM. Les sorties et le mode dégradé de chaque zone sont dans node_config.h.
//
// - abonnement à serre/<zone>/cmd/# -> exécution -> serre/<zone>/etat/<actionneur> (retain) ;
// - sécurités locales indépendantes du Pi : pompe sans `duree_s` ou au-delà de MAX_PUMP_S
//   (MAX_DOSE_S pour les pompes doseuses) refusée ; échéance `duree_s` coupée par une
//   minuterie, même si loop() est bloquée par une reconnexion ; pompes interdites cuve vide
//   (flotteur câblé sur PUMP_FLOAT_PIN, et en secours le topic niveau_cuve de la zone,
//   oublié au bout de MQTT_VALUE_MAX_AGE_MS) ;
//   chauffage coupé au bout de MAX_HEAT_S sans nouvel ordre ; commande dont le `ts` a plus
//   de 60 s refusée, « périmée », si l'heure NTP est valide (docs/18 M3, command.h) ;
// - perte MQTT supérieure à 2 min, ou contrôleur absent (CONTROLLER_STATUS_TOPIC pas
//   `online` depuis 2 min, docs/18 C4) -> mode dégradé : programme horaire minimal d'arrosage
//   et de ventilation (heure locale, seulement si l'heure a été synchronisée), cycles de
//   circulation en NFT (sans besoin de l'heure), hors gel du chauffage sur la T° de la zone
//   reçue par MQTT, tout le reste à l'arrêt ; retour au pilotage normal (tout à l'arrêt, puis
//   commandes) à la reconnexion ou au retour du contrôleur.
//
// Au démarrage, tout est à l'arrêt et l'état `off` est publié.

#include <Arduino.h>
#include <ArduinoJson.h>
#include <driver/gpio.h>
#include <esp_timer.h>
#include <time.h>

#include "command.h"
#include "degraded.h"
#include "node_config.h"
#include "serre_node.h"

#ifndef ACTUATOR_PINS
#error "Zone sans sorties : definir ACTUATORS_Z1 ou ACTUATORS_Z2 (platformio.ini)"
#endif

namespace {

serre::Node node(NODE_ID, NODE_ZONE);

struct Output {
  ActuatorPin cfg;
  serre::Command cmd;      // état courant
  uint32_t untilMs = 0;    // échéance (0 : aucune)
  float tankPct = NAN;     // dernier niveau_cuve de sa zone (secours du flotteur)
  uint32_t tankMs = 0;     // sa réception
  float tempC = NAN;       // dernière T° de sa zone (hors gel du mode dégradé)
  uint32_t tempMs = 0;
  serre::FrostState frost;
};

constexpr ActuatorPin kPins[] = ACTUATOR_PINS;
constexpr int kN = sizeof(kPins) / sizeof(kPins[0]);

constexpr bool sameText(const char* a, const char* b) {
  while (*a && *a == *b) ++a, ++b;
  return *a == *b;
}
// Première sortie de sa zone : c'est elle qui porte les abonnements de la zone.
constexpr bool firstOfZone(int i) {
  for (int j = 0; j < i; ++j) {
    if (sameText(kPins[j].zone, kPins[i].zone)) return false;
  }
  return true;
}
constexpr int zoneCount() {
  int n = 0;
  for (int i = 0; i < kN; ++i) n += firstOfZone(i);
  return n;
}
static_assert(3 * zoneCount() + 2 <= serre::Node::kMaxSubs, "NODE_MAX_SUBS trop petit");

Output outputs[kN];
bool inDegraded = false;
uint32_t degradedSinceMs = 0;
const int kWaterHours[] = DEGRADED_WATER_HOURS;
const serre::DegradedPlan kPlan = {kWaterHours, sizeof(kWaterHours) / sizeof(kWaterHours[0]),
                                   DEGRADED_WATER_S, DEGRADED_VENT_FROM_H, DEGRADED_VENT_TO_H,
                                   DEGRADED_VENT_MIN, DEGRADED_CYCLE_S, DEGRADED_CYCLE_ON_S};
const serre::FrostPlan kFrost = {FROST_BELOW_C, FROST_HYSTERESIS_C, FROST_MAX_ON_S, FROST_REST_S};
serre::ControllerWatch controller;

bool tankEmpty(const Output& o) {
  if (PUMP_FLOAT_PIN >= 0 && digitalRead(PUMP_FLOAT_PIN) != LOW) return true;  // flotteur ouvert
  const float pct = serre::freshValue(o.tankPct, o.tankMs, millis(), MQTT_VALUE_MAX_AGE_MS);
  return !isnan(pct) && pct < TANK_MIN_PCT;
}

portMUX_TYPE outputsMux = portMUX_INITIALIZER_UNLOCKED;  // échéance et sortie changent ensemble

void apply(Output& o, uint32_t untilMs) {
  const float lvl = serre::level(o.cmd);
  if (o.cfg.pwm) {
    o.untilMs = untilMs;
    ledcWrite(o.cfg.pin, static_cast<uint32_t>(lvl * ((1 << PWM_BITS) - 1)));
    return;
  }
  portENTER_CRITICAL(&outputsMux);
  o.untilMs = untilMs;
  gpio_set_level(static_cast<gpio_num_t>(o.cfg.pin), lvl > 0 ? 1 : 0);
  portEXIT_CRITICAL(&outputsMux);
}

// Minuterie (tâche esp_timer, prioritaire sur loop()) : coupe les sorties tout ou rien à
// l'échéance. Une reconnexion MQTT peut bloquer loop() plusieurs secondes, alors qu'une dose
// de pH- en dure 2. L'état est mis à jour et publié ensuite par enforce().
void cutExpired(void*) {
  portENTER_CRITICAL(&outputsMux);
  const uint32_t now = millis();
  for (const auto& o : outputs) {
    if (!o.cfg.pwm && serre::expired(now, o.untilMs)) {
      gpio_set_level(static_cast<gpio_num_t>(o.cfg.pin), 0);
    }
  }
  portEXIT_CRITICAL(&outputsMux);
}

void publishState(const Output& o) {
  JsonDocument doc;
  doc["v"] = serre::kContractVersion;
  doc["ts"] = node.isoNow();
  const bool pwm = o.cmd.action == serre::Action::Pwm;
  doc["action"] = o.cmd.action == serre::Action::Off ? "off" : (pwm ? "pwm" : "on");
  if (pwm) {
    doc["valeur"] = o.cmd.valeur;
  } else {
    doc["valeur"] = nullptr;
  }
  char payload[128], topic[64];
  serializeJson(doc, payload, sizeof payload);
  snprintf(topic, sizeof topic, "serre/%s/etat/%s", o.cfg.zone, o.cfg.type);
  if (node.timeValid()) node.publish(topic, payload, true);
}

void set(Output& o, const serre::Command& c, uint32_t untilMs) {
  const bool changed = o.cmd.action != c.action ||
                       (c.action == serre::Action::Pwm && o.cmd.valeur != c.valeur);
  o.cmd = c;
  apply(o, untilMs);
  if (changed) publishState(o);
}

void off(Output& o) { set(o, serre::Command{}, 0); }

void onCommand(const char* topic, const uint8_t* payload, size_t len) {
  // serre/<zone>/cmd/<actionneur>
  char zone[8], type[24];
  if (sscanf(topic, "serre/%7[^/]/cmd/%23s", zone, type) != 2) return;
  for (auto& o : outputs) {
    if (strcmp(o.cfg.zone, zone) != 0 || strcmp(o.cfg.type, type) != 0) continue;
    serre::Command c;
    serre::Verdict v = serre::parseCommand(reinterpret_cast<const char*>(payload), len, c);
    if (v == serre::Verdict::Ok) {
      const float maxS = serre::pumpLimitS(type, MAX_PUMP_S, MAX_DOSE_S);
      v = serre::checkCommand(type, c, maxS, tankEmpty(o));
    }
    if (v == serre::Verdict::Ok) {
      v = serre::checkFreshness(c, node.timeValid(), static_cast<int64_t>(time(nullptr)));
    }
    if (v != serre::Verdict::Ok) {
      Serial.printf("commande refusée %s : %s\n", topic, serre::verdictText(v));
      return;
    }
    if (inDegraded) return;  // contrôleur absent : le statut `online` précède ses commandes
    set(o, c, serre::deadlineMs(millis(), serre::effectiveDuration(type, c, MAX_HEAT_S)));
    return;
  }
}

// Mesure de la zone (niveau_cuve, temperature) : valeur et instant de réception.
void onReading(const char* topic, const uint8_t* payload, size_t len) {
  char zone[8], type[24];
  if (sscanf(topic, "serre/%7[^/]/capteur/%23s", zone, type) != 2) return;
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) return;
  if (strcmp(doc["qualite"] | "erreur", "erreur") == 0) return;
  const float v = doc["valeur"] | NAN;
  const bool tank = strcmp(type, "niveau_cuve") == 0;
  for (auto& o : outputs) {
    if (strcmp(o.cfg.zone, zone) != 0) continue;
    (tank ? o.tankPct : o.tempC) = v;
    (tank ? o.tankMs : o.tempMs) = millis();
  }
}

void onControllerStatus(const char*, const uint8_t* payload, size_t len) {
  const bool online = len == 6 && memcmp(payload, "online", 6) == 0;
  controller.onStatus(online, millis());
}

// Compteurs du contrôleur, battement de 10 s (docs/18 C4) : empreinte FNV-1a du payload, qui
// change avec son `ts` ; le message retenu redonné à la reconnexion garde la même.
void onControllerSante(const char*, const uint8_t* payload, size_t len) {
  uint32_t h = 2166136261u;
  for (size_t i = 0; i < len; ++i) h = (h ^ payload[i]) * 16777619u;
  controller.onSante(h, millis());
}

void enforce() {
  for (auto& o : outputs) {
    if (o.cmd.action == serre::Action::Off) continue;
    const bool dry = serre::isPump(o.cfg.type) && tankEmpty(o);
    if (serre::expired(millis(), o.untilMs) || dry) off(o);
  }
}

void degradedMode() {
  const uint32_t now = millis();
  if (!node.connected()) controller.onBrokerLost(now - node.msSinceMqtt());
  const bool mqttLost = node.msSinceMqtt() > MQTT_LOST_DEGRADED_MS;
  const bool lost = mqttLost || controller.lost(now, CONTROLLER_LOST_MS);
  if (lost && !inDegraded) {
    inDegraded = true;
    degradedSinceMs = now;
    const char* cause = mqttLost                                   ? "perte MQTT"
                        : controller.silent(now, CONTROLLER_LOST_MS) ? "contrôleur muet"
                                                                     : "contrôleur absent";
    Serial.printf("%s > 2 min : mode dégradé\n", cause);
    for (auto& o : outputs) {
      off(o);
      o.frost = serre::FrostState{};
    }
  } else if (!lost && inDegraded) {
    inDegraded = false;
    Serial.println("MQTT et contrôleur revenus : fin du mode dégradé");
    for (auto& o : outputs) off(o);
  }
  if (!inDegraded) return;
  const uint32_t sinceS = (now - degradedSinceMs) / 1000;
  bool water = serre::degradedCycle(kPlan, sinceS);
  bool vent = false;
  if (node.timeValid()) {  // programme horaire
    time_t now = time(nullptr);
    struct tm local;
    localtime_r(&now, &local);
    water = water || serre::degradedWater(kPlan, local.tm_hour, local.tm_min, local.tm_sec);
    vent = serre::degradedVent(kPlan, local.tm_hour, local.tm_min);
  }
  for (auto& o : outputs) {
    bool want = false;
    uint32_t untilMs = 0;
    if (strcmp(o.cfg.type, "pompe_nutri") == 0) want = water && !tankEmpty(o);
    if (strcmp(o.cfg.type, "ventilo") == 0) want = vent;
    if (strcmp(o.cfg.type, "chauffage") == 0) {
      const float t = serre::freshValue(o.tempC, o.tempMs, now, MQTT_VALUE_MAX_AGE_MS);
      want = serre::frostStep(kFrost, o.frost, t, sinceS);
      // échéance de secours (minuterie), un peu après la fin de marche de frostStep
      untilMs = serre::deadlineMs(now, FROST_MAX_ON_S + 5);
    }
    const bool isOn = o.cmd.action != serre::Action::Off;
    if (want && !isOn) {
      serre::Command c;
      c.action = o.cfg.pwm ? serre::Action::Pwm : serre::Action::On;
      c.valeur = o.cfg.pwm ? 100.0f : NAN;
      set(o, c, untilMs);
    } else if (!want && isOn) {
      off(o);
    }
  }
}

}  // namespace

void setup() {
  // Sorties à l'arrêt avant toute connexion.
  for (int i = 0; i < kN; ++i) {
    outputs[i].cfg = kPins[i];
    if (kPins[i].pwm) {
      ledcAttach(kPins[i].pin, PWM_FREQ_HZ, PWM_BITS);
      ledcWrite(kPins[i].pin, 0);
    } else {
      pinMode(kPins[i].pin, OUTPUT);
      digitalWrite(kPins[i].pin, LOW);
    }
  }
  if (PUMP_FLOAT_PIN >= 0) pinMode(PUMP_FLOAT_PIN, INPUT_PULLUP);
  esp_timer_create_args_t args = {};
  args.callback = cutExpired;
  args.name = "echeances";
  esp_timer_handle_t timer = nullptr;
  ESP_ERROR_CHECK(esp_timer_create(&args, &timer));
  ESP_ERROR_CHECK(esp_timer_start_periodic(timer, CUT_PERIOD_MS * 1000ULL));
  controller.begin(millis());  // absent tant que son statut n'est pas reçu
  node.begin();
  char pattern[48];
  for (int i = 0; i < kN; ++i) {  // trois abonnements par zone
    if (!firstOfZone(i)) continue;
    snprintf(pattern, sizeof pattern, "serre/%s/cmd/#", kPins[i].zone);
    node.subscribe(pattern, onCommand);
    snprintf(pattern, sizeof pattern, "serre/%s/capteur/niveau_cuve", kPins[i].zone);
    node.subscribe(pattern, onReading);
    snprintf(pattern, sizeof pattern, "serre/%s/capteur/temperature", kPins[i].zone);
    node.subscribe(pattern, onReading);
  }
  node.subscribe(CONTROLLER_STATUS_TOPIC, onControllerStatus);
  node.subscribe(CONTROLLER_SANTE_TOPIC, onControllerSante);
}

void loop() {
  static bool wasConnected = false, mustPublish = false;
  node.loop();
  const bool connected = node.connected();
  if (connected && !wasConnected) mustPublish = true;  // (re)connexion
  wasConnected = connected;
  if (mustPublish && connected && node.timeValid()) {
    // États réels (retain) : au démarrage, et après le mode dégradé ou une coupure.
    for (const auto& o : outputs) publishState(o);
    mustPublish = false;
  }
  enforce();
  degradedMode();
  delay(5);
}
