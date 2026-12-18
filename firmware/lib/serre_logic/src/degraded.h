// Mode dégradé (docs/06 §3, docs/18 C4) : perte MQTT > 2 min, ou contrôleur absent (statut
// `serre/pi-controller/status` autre que `online` depuis plus de 2 min). Programme horaire
// minimal pour l'arrosage et la ventilation, en heure locale ; hors gel du chauffage sur la
// T° de la zone ; tout le reste à l'arrêt. Sans heure valide (NTP jamais synchronisé), pas de
// programme horaire. Les cycles de circulation NFT et le hors gel se comptent depuis l'entrée
// en mode dégradé et n'ont pas besoin de l'heure.
//
// Portage Python : sim/degraded.py, vérifié contre les mêmes vecteurs que les tests Unity
// (test/test_logic/degraded_vectors.json, docs/18 S2).
#pragma once

#include <cmath>
#include <cstddef>
#include <cstdint>

namespace serre {

struct DegradedPlan {
  const int* waterHours;
  size_t nWaterHours;
  int waterSeconds;
  int ventFromH;
  int ventToH;
  int ventMinutes;
  uint32_t cycleS = 0;    // période des cycles de circulation (0 : aucun)
  uint32_t cycleOnS = 0;  // marche au début de chaque période
};

// Pompe d'arrosage : les `waterSeconds` premières secondes des heures prévues.
inline bool degradedWater(const DegradedPlan& p, int hour, int minute, int second) {
  for (size_t i = 0; i < p.nWaterHours; ++i) {
    if (hour == p.waterHours[i] && minute * 60 + second < p.waterSeconds) return true;
  }
  return false;
}

// Ventilation : les `ventMinutes` premières minutes de chaque heure de la plage de jour.
inline bool degradedVent(const DegradedPlan& p, int hour, int minute) {
  return hour >= p.ventFromH && hour < p.ventToH && minute < p.ventMinutes;
}

// Circulation NFT : en marche au début de chaque période, dès l'entrée en mode dégradé.
inline bool degradedCycle(const DegradedPlan& p, uint32_t sinceS) {
  return p.cycleS > 0 && sinceS % p.cycleS < p.cycleOnS;
}

// --- contrôleur absent ------------------------------------------------------------------
// Le contrôleur publie son statut retenu : `online` à chaque connexion, `offline` à l'arrêt
// et en dernière volonté (edge/publisher.py). Le nœud le juge absent quand il n'a pas été
// `online` depuis plus de `limitMs` : statut `offline`, jamais reçu depuis le démarrage, ou
// inconnu parce que le nœud a lui-même perdu le broker. Un redémarrage rapide du contrôleur
// (`offline` puis `online` en quelques secondes) ne fait donc pas basculer le nœud.
struct ControllerWatch {
  bool online = false;            // dernier statut entendu
  uint32_t notOnlineSinceMs = 0;  // début de la période sans `online`

  void begin(uint32_t nowMs) {
    online = false;
    notOnlineSinceMs = nowMs;
  }
  void onStatus(bool isOnline, uint32_t nowMs) {
    if (isOnline) {
      online = true;
    } else if (online) {
      online = false;
      notOnlineSinceMs = nowMs;
    }
  }
  // Broker perdu depuis `lostAtMs` : le statut n'est plus connu depuis ce moment. À la
  // reconnexion, le statut retenu redit `online` (contrôleur présent) ou `offline`.
  void onBrokerLost(uint32_t lostAtMs) {
    if (online) {
      online = false;
      notOnlineSinceMs = lostAtMs;
    }
  }
  bool lost(uint32_t nowMs, uint32_t limitMs) const {
    return !online && nowMs - notOnlineSinceMs > limitMs;
  }
};

// --- hors gel ---------------------------------------------------------------------------
// Chauffage si la T° de la zone passe sous `belowC`, arrêt à `belowC + hysteresisC`. La
// marche continue est bornée à `maxOnS`, suivie d'un arrêt forcé de `restS` : une sonde
// figée basse ne fait pas chauffer sans fin. T° inconnue (NaN : jamais reçue ou trop
// vieille) : arrêt, comme le contrôleur (docs/18 C1).
struct FrostPlan {
  float belowC;
  float hysteresisC;
  uint32_t maxOnS;
  uint32_t restS;
};

struct FrostState {
  bool on = false;
  bool resting = false;  // arrêt forcé après une marche de `maxOnS`
  uint32_t sinceS = 0;   // dernier changement (secondes depuis l'entrée en mode dégradé)
};

// Un pas, à l'instant `nowS` (secondes depuis l'entrée en mode dégradé, croissant) : rend
// l'état voulu du chauffage. `s` repart de FrostState{} à chaque entrée en mode dégradé.
inline bool frostStep(const FrostPlan& p, FrostState& s, float tempC, uint32_t nowS) {
  if (s.on) {
    if (nowS - s.sinceS >= p.maxOnS) {
      s = FrostState{false, true, nowS};
    } else if (std::isnan(tempC) || tempC >= p.belowC + p.hysteresisC) {
      s = FrostState{false, false, nowS};
    }
    return s.on;
  }
  if (s.resting) {
    if (nowS - s.sinceS < p.restS) return false;
    s.resting = false;
  }
  if (!std::isnan(tempC) && tempC < p.belowC) s = FrostState{true, false, nowS};
  return s.on;
}

// --- valeurs reçues par MQTT ------------------------------------------------------------
// Niveau de cuve, T° de la zone : oubliés (NaN) au-delà de `maxAgeMs` après réception.
inline float freshValue(float value, uint32_t receivedMs, uint32_t nowMs, uint32_t maxAgeMs) {
  return nowMs - receivedMs > maxAgeMs ? NAN : value;
}

}  // namespace serre
