// Logique pure des nœuds, sur le PC : pio test -e native

#include <ArduinoJson.h>
#include <unity.h>

#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "command.h"
#include "degraded.h"
#include "ld2450.h"
#include "ranges.h"
#include "soil.h"

using namespace serre;

void setUp() {}
void tearDown() {}

// --- plages ---------------------------------------------------------------------------

void test_quality() {
  TEST_ASSERT_EQUAL_STRING("ok", quality("temperature", 23.4f));
  TEST_ASSERT_EQUAL_STRING("erreur", quality("temperature", 90.0f));
  TEST_ASSERT_EQUAL_STRING("erreur", quality("ph", NAN));
  TEST_ASSERT_EQUAL_STRING("erreur", quality("inconnu", 1.0f));
  TEST_ASSERT_EQUAL_STRING("hPa", findRange("pression")->unite);
}

// --- radar HLK-LD2450 -----------------------------------------------------------------

std::vector<uint8_t> frame(int targets) {
  std::vector<uint8_t> f = {0xAA, 0xFF, 0x03, 0x00};
  for (int i = 0; i < 3; ++i) {
    if (i < targets) {
      // X = -782 mm (bit 15 à 0 : négatif), Y = +1713 mm (bit 15 à 1), vitesse -16, rés. 320
      const uint8_t t[8] = {0x0E, 0x03, 0xB1, 0x86, 0x10, 0x00, 0x40, 0x01};
      f.insert(f.end(), t, t + 8);
    } else {
      f.insert(f.end(), 8, 0x00);
    }
  }
  f.push_back(0x55);
  f.push_back(0xCC);
  return f;
}

int feedAll(Ld2450Parser& p, const std::vector<uint8_t>& bytes) {
  int frames = 0;
  for (uint8_t b : bytes) frames += p.feed(b);
  return frames;
}

void test_ld2450_counts_targets() {
  Ld2450Parser p;
  TEST_ASSERT_EQUAL(1, feedAll(p, frame(2)));
  TEST_ASSERT_EQUAL(2, p.count());
  TEST_ASSERT_EQUAL(-782, p.target(0).x_mm);
  TEST_ASSERT_EQUAL(1713, p.target(0).y_mm);
  TEST_ASSERT_EQUAL(1, feedAll(p, frame(0)));
  TEST_ASSERT_EQUAL(0, p.count());
}

void test_ld2450_resyncs_on_garbage_and_rejects_bad_footer() {
  Ld2450Parser p;
  std::vector<uint8_t> bytes = {0x12, 0xAA, 0x00, 0xAA};  // faux départs
  auto f = frame(3);
  bytes.insert(bytes.end(), f.begin(), f.end());
  TEST_ASSERT_EQUAL(1, feedAll(p, bytes));
  TEST_ASSERT_EQUAL(3, p.count());
  auto bad = frame(1);
  bad[29] = 0x00;
  TEST_ASSERT_EQUAL(0, feedAll(p, bad));
  TEST_ASSERT_EQUAL(3, p.count());  // inchangé
}

// --- commandes ------------------------------------------------------------------------

Verdict parse(const char* json, Command& c) { return parseCommand(json, std::strlen(json), c); }

void test_parse_command() {
  Command c;
  TEST_ASSERT_EQUAL(Verdict::Ok,
                    parse(R"({"ts":"2026-10-12T14:05:00Z","action":"on","valeur":null,)"
                          R"("duree_s":30,"source":"controller","raison":"dec-1 | pH"})", c));
  TEST_ASSERT_TRUE(c.action == Action::On);
  TEST_ASSERT_EQUAL_FLOAT(30.0f, c.duree_s);
  TEST_ASSERT_EQUAL(Verdict::Ok, parse(R"({"action":"pwm","valeur":40})", c));
  TEST_ASSERT_EQUAL_FLOAT(0.4f, level(c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"action":"pwm"})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"action":"on","valeur":50})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"action":"pwm","valeur":120})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"action":"on","duree_s":0})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"action":"marche"})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse("pas du json", c));
}

void test_parse_command_ts() {
  Command c;
  TEST_ASSERT_EQUAL(Verdict::Ok, parse(R"({"ts":"2026-10-12T14:05:00Z","action":"off"})", c));
  TEST_ASSERT_EQUAL_INT64(1791813900, c.ts);
  // Formats de pydantic : fraction de seconde, décalage horaire.
  TEST_ASSERT_EQUAL(Verdict::Ok,
                    parse(R"({"ts":"2026-10-12T14:05:00.123456Z","action":"off"})", c));
  TEST_ASSERT_EQUAL_INT64(1791813900, c.ts);
  TEST_ASSERT_EQUAL(Verdict::Ok,
                    parse(R"({"ts":"2026-10-12T16:05:00+02:00","action":"off"})", c));
  TEST_ASSERT_EQUAL_INT64(1791813900, c.ts);
  TEST_ASSERT_EQUAL(Verdict::Ok, parse(R"({"ts":"2026-10-12T13:05:00-0100","action":"off"})", c));
  TEST_ASSERT_EQUAL_INT64(1791813900, c.ts);
  int64_t s = 0;
  TEST_ASSERT_TRUE(parseIsoUtc("1970-01-01T00:00:00Z", s));
  TEST_ASSERT_EQUAL_INT64(0, s);
  TEST_ASSERT_TRUE(parseIsoUtc("2024-02-29T23:59:59Z", s));  // année bissextile
  TEST_ASSERT_EQUAL_INT64(1709251199, s);
  TEST_ASSERT_EQUAL(Verdict::Ok, parse(R"({"action":"on"})", c));  // sans ts : permis
  TEST_ASSERT_TRUE(c.ts == kNoTs);
  // ts illisible ou sans fuseau : commande invalide.
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"ts":"2026-10-12T14:05:00","action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"ts":"hier","action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"ts":1791813900,"action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"ts":"2026-13-12T14:05:00Z","action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::Invalid, parse(R"({"ts":"2026-10-12T14:05:00Zx","action":"on"})", c));
}

// docs/18 M1 : sans `v`, une commande v1 ; une autre version est refusée.
void test_command_version() {
  Command c;
  TEST_ASSERT_EQUAL(Verdict::Ok, parse(R"({"v":1,"action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::Ok, parse(R"({"action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::UnknownVersion, parse(R"({"v":2,"action":"on"})", c));
  TEST_ASSERT_EQUAL(Verdict::UnknownVersion, parse(R"({"v":"1","action":"on"})", c));
  TEST_ASSERT_EQUAL_STRING("version de contrat inconnue", verdictText(Verdict::UnknownVersion));
}

void test_stale_command() {
  const int64_t now = 1791813900;  // 2026-10-12T14:05:00Z
  Command c;
  parse(R"({"ts":"2026-10-12T14:04:00Z","action":"on","duree_s":30})", c);  // 60 s
  TEST_ASSERT_EQUAL(Verdict::Ok, checkFreshness(c, true, now));
  parse(R"({"ts":"2026-10-12T14:03:59Z","action":"on","duree_s":30})", c);  // 61 s
  TEST_ASSERT_EQUAL(Verdict::Stale, checkFreshness(c, true, now));
  TEST_ASSERT_EQUAL_STRING("perimee", verdictText(Verdict::Stale));
  TEST_ASSERT_EQUAL(Verdict::Ok, checkFreshness(c, false, now));  // heure non synchronisée
  parse(R"({"ts":"2026-10-12T14:03:59Z","action":"pwm","valeur":50})", c);
  TEST_ASSERT_EQUAL(Verdict::Stale, checkFreshness(c, true, now));
  parse(R"({"ts":"2026-10-12T13:00:00Z","action":"off"})", c);  // off : toujours appliqué
  TEST_ASSERT_EQUAL(Verdict::Ok, checkFreshness(c, true, now));
  parse(R"({"action":"on","duree_s":30})", c);  // sans ts : non jugée
  TEST_ASSERT_EQUAL(Verdict::Ok, checkFreshness(c, true, now));
  parse(R"({"ts":"2026-10-12T14:10:00Z","action":"on","duree_s":30})", c);  // nœud en retard
  TEST_ASSERT_EQUAL(Verdict::Ok, checkFreshness(c, true, now));
}

void test_pump_safety() {
  Command c;
  parse(R"({"action":"on"})", c);
  TEST_ASSERT_EQUAL(Verdict::PumpWithoutDuration, checkCommand("pompe_nutri", c, 300, false));
  TEST_ASSERT_EQUAL(Verdict::Ok, checkCommand("ventilo", c, 300, false));
  parse(R"({"action":"on","duree_s":600})", c);
  TEST_ASSERT_EQUAL(Verdict::PumpTooLong, checkCommand("pompe_ph_down", c, 300, false));
  parse(R"({"action":"on","duree_s":30})", c);
  TEST_ASSERT_EQUAL(Verdict::TankEmpty, checkCommand("pompe_nutri_a", c, 300, true));
  TEST_ASSERT_EQUAL(Verdict::Ok, checkCommand("pompe_nutri_a", c, 300, false));
  parse(R"({"action":"off"})", c);
  TEST_ASSERT_EQUAL(Verdict::Ok, checkCommand("pompe_nutri", c, 300, true));  // off toujours
}

void test_dosing_limit() {
  TEST_ASSERT_EQUAL_FLOAT(30.0f, pumpLimitS("pompe_ph_down", 1800, 30));
  TEST_ASSERT_EQUAL_FLOAT(30.0f, pumpLimitS("pompe_nutri_a", 1800, 30));
  TEST_ASSERT_EQUAL_FLOAT(30.0f, pumpLimitS("pompe_nutri_b", 1800, 30));
  TEST_ASSERT_EQUAL_FLOAT(1800.0f, pumpLimitS("pompe_nutri", 1800, 30));
  for (const char* a : kActuators) TEST_ASSERT_TRUE(!isDosing(a) || isPump(a));
  Command c;
  parse(R"({"action":"on","duree_s":900})", c);  // cycle NFT : permis ; dose d'acide : non
  TEST_ASSERT_EQUAL(Verdict::Ok,
                    checkCommand("pompe_nutri", c, pumpLimitS("pompe_nutri", 1800, 30), false));
  TEST_ASSERT_EQUAL(Verdict::PumpTooLong,
                    checkCommand("pompe_ph_down", c, pumpLimitS("pompe_ph_down", 1800, 30), false));
}

void test_heating_deadline() {
  Command c;
  parse(R"({"action":"on"})", c);  // sans durée : bornée quand même
  TEST_ASSERT_EQUAL_FLOAT(7200.0f, effectiveDuration("chauffage", c, 7200));
  TEST_ASSERT_TRUE(std::isnan(effectiveDuration("ventilo", c, 7200)));
  parse(R"({"action":"on","duree_s":1800})", c);
  TEST_ASSERT_EQUAL_FLOAT(1800.0f, effectiveDuration("chauffage", c, 7200));
  parse(R"({"action":"on","duree_s":90000})", c);
  TEST_ASSERT_EQUAL_FLOAT(7200.0f, effectiveDuration("chauffage", c, 7200));
  parse(R"({"action":"off"})", c);
  TEST_ASSERT_TRUE(std::isnan(effectiveDuration("chauffage", c, 7200)));

  const uint32_t until = deadlineMs(1000, 7200);
  TEST_ASSERT_FALSE(expired(1000 + 7199000u, until));
  TEST_ASSERT_TRUE(expired(1000 + 7200000u, until));
  TEST_ASSERT_FALSE(expired(5000, deadlineMs(1000, NAN)));  // sans échéance
  // millis() repasse par zéro avant l'échéance
  const uint32_t late = deadlineMs(UINT32_MAX - 1000u, 10);
  TEST_ASSERT_FALSE(expired(UINT32_MAX, late));
  TEST_ASSERT_TRUE(expired(9500, late));
  TEST_ASSERT_NOT_EQUAL(0u, deadlineMs(UINT32_MAX - 999u, 1));  // 0 veut dire « aucune »
}

// --- mode dégradé, sondes de sol ------------------------------------------------------

void test_degraded_plan() {
  const int hours[] = {7, 13, 19};
  const DegradedPlan p = {hours, 3, 30, 10, 18, 10};
  TEST_ASSERT_TRUE(degradedWater(p, 13, 0, 10));
  TEST_ASSERT_FALSE(degradedWater(p, 13, 0, 40));
  TEST_ASSERT_FALSE(degradedWater(p, 14, 0, 0));
  TEST_ASSERT_TRUE(degradedVent(p, 11, 5));
  TEST_ASSERT_FALSE(degradedVent(p, 11, 15));
  TEST_ASSERT_FALSE(degradedVent(p, 22, 0));
}

void test_degraded_cycle() {
  const int hours[] = {7};
  const DegradedPlan nft = {hours, 1, 0, 10, 18, 10, 1800, 900};
  TEST_ASSERT_TRUE(degradedCycle(nft, 0));  // dès la perte : les racines n'attendent pas
  TEST_ASSERT_TRUE(degradedCycle(nft, 899));
  TEST_ASSERT_FALSE(degradedCycle(nft, 900));
  TEST_ASSERT_FALSE(degradedCycle(nft, 1799));
  TEST_ASSERT_TRUE(degradedCycle(nft, 1800));
  TEST_ASSERT_FALSE(degradedWater(nft, 7, 0, 0));  // 0 s : pas d'arrosage horaire
  const DegradedPlan soil = {hours, 1, 30, 10, 18, 10};
  TEST_ASSERT_FALSE(degradedCycle(soil, 0));  // pas de cycle en terre
}

// --- vecteurs partagés avec le simulateur (docs/18 S2) ----------------------------------
// degraded_vectors.json, à côté de ce fichier, est aussi lu par tests/test_sim_degraded.py :
// sim/degraded.py doit donner les mêmes réponses que degraded.h.

JsonDocument vectors;

bool loadVectors() {
  std::string dir = __FILE__;
  dir = dir.substr(0, dir.find_last_of("/\\") + 1);
  for (const std::string path : {dir + "degraded_vectors.json",
                                 std::string("test/test_logic/degraded_vectors.json")}) {
    FILE* f = fopen(path.c_str(), "rb");
    if (f == nullptr) continue;
    std::string text;
    char buf[4096];
    for (size_t n; (n = fread(buf, 1, sizeof buf, f)) > 0;) text.append(buf, n);
    fclose(f);
    return !deserializeJson(vectors, text);
  }
  return false;
}

struct Plan {
  std::vector<int> hours;
  DegradedPlan p;
};

Plan plan(const char* name) {
  JsonObject j = vectors["plans"][name];
  Plan out;
  for (int h : j["water_hours"].as<JsonArray>()) out.hours.push_back(h);
  out.p = {nullptr, 0, j["water_s"], j["vent_from_h"], j["vent_to_h"], j["vent_min"],
           j["cycle_s"], j["cycle_on_s"]};
  out.p.waterHours = out.hours.data();
  out.p.nWaterHours = out.hours.size();
  return out;
}

float temperature(JsonVariant v) { return v.isNull() ? NAN : v.as<float>(); }

void test_vectors_loaded() {
  TEST_ASSERT_TRUE_MESSAGE(loadVectors(), "degraded_vectors.json introuvable ou illisible");
}

void test_vectors_schedule() {
  for (JsonArray c : vectors["water"].as<JsonArray>()) {
    const Plan p = plan(c[0]);
    TEST_ASSERT_EQUAL(c[4].as<bool>(), degradedWater(p.p, c[1], c[2], c[3]));
  }
  for (JsonArray c : vectors["vent"].as<JsonArray>()) {
    const Plan p = plan(c[0]);
    TEST_ASSERT_EQUAL(c[3].as<bool>(), degradedVent(p.p, c[1], c[2]));
  }
  for (JsonArray c : vectors["cycle"].as<JsonArray>()) {
    const Plan p = plan(c[0]);
    TEST_ASSERT_EQUAL(c[2].as<bool>(), degradedCycle(p.p, c[1].as<uint32_t>()));
  }
}

void test_vectors_frost() {
  JsonObject j = vectors["frost"]["plan"];
  const FrostPlan p = {j["below_c"], j["hysteresis_c"], j["max_on_s"], j["rest_s"]};
  int n = 0;
  for (JsonObject seq : vectors["frost"]["sequences"].as<JsonArray>()) {
    FrostState s;
    for (JsonArray step : seq["steps"].as<JsonArray>()) {
      const bool got = frostStep(p, s, temperature(step[1]), step[0].as<uint32_t>());
      TEST_ASSERT_EQUAL_MESSAGE(step[2].as<bool>(), got, seq["nom"].as<const char*>());
      ++n;
    }
  }
  TEST_ASSERT_GREATER_THAN(10, n);
}

void test_vectors_controller() {
  const uint32_t limit = vectors["controller"]["limit_ms"];
  int n = 0;
  for (JsonObject seq : vectors["controller"]["sequences"].as<JsonArray>()) {
    ControllerWatch w;
    w.begin(seq["begin_ms"].as<uint32_t>());
    for (JsonArray e : seq["events"].as<JsonArray>()) {
      const std::string kind = e[0].as<const char*>();
      const uint32_t t = e[1].as<uint32_t>();
      if (kind == "status") w.onStatus(e[2].as<bool>(), t);
      if (kind == "broker_lost") w.onBrokerLost(e[2].as<uint32_t>());
      if (kind == "sante") w.onSante(e[2].as<uint32_t>(), t);
      if (kind == "check") {
        TEST_ASSERT_EQUAL_MESSAGE(e[2].as<bool>(), w.lost(t, limit), seq["nom"].as<const char*>());
        ++n;
      }
    }
  }
  TEST_ASSERT_GREATER_THAN(20, n);
}

void test_vectors_fresh() {
  const uint32_t maxAge = vectors["fresh"]["max_age_ms"];
  for (JsonArray c : vectors["fresh"]["cases"].as<JsonArray>()) {
    const float got = freshValue(c[0], c[1].as<uint32_t>(), c[2].as<uint32_t>(), maxAge);
    if (c[3].isNull()) {
      TEST_ASSERT_TRUE(std::isnan(got));
    } else {
      TEST_ASSERT_EQUAL_FLOAT(c[3].as<float>(), got);
    }
  }
}

void test_soil_percent() {
  TEST_ASSERT_EQUAL_FLOAT(0.0f, soilPercent(2600, 2600, 1100));
  TEST_ASSERT_EQUAL_FLOAT(100.0f, soilPercent(1100, 2600, 1100));
  TEST_ASSERT_EQUAL_FLOAT(50.0f, soilPercent(1850, 2600, 1100));
  TEST_ASSERT_EQUAL_FLOAT(0.0f, soilPercent(2650, 2600, 1100));  // légère dérive bornée
  TEST_ASSERT_EQUAL_STRING("erreur", quality("humidite_sol", soilPercent(3000, 2600, 1100)));
  TEST_ASSERT_EQUAL_STRING("erreur", quality("humidite_sol", soilPercent(1000, 1000, 2000)));
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_quality);
  RUN_TEST(test_ld2450_counts_targets);
  RUN_TEST(test_ld2450_resyncs_on_garbage_and_rejects_bad_footer);
  RUN_TEST(test_parse_command);
  RUN_TEST(test_parse_command_ts);
  RUN_TEST(test_command_version);
  RUN_TEST(test_stale_command);
  RUN_TEST(test_pump_safety);
  RUN_TEST(test_dosing_limit);
  RUN_TEST(test_heating_deadline);
  RUN_TEST(test_degraded_plan);
  RUN_TEST(test_degraded_cycle);
  RUN_TEST(test_vectors_loaded);
  RUN_TEST(test_vectors_schedule);
  RUN_TEST(test_vectors_frost);
  RUN_TEST(test_vectors_controller);
  RUN_TEST(test_vectors_fresh);
  RUN_TEST(test_soil_percent);
  return UNITY_END();
}
