// Commande d'actionneur (contrat MQTT, docs/01 §2) et règles de sécurité locales du
// firmware, indépendantes du Pi (docs/06 §3) :
//   - toute commande de pompe sans `duree_s`, ou au-delà de la durée max, est refusée ;
//   - les pompes doseuses (pH-, nutriments) ont leur propre maximum, bien plus court : une
//     dose trop longue d'acide ou d'engrais ne se rattrape pas ;
//   - pompes interdites quand la cuve est vide ;
//   - le chauffage a toujours une échéance, même demandé sans `duree_s` : il s'arrête seul si
//     le contrôleur ne renouvelle pas l'ordre (docs/18 C1) ;
//   - `pwm` exige `valeur` 0..100, et seulement lui.
#pragma once

#include <ArduinoJson.h>

#include <cmath>
#include <cstdint>
#include <cstring>

namespace serre {

enum class Action { Off, On, Pwm };

struct Command {
  Action action = Action::Off;
  float valeur = NAN;   // pwm : 0..100
  float duree_s = NAN;  // NaN : sans échéance
};

enum class Verdict { Ok, Invalid, PumpWithoutDuration, PumpTooLong, TankEmpty };

inline const char* verdictText(Verdict v) {
  switch (v) {
    case Verdict::Ok: return "ok";
    case Verdict::Invalid: return "commande invalide";
    case Verdict::PumpWithoutDuration: return "pompe sans duree_s";
    case Verdict::PumpTooLong: return "duree_s au-dela du maximum";
    case Verdict::TankEmpty: return "cuve vide";
  }
  return "?";
}

inline bool isPump(const char* type) { return std::strncmp(type, "pompe_", 6) == 0; }

// Pompes doseuses de la solution nutritive (Actuator.is_dosing de common/mqtt/topics.py).
inline bool isDosing(const char* type) {
  return std::strcmp(type, "pompe_ph_down") == 0 || std::strcmp(type, "pompe_nutri_a") == 0 ||
         std::strcmp(type, "pompe_nutri_b") == 0;
}

// Durée max d'une commande de pompe selon son type.
inline float pumpLimitS(const char* type, float maxPumpS, float maxDoseS) {
  return isDosing(type) ? maxDoseS : maxPumpS;
}

// Les actionneurs du contrat (Actuator de common/mqtt/topics.py).
constexpr const char* kActuators[] = {
    "pompe_nutri", "pompe_ph_down", "pompe_nutri_a", "pompe_nutri_b",
    "ventilo",     "led",           "brumisateur",   "chauffage",
};

inline Verdict parseCommand(const char* json, size_t len, Command& out) {
  JsonDocument doc;
  if (deserializeJson(doc, json, len)) return Verdict::Invalid;
  const char* action = doc["action"] | "";
  if (std::strcmp(action, "off") == 0) {
    out.action = Action::Off;
  } else if (std::strcmp(action, "on") == 0) {
    out.action = Action::On;
  } else if (std::strcmp(action, "pwm") == 0) {
    out.action = Action::Pwm;
  } else {
    return Verdict::Invalid;
  }
  out.valeur = doc["valeur"].isNull() ? NAN : doc["valeur"].as<float>();
  out.duree_s = doc["duree_s"].isNull() ? NAN : doc["duree_s"].as<float>();
  const bool hasValeur = !std::isnan(out.valeur);
  if ((out.action == Action::Pwm) != hasValeur) return Verdict::Invalid;
  if (hasValeur && (out.valeur < 0 || out.valeur > 100)) return Verdict::Invalid;
  if (!std::isnan(out.duree_s) && out.duree_s <= 0) return Verdict::Invalid;
  return Verdict::Ok;
}

// Sécurités locales, appliquées après le décodage.
inline Verdict checkCommand(const char* type, const Command& c, float maxPumpS, bool tankEmpty) {
  if (c.action == Action::Off || !isPump(type)) return Verdict::Ok;
  if (std::isnan(c.duree_s)) return Verdict::PumpWithoutDuration;
  if (c.duree_s > maxPumpS) return Verdict::PumpTooLong;
  if (tankEmpty) return Verdict::TankEmpty;
  return Verdict::Ok;
}

// Durée appliquée par le nœud : celle de la commande, et pour le chauffage au plus maxHeatS.
// NaN : sans échéance.
inline float effectiveDuration(const char* type, const Command& c, float maxHeatS) {
  if (c.action == Action::Off) return NAN;
  if (std::strcmp(type, "chauffage") != 0) return c.duree_s;
  return (std::isnan(c.duree_s) || c.duree_s > maxHeatS) ? maxHeatS : c.duree_s;
}

// Échéance en millis() (0 : aucune, jamais rendu pour une durée réelle).
inline uint32_t deadlineMs(uint32_t nowMs, float dureeS) {
  if (std::isnan(dureeS)) return 0;
  const uint32_t until = nowMs + static_cast<uint32_t>(dureeS * 1000.0f);
  return until == 0 ? 1 : until;
}

// Échéance passée, y compris quand millis() repasse par zéro (49,7 jours).
inline bool expired(uint32_t nowMs, uint32_t untilMs) {
  return untilMs != 0 && static_cast<int32_t>(nowMs - untilMs) >= 0;
}

// Niveau 0..1 d'un actionneur (on = 1, pwm = valeur / 100).
inline float level(const Command& c) {
  if (c.action == Action::Off) return 0.0f;
  return c.action == Action::On ? 1.0f : c.valeur / 100.0f;
}

}  // namespace serre
