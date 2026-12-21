"""Leaf wetness threshold of a zone from the observations of the interface (docs/22 L6).

    python -m tools.calibrer_humectation --zone z1 [--url postgresql+psycopg://…]

Prints the error of every threshold from 80 to 95 % and the line to put in serre.yaml. Reads
only: the « Appliquer » button of the dashboard (or `POST /api/humectation/appliquer`) writes
the threshold in the database, then the configuration is published as usual.
"""

import argparse
import sys

from sqlalchemy import select

from backend.db import models as m
from backend.db.session import make_engine, make_sessions
from backend.humectation import calibrate_zone


def report(r: dict) -> str:
    lines = [
        f"{r['zone']} : {r['episodes_utilisables']} épisodes utilisables sur {r['episodes']} "
        f"({r['episodes_min']} au moins), seuil actuel {r['actuel']:g} %"
    ]
    if r["seuils"]:
        lines += ["", "seuil  erreur moyenne  erreur médiane"]
    for s in r["seuils"]:
        mark = "  <-" if s["seuil"] == r["recommande"] else ""
        lines.append(
            f"{s['seuil']:3d} %  {s['erreur_moyenne_h']:10.2f} h  {s['erreur_mediane_h']:12.2f} h"
            f"{mark}"
        )
    if r["recommande"] is None:
        lines += ["", "Pas assez d'épisodes : aucun seuil proposé."]
    else:
        lines += ["", f"risque: {{hr_humectation_zones: {{{r['zone']}: {r['recommande']}}}}}"]
        if not r["fiable"]:
            lines.append(
                "À confirmer : erreur médiane de 1 h ou plus, ou seuil au bord de la plage."
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--zone", required=True)
    parser.add_argument("--url", default=None, help="base (défaut : SERREIA_DB_URL)")
    args = parser.parse_args()
    with make_sessions(make_engine(args.url))() as s:
        serre = s.scalars(select(m.Serre)).first()
        if serre is None or s.get(m.Zone, args.zone) is None:
            sys.exit(f"zone inconnue : {args.zone}")
        print(report(calibrate_zone(s, serre, args.zone)))


if __name__ == "__main__":
    main()
