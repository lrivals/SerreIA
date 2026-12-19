// Commande d'actionneur (contrat MQTT, docs/01 §2) et règles de sécurité locales du
// firmware, indépendantes du Pi (docs/06 §3) :
//   - toute commande de pompe sans `duree_s`, ou au-delà de la durée max, est refusée ;
//   - les pompes doseuses (pH-, nutriments) ont leur propre maximum, bien plus court : une
//     dose trop longue d'acide ou d'engrais ne se rattrape pas ;
//   - pompes interdites quand la cuve est vide ;
//   - le chauffage a toujours une échéance, même demandé sans `duree_s` : il s'arrête seul si
//     le contrôleur ne renouvelle pas l'ordre (docs/18 C1) ;
//   - `pwm` exige `valeur` 0..100, et seulement lui ;
//   - une commande dont le `ts` date de plus de kMaxCommandAgeS (60 s) est refusée,
//     « périmée » (docs/18 M3) : un ordre resté en file pendant une coupure ne doit pas
//     démarrer un actionneur des minutes plus tard. Sans `ts`, ou tant que l'heure NTP du
//     nœud n'est pas synchronisée, la commande n'est pas jugée (rien à comparer) ; un `off`
//     n'est jamais périmé : couper est toujours sûr. Un `ts` illisible rend la commande
//     invalide ;
//   - une commande d'une version de contrat inconnue (`v` différent de kContractVersion,
//     docs/18 M1) est refusée ; sans `v`, c'est une commande v1.
// Les actionneurs et la version viennent de contract.h, généré depuis common/mqtt.
#pragma once

#include <ArduinoJson.h>

#include <cmath>
#include <cstdint>
#include <cstring>

#include "contract.h"

namespace serre {

enum class Action { Off, On, Pwm };

constexpr int32_t kMaxCommandAgeS = 60;  // CMD_MAX_AGE_S de sim/nodes.py
constexpr int64_t kNoTs = INT64_MIN;     // commande sans `ts`

struct Command {
  Action action = Action::Off;
  float valeur = NAN;   // pwm : 0..100
  float duree_s = NAN;  // NaN : sans échéance
  int64_t ts = kNoTs;   // `ts` en secondes Unix (UTC)
};

enum class Verdict {
  Ok,
  Invalid,
  PumpWithoutDuration,
  PumpTooLong,
  TankEmpty,
  Stale,
  UnknownVersion
};

inline const char* verdictText(Verdict v) {
  switch (v) {
    case Verdict::Ok: return "ok";
    case Verdict::Invalid: return "commande invalide";
    case Verdict::PumpWithoutDuration: return "pompe sans duree_s";
    case Verdict::PumpTooLong: return "duree_s au-dela du maximum";
    case Verdict::TankEmpty: return "cuve vide";
    case Verdict::Stale: return "perimee";
    case Verdict::UnknownVersion: return "version de contrat inconnue";
  }
  return "?";
}

inline bool isPump(const char* type) { return std::strncmp(type, "pompe_", 6) == 0; }

// Pompes doseuses de la solution nutritive (kDosingActuators de contract.h).
inline bool isDosing(const char* type) {
  for (const char* d : kDosingActuators) {
    if (std::strcmp(type, d) == 0) return true;
  }
  return false;
}

// Durée max d'une commande de pompe selon son type.
inline float pumpLimitS(const char* type, float maxPumpS, float maxDoseS) {
  return isDosing(type) ? maxDoseS : maxPumpS;
}

// Jours depuis le 1970-01-01 du calendrier grégorien (algorithme de H. Hinnant).
inline int64_t daysFromCivil(int y, int m, int d) {
  y -= m <= 2;
  const int era = (y >= 0 ? y : y - 399) / 400;
  const int yoe = y - era * 400;
  const int doy = (153 * (m > 2 ? m - 3 : m + 9) + 2) / 5 + d - 1;
  const int doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return static_cast<int64_t>(era) * 146097 + doe - 719468;
}

// Lit exactement n chiffres.
inline bool readDigits(const char*& p, int n, int& out) {
  out = 0;
  for (int i = 0; i < n; ++i, ++p) {
    if (*p < '0' || *p > '9') return false;
    out = out * 10 + (*p - '0');
  }
  return true;
}

// Date ISO 8601 du contrat (pydantic `AwareDatetime`) en secondes Unix :
// AAAA-MM-JJTHH:MM:SS[.fraction](Z|±HH:MM|±HHMM). Une heure sans fuseau est refusée.
inline bool parseIsoUtc(const char* s, int64_t& out) {
  if (s == nullptr) return false;
  const char* p = s;
  int y, mo, d, h, mi, se;
  if (!readDigits(p, 4, y) || *p++ != '-' || !readDigits(p, 2, mo) || *p++ != '-' ||
      !readDigits(p, 2, d) || (*p != 'T' && *p != 't' && *p != ' ')) {
    return false;
  }
  ++p;
  if (!readDigits(p, 2, h) || *p++ != ':' || !readDigits(p, 2, mi) || *p++ != ':' ||
      !readDigits(p, 2, se)) {
    return false;
  }
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || se > 60) return false;
  if (*p == '.') {  // fraction de seconde ignorée
    ++p;
    if (*p < '0' || *p > '9') return false;
    while (*p >= '0' && *p <= '9') ++p;
  }
  int offsetS = 0;
  if (*p == 'Z' || *p == 'z') {
    ++p;
  } else if (*p == '+' || *p == '-') {
    const int sign = *p++ == '-' ? -1 : 1;
    int oh, om;
    if (!readDigits(p, 2, oh)) return false;
    if (*p == ':') ++p;
    if (!readDigits(p, 2, om) || oh > 23 || om > 59) return false;
    offsetS = sign * (oh * 3600 + om * 60);
  } else {
    return false;
  }
  if (*p != '\0') return false;
  out = daysFromCivil(y, mo, d) * 86400 + h * 3600 + mi * 60 + se - offsetS;
  return true;
}

inline Verdict parseCommand(const char* json, size_t len, Command& out) {
  JsonDocument doc;
  if (deserializeJson(doc, json, len)) return Verdict::Invalid;
  if (!doc["v"].isNull() && (!doc["v"].is<int>() || doc["v"].as<int>() != kContractVersion)) {
    return Verdict::UnknownVersion;
  }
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
  out.ts = kNoTs;
  if (!doc["ts"].isNull() && !parseIsoUtc(doc["ts"].as<const char*>(), out.ts)) {
    return Verdict::Invalid;
  }
  return Verdict::Ok;
}

// Commande trop vieille selon l'horloge du nœud (nowS, secondes Unix) : voir l'en-tête.
// clockValid : heure NTP synchronisée (Node::timeValid()).
inline Verdict checkFreshness(const Command& c, bool clockValid, int64_t nowS,
                              int32_t maxAgeS = kMaxCommandAgeS) {
  if (c.action == Action::Off || c.ts == kNoTs || !clockValid) return Verdict::Ok;
  return nowS - c.ts > maxAgeS ? Verdict::Stale : Verdict::Ok;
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
