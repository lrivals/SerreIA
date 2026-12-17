// Mode dégradé (perte MQTT > 2 min, docs/06 §3) : programme horaire minimal pour
// l'arrosage et la ventilation, en heure locale ; tout le reste à l'arrêt. Sans heure
// valide (NTP jamais synchronisé), pas de programme horaire. Les cycles de circulation NFT
// se comptent depuis la perte de MQTT et n'ont pas besoin de l'heure.
#pragma once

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

}  // namespace serre
