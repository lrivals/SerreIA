"""Firmware tables generated from the MQTT contract (docs/18 M4).

`common/mqtt` is the reference: this script writes `ranges.h` (physical ranges and units of
the sensor types) and `contract.h` (contract version, actuators, dosing pumps, included by
`command.h`) in firmware/lib/serre_logic/src/. tests/test_firmware_contract.py checks that
the committed files are the generated ones.

    python -m tools.gen_firmware_tables          # write
    python -m tools.gen_firmware_tables --check  # exit code 1 if a file differs
"""

import argparse
import sys
from pathlib import Path

from common.mqtt import CONTRACT_VERSION, PHYSICAL_RANGE, Actuator

OUT = Path(__file__).resolve().parents[1] / "firmware/lib/serre_logic/src"
HEADER = (
    "// GÉNÉRÉ par tools/gen_firmware_tables.py depuis common/mqtt : ne pas éditer\n"
    "// (make firmware-tables). "
)


def _num(x: float) -> str:
    return f"{float(x):.1f}f"


def ranges_h() -> str:
    rows = [(f'"{s.value}",', _num(r.min) + ",", _num(r.max) + ",", f'"{r.unite}"')
            for s, r in PHYSICAL_RANGE.items()]  # fmt: skip
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    table = "\n".join(
        f"    {{{t:<{widths[0]}} {lo:>{widths[1]}} {hi:>{widths[2]}} {u}}},"
        for t, lo, hi, u in rows
    )
    return f"""{HEADER}Plages physiques et unités par type de capteur (docs/06 §3 :
// validation locale), celles de common/mqtt/ranges.py : une valeur hors plage est publiée
// avec `qualite: erreur`.
#pragma once

#include <cmath>
#include <cstring>

namespace serre {{

struct SensorRange {{
  const char* type;  // segment <type> du topic serre/<zone>/capteur/<type>
  float min;
  float max;
  const char* unite;
}};

// clang-format off
constexpr SensorRange kRanges[] = {{
{table}
}};
// clang-format on

inline const SensorRange* findRange(const char* type) {{
  for (const auto& r : kRanges) {{
    if (std::strcmp(r.type, type) == 0) return &r;
  }}
  return nullptr;
}}

// "ok" dans la plage, "erreur" hors plage, NaN ou type inconnu.
inline const char* quality(const char* type, float value) {{
  const SensorRange* r = findRange(type);
  if (r == nullptr || std::isnan(value)) return "erreur";
  return (value >= r->min && value <= r->max) ? "ok" : "erreur";
}}

}}  // namespace serre
"""


def _names(actuators) -> str:
    return "\n".join(f'    "{a.value}",' for a in actuators)


def contract_h() -> str:
    return f"""{HEADER}Constantes du contrat MQTT (docs/01 §2) : version des
// payloads (CONTRACT_VERSION de common/mqtt/schemas.py, docs/18 M1), actionneurs et pompes
// doseuses (Actuator et Actuator.is_dosing de common/mqtt/topics.py).
#pragma once

namespace serre {{

// Champ `v` publié dans chaque payload ; une commande d'une autre version est refusée.
constexpr int kContractVersion = {CONTRACT_VERSION};

// Les actionneurs du contrat.
constexpr const char* kActuators[] = {{
{_names(Actuator)}
}};

// Pompes doseuses de la solution nutritive : leur propre durée maximale (MAX_DOSE_S).
constexpr const char* kDosingActuators[] = {{
{_names(a for a in Actuator if a.is_dosing)}
}};

}}  // namespace serre
"""


FILES = {"ranges.h": ranges_h, "contract.h": contract_h}


def generated() -> dict[Path, str]:
    return {OUT / name: make() for name, make in FILES.items()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="compare without writing")
    args = ap.parse_args(argv)
    stale = []
    for path, text in generated().items():
        if path.exists() and path.read_text() == text:
            continue
        stale.append(path)
        if not args.check:
            path.write_text(text)
            print(f"écrit {path}")
    if args.check and stale:
        print("à régénérer (make firmware-tables) :", *stale, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
