"""Substrate of a pot in the simulator (docs/22 L10): water balance in litres.

    capacity (watered, then drained) ── easily available water ── −10 kPa ── `teneur_min`

The pot receives its dripper flow while the pump runs. Above the container capacity, the excess
drains with the time constant `tau_drainage_s`; what the pores cannot hold (`saturation`) runs
off at once. The plant takes `et_max_l_h` in full sun, a tenth of it at night, and less and less
below −10 kPa. The probe reads the inverse of the curve `points` (probe %, water content), the
one `eau_sol` of serre.yaml describes: give both the same curve for a perfect calibration, or
different ones for a drifting probe.

`apport_l`, `drainage_l` and `et_l` are the totals since the start: `fraction_drainee` is the
drained share of the water brought, the quantity no sensor of the greenhouse measures.
"""

import math
from dataclasses import dataclass, field
from itertools import pairwise

NUIT = 0.1  # share of the transpiration left without light


@dataclass
class Substrat:
    volume_l: float
    debit_l_h: float  # flow of its dripper, pump at 100 %
    et_max_l_h: float  # transpiration + evaporation in full sun (800 W/m² outside)
    points: list[tuple[float, float]] = field(
        default_factory=lambda: [(20.0, 0.20), (80.0, 0.50)]
    )  # probe %, volumetric content
    capacite: float = 0.45
    teneur_10kpa: float = 0.25
    teneur_min: float = 0.10  # the plant takes nothing more
    saturation: float = 0.60  # total porosity
    tau_drainage_s: float = 600.0
    apport_l: float = 0.0
    drainage_l: float = 0.0
    et_l: float = 0.0

    def __post_init__(self):
        self.points = [(float(x), float(y)) for x, y in self.points]
        if len(self.points) < 2 or any(
            x1 <= x0 or y1 <= y0 for (x0, y0), (x1, y1) in pairwise(self.points)
        ):
            raise ValueError("substrat : points strictement croissants, deux au moins")
        if not 0 <= self.teneur_min < self.teneur_10kpa < self.capacite <= self.saturation < 1:
            raise ValueError("substrat : teneur_min < teneur_10kpa < capacite ≤ saturation")
        if self.teneur(0) > self.teneur_min or self.teneur(100) < self.capacite:
            raise ValueError("substrat : la sonde doit lire de teneur_min à capacite")
        # a probe at 100 % cannot tell more water: the pot does not hold more either
        self.saturation = min(self.saturation, self.teneur(100))

    def teneur(self, sonde: float) -> float:
        """Water content for a probe %, the end segments being extended."""
        return _interp(self.points, sonde)

    def sonde(self, teneur: float) -> float:
        """Probe % for a water content."""
        return _interp([(y, x) for x, y in self.points], teneur)

    @property
    def fraction_drainee(self) -> float:
        return self.drainage_l / self.apport_l if self.apport_l > 0 else 0.0

    def step(self, sonde: float, dt: float, rayonnement: float, pompe: float) -> float:
        """Probe % after `dt` seconds, from the one before (a forced value is thus followed)."""
        eau = self.teneur(sonde) * self.volume_l
        apport = pompe * self.debit_l_h / 3600 * dt
        lumiere = min(1.0, rayonnement / 800)
        stress = (eau / self.volume_l - self.teneur_min) / (self.teneur_10kpa - self.teneur_min)
        et = self.et_max_l_h / 3600 * dt * (NUIT + (1 - NUIT) * lumiere)
        et = min(et * min(1.0, max(0.0, stress)), eau)
        eau += apport - et
        exces = max(0.0, eau - self.capacite * self.volume_l)
        draine = exces * (1 - math.exp(-dt / self.tau_drainage_s))
        draine += max(0.0, eau - draine - self.saturation * self.volume_l)
        self.apport_l += apport
        self.et_l += et
        self.drainage_l += draine
        return self.sonde((eau - draine) / self.volume_l)


def _interp(points: list[tuple[float, float]], x: float) -> float:
    for (x0, y0), (x1, y1) in pairwise(points):  # noqa: B007
        if x <= x1:
            break
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
