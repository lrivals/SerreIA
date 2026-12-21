"""`/api/pesees` (docs/22 L10)."""

from . import Horodatage, Nombre, Sortie


class Pesee(Sortie):
    """`teneur`: volumetric water content, None without the dry mass or the volume."""

    id: int
    sec: bool
    masse_kg: Nombre
    sonde: Nombre | None
    ts: Horodatage
    teneur: Nombre | None


class EauSol(Sortie):
    points: list[tuple[Nombre, Nombre]]
    capacite: Nombre
    teneur_10kpa: Nombre
    eau_consommee_max: Nombre = 0.3
    drainage: Nombre = 0.2
    debit_l_h: Nombre | None = None


class EtalonnageSol(Sortie):
    """`eau_sol`: the curve the weighings give, None as long as `probleme` says why."""

    emplacement: str
    volume_l: Nombre | None
    sonde: Nombre | None
    actuel: EauSol | None
    pesees: list[Pesee]
    eau_sol: EauSol | None
    probleme: str | None
    ecart_max: Nombre | None
    fiable: bool
