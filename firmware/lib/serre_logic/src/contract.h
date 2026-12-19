// GÉNÉRÉ par tools/gen_firmware_tables.py depuis common/mqtt : ne pas éditer
// (make firmware-tables). Constantes du contrat MQTT (docs/01 §2) : version des
// payloads (CONTRACT_VERSION de common/mqtt/schemas.py, docs/18 M1), actionneurs et pompes
// doseuses (Actuator et Actuator.is_dosing de common/mqtt/topics.py).
#pragma once

namespace serre {

// Champ `v` publié dans chaque payload ; une commande d'une autre version est refusée.
constexpr int kContractVersion = 1;

// Les actionneurs du contrat.
constexpr const char* kActuators[] = {
    "pompe_nutri",
    "pompe_ph_down",
    "pompe_nutri_a",
    "pompe_nutri_b",
    "ventilo",
    "led",
    "brumisateur",
    "chauffage",
};

// Pompes doseuses de la solution nutritive : leur propre durée maximale (MAX_DOSE_S).
constexpr const char* kDosingActuators[] = {
    "pompe_ph_down",
    "pompe_nutri_a",
    "pompe_nutri_b",
};

}  // namespace serre
