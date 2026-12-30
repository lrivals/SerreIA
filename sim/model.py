"""Greenhouse zone model (docs/06 §5): first order thermal model and simplified HR, CO₂,
light, soil moisture, pH, EC, water temperature and tank level dynamics.

`ZoneModel.step(t, dt, weather, actuators)` takes the actuator levels in 0..1 (on = 1,
pwm = valeur / 100) and returns nothing; `readings()` gives the true values (the nodes add
the sensor noise). The same API serves as the environment of level 3 (MPC / RL) later.

Deux modèles (`MODELES`, `--modele` du simulateur, docs/16 §2, docs/18 S3) :
- `simple` (`ZoneModel`, défaut) : l'HR se relaxe vers un équilibre empirique, les
  actionneurs agissent sans retard. Les attendus des scénarios sont écrits pour lui.
- `physique` (`ZoneModelPhysique`) : l'état d'humidité est l'humidité absolue (g/m³),
  conservée quand la T° change, et l'HR en est déduite (Magnus-Tetens) ; la brumisation
  n'ajoute que l'eau que l'air peut évaporer et refroidit d'autant (chaleur latente) ; la
  ventilation et les fuites échangent de l'humidité absolue avec l'extérieur ; la
  transpiration suit le VPD et la lumière ; au-dessus de la saturation l'eau condense et
  réchauffe l'air. Le ventilateur met `retard_ventilo_s` à atteindre sa consigne (rampe), le
  chauffage suit la sienne avec l'inertie `inertie_chauffage_s` (1er ordre : il chauffe
  encore après l'arrêt). La cuve s'évapore (pression de vapeur à la T° de l'eau moins celle
  de l'air), ce qui concentre l'EC ; un flotteur d'appoint (`appoint_flotteur_bas` > 0) la
  remplit d'eau claire, ce qui la dilue. L'appoint manuel est un forçage `niveau_cuve`.
  Parois et LED (docs/22 L13) : l'air perd sa chaleur vers la paroi (`t_paroi`), qui la cède
  à l'extérieur et, par nuit claire, rayonne vers le ciel : elle passe alors sous la T°
  extérieure. Sous le point de rosée de l'air, elle condense de l'eau (`condensation_paroi`),
  ce qui assèche l'air et la réchauffe ; l'eau s'écoule, elle ne se réévapore pas. Les LED
  chauffent l'air de la part de leur puissance qui n'est pas du PAR, avec l'inertie du
  luminaire. La perte totale vers l'extérieur reste celle de `tau_s`.
Les deux acceptent un `substrats` par emplacement (docs/22 L10, `sim/substrat.py`) : bilan d'eau
du pot en litres et drainage, à la place du % de sol qui sèche à taux constant.
Les deux exposent `vpd` (kPa) et `humidite_absolue` (g/m³) dans leur état : le contrat MQTT
n'a pas de mesure VPD (le contrôleur la calcule depuis T° et HR, `edge/controller/psychro.py`).
"""

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from common.mqtt import Actuator, SensorType

from .substrat import Substrat
from .weather import WeatherState

LUX_PER_WM2 = 120.0  # daylight: ~120 lx per W/m² of global radiation
LUX_TO_PPFD = 0.0185
CHALEUR_LATENTE_J_G = 2450.0  # vaporisation de l'eau vers 20 °C
_M_EAU, _R = 18.015, 8.314  # g/mol, J/(mol K)
PAR_UMOL_J = 4.57  # µmol de photons PAR par joule (lumière blanche)
CP_AIR_J_M3_K = 1200.0  # chaleur volumique de l'air
LEWIS = 0.93  # Le^(2/3) de la vapeur d'eau dans l'air : échange de masse / échange de chaleur


def p_sat(t: float) -> float:
    """Pression de vapeur saturante (kPa) à t °C, Magnus-Tetens sur l'eau liquide."""
    return 0.6108 * math.exp(17.27 * t / (t + 237.3))


def humidite_absolue(t: float, hr: float) -> float:
    """Humidité absolue (g d'eau par m³ d'air) à t °C et hr % (gaz parfait)."""
    return p_sat(t) * 1000 * hr / 100 * _M_EAU / (_R * (t + 273.15))


def hr_de(t: float, ha: float) -> float:
    """HR (%) d'un air à t °C contenant ha g/m³ (100 % et plus : saturé)."""
    return 100 * ha / humidite_absolue(t, 100.0)


def point_rosee(ha: float) -> float:
    """T° (°C) à laquelle un air contenant ha g/m³ est saturé (bissection)."""
    bas, haut = -40.0, 60.0
    for _ in range(40):
        t = (bas + haut) / 2
        bas, haut = (t, haut) if humidite_absolue(t, 100.0) < ha else (bas, t)
    return haut


def vpd(t: float, hr: float) -> float:
    """Déficit de pression de vapeur (kPa) de l'air à t °C et hr %."""
    return p_sat(t) * (1 - min(100.0, max(0.0, hr)) / 100)


@dataclass
class ZoneParams:
    emplacements: list[str] = field(default_factory=list)  # soil probes (terre / substrat)
    hydro: bool = False
    tau_s: float = 1800.0  # thermal time constant, closed greenhouse
    transmission: float = 0.7  # cover
    hausse_soleil: float = 15.0  # °C of steady excess at 800 W/m²
    hausse_chauffage: float = 10.0  # °C of steady excess, heater at 100 %
    tau_ventilation_s: float = 300.0  # air renewal, fan at 100 %
    tau_hr_s: float = 1200.0
    transpiration: float = 15.0  # % HR added by the plants at equilibrium
    brumisation_pct_s: float = 0.05  # % HR per second of misting
    ppfd_led: float = 450.0  # LED at 100 %
    arrosage_pct_s: float = 0.25  # soil moisture % per second of watering
    sechage_pct_jour: float = 8.0
    ph_derive_jour: float = 0.15
    ph_down_par_s: float = 0.02
    ec_conso_jour: float = 0.12
    ec_par_s: float = 0.004  # per second of A (and of B)
    niveau_conso_jour: float = 3.0  # % of the tank per day (uptake + evaporation)
    fuseau: str = "Europe/Paris"
    visites_par_jour: float = 3.0
    intrusions_par_jour: float = 0.1  # animals at night…
    # Modèle physique seulement (`--modele physique`, docs/18 S3) ; `tau_hr_s` y est le
    # renouvellement de l'air par les fuites (serre fermée) pour l'humidité absolue
    capacite_thermique_j_m3_k: float = 3600.0  # air + feuilles + surfaces (~3 × l'air seul)
    transpiration_g_m3_h_kpa: float = 10.0  # plein soleil, par kPa de VPD
    transpiration_nuit: float = 0.15  # part de la transpiration de jour, stomates fermés
    brumisation_g_m3_s: float = 0.01  # eau pulvérisée par les buses à 100 %
    retard_ventilo_s: float = 10.0  # rampe du ventilateur de 0 à 100 %
    inertie_chauffage_s: float = 300.0  # constante de temps du chauffage (montée et arrêt)
    evaporation_cuve_pct_jour_kpa: float = 2.0  # % de la cuve par jour et par kPa d'écart
    appoint_flotteur_bas: float = 0.0  # % : le flotteur ouvre l'eau en dessous (0 : aucun)
    appoint_flotteur_haut: float = 85.0  # % : et la referme au-dessus
    appoint_pct_min: float = 2.0  # débit de l'appoint, % de la cuve par minute
    # Parois (docs/22 L13). Échange air-paroi de `2020-katzin#009` ; les autres valeurs sont
    # des ordres de grandeur pour un petit tunnel, à caler sur des nuits fermées réelles.
    surface_paroi_m2_m3: float = 2.0  # surface de couverture par m³ d'air (0 : pas de condensation)
    echange_paroi_air: float = 3.5  # W/(m² K)
    echange_paroi_ext: float = 15.0  # W/(m² K), vent et conduction
    echange_paroi_ciel: float = 2.0  # W/(m² K), rayonnement net vers le ciel, la nuit
    ecart_ciel_clair: float = 20.0  # K entre l'air extérieur et un ciel sans nuage
    inertie_paroi_s: float = 300.0
    # LED : chaleur vers l'air = puissance × (1 − part PAR)
    puissance_led_w: float = 240.0  # comme `puissance_w` de serre.yaml
    led_umol_j: float = 2.5  # efficacité de la fiche constructeur
    inertie_led_s: float = 1800.0  # le luminaire met ~30 min à chauffer (`2020-katzin#012.0`)
    deperdition_w_k: float = 150.0  # U × A : 1500 W de chauffage pour 10 °C d'écart
    # Pots en bilan d'eau (docs/22 L10), par emplacement ; les autres gardent le modèle en %
    substrats: dict[str, Substrat] = field(default_factory=dict)

    def __post_init__(self):
        if unknown := set(self.substrats) - set(self.emplacements):
            raise ValueError(f"substrats : emplacements inconnus {sorted(unknown)}")
        self.substrats = {  # a copy: the totals of a run stay in its own model
            e: replace(s) if isinstance(s, Substrat) else Substrat(**s)
            for e, s in self.substrats.items()
        }


class ZoneModel:
    def __init__(
        self, zone: str, params: ZoneParams | None = None, seed: int = 0, t0: float = 18.0
    ):
        self.zone, self.p = zone, params or ZoneParams()
        if self.p.substrats:  # its own copy: the pots carry the totals of the run
            self.p = replace(self.p)
        self.rng = np.random.default_rng(seed)
        self.t, self.hr, self.co2 = t0, 70.0, 420.0
        self.lux = 0.0
        self.soil = {e: 55.0 + 10 * self.rng.random() for e in self.p.emplacements}
        self._soil_rate = {e: 0.8 + 0.4 * self.rng.random() for e in self.p.emplacements}
        for e, s in self.p.substrats.items():  # watered, then drained
            self.soil[e] = s.sonde(s.capacite)
        self.ph, self.ec, self.t_eau, self.niveau = 6.0, 1.3, t0, 80.0
        self.presence, self._presence_until = 0, None
        self.pression = 1013.0
        self.t_ext = t0

    @property
    def vpd(self) -> float:
        """VPD (kPa) de l'air de la zone (T° de l'air, faute de T° de feuille)."""
        return vpd(self.t, self.hr)

    @property
    def humidite_absolue(self) -> float:
        """Humidité absolue (g/m³) de l'air de la zone."""
        return humidite_absolue(self.t, self.hr)

    def step(self, t: datetime, dt: float, w: WeatherState, act: dict[str, float]) -> None:
        self.t_ext, self.pression = w.t_ext, w.pression
        vent, heat = self._actionneurs(act, dt)
        rad = w.rayonnement * self.p.transmission
        self._climat(dt, w, rad, vent, heat, act.get(Actuator.BRUMISATEUR, 0.0))
        self._co2_lumiere_sol(dt, w, rad, vent, act)
        if self.p.hydro:
            self._hydro(dt, act)
        self._step_presence(t, dt)

    def _actionneurs(self, act: dict[str, float], dt: float) -> tuple[float, float]:
        """Niveaux effectifs (moyens sur le pas) du ventilateur et du chauffage : sans retard."""
        return act.get(Actuator.VENTILO, 0.0), act.get(Actuator.CHAUFFAGE, 0.0)

    def _climat(
        self, dt: float, w: WeatherState, rad: float, vent: float, heat: float, mist: float
    ) -> None:
        p, rng = self.p, self.rng
        k_sun = p.hausse_soleil / (800 * p.transmission)
        dT = (
            (w.t_ext - self.t) / p.tau_s
            + k_sun * rad / p.tau_s
            + heat * p.hausse_chauffage / p.tau_s
            - vent * (self.t - w.t_ext) / p.tau_ventilation_s
        )
        self.t += dT * dt + 0.02 * math.sqrt(dt / 10) * rng.standard_normal()

        hr_eq = min(99.0, max(20.0, w.hr_ext + p.transpiration - 2.5 * (self.t - w.t_ext)))
        dhr = (
            (hr_eq - self.hr) / p.tau_hr_s
            + mist * p.brumisation_pct_s
            - vent * (self.hr - w.hr_ext) / p.tau_ventilation_s
        )
        self.hr = min(100.0, max(5.0, self.hr + dhr * dt + 0.05 * rng.standard_normal()))

    def _co2_lumiere_sol(
        self, dt: float, w: WeatherState, rad: float, vent: float, act: dict[str, float]
    ) -> None:
        p = self.p
        led = act.get(Actuator.LED, 0.0)
        pump = act.get(Actuator.POMPE_NUTRI, 0.0)
        photo = 0.03 * min(1.0, rad / 400)
        dco2 = (
            (420 - self.co2) / 7200
            - photo
            + 0.004
            + 0.02 * self.presence
            - vent * (self.co2 - 420) / p.tau_ventilation_s
        )
        self.co2 = max(300.0, self.co2 + dco2 * dt)

        self.lux = rad * LUX_PER_WM2 + led * p.ppfd_led / LUX_TO_PPFD

        dry = p.sechage_pct_jour / 86400 * (0.5 + min(1.5, w.rayonnement / 600)) * dt
        for e in self.soil:
            if e in p.substrats:
                self.soil[e] = p.substrats[e].step(self.soil[e], dt, w.rayonnement, pump)
                continue
            wet = pump * p.arrosage_pct_s * self._soil_rate[e] * dt
            self.soil[e] = min(100.0, max(0.0, self.soil[e] - dry * self._soil_rate[e] + wet))

    def _hydro(self, dt: float, act: dict[str, float]) -> None:
        p = self.p
        pump = act.get(Actuator.POMPE_NUTRI, 0.0)
        day = dt / 86400
        self.ph += (
            p.ph_derive_jour * day - act.get(Actuator.POMPE_PH_DOWN, 0.0) * p.ph_down_par_s * dt
        )
        self.ec += (
            -p.ec_conso_jour * day
            + (act.get(Actuator.POMPE_NUTRI_A, 0.0) + act.get(Actuator.POMPE_NUTRI_B, 0.0))
            * p.ec_par_s
            * dt
        )
        self.ec = max(0.0, self.ec)
        self.niveau = max(0.0, self.niveau - p.niveau_conso_jour * day * (0.5 + pump))
        self.t_eau += (self.t - self.t_eau) / (3 * 3600) * dt

    def _step_presence(self, t: datetime, dt: float) -> None:
        if self._presence_until is not None:
            if t >= self._presence_until:
                self.presence, self._presence_until = 0, None
            return
        local_h = t.astimezone(ZoneInfo(self.p.fuseau)).hour
        day = 8 <= local_h < 19
        rate = (self.p.visites_par_jour / 11 if day else self.p.intrusions_par_jour / 13) / 3600
        if self.rng.random() < rate * dt:
            self.presence = int(self.rng.integers(1, 3)) if day else 1
            minutes = self.rng.uniform(5, 20) if day else self.rng.uniform(1, 5)
            self._presence_until = t + timedelta(minutes=minutes)

    def readings(self) -> dict[tuple[SensorType, str | None], float]:
        """True values per (sensor type, emplacement)."""
        out = {
            (SensorType.TEMPERATURE, None): self.t,
            (SensorType.TEMPERATURE_EXT, None): self.t_ext,
            (SensorType.HUMIDITE, None): self.hr,
            (SensorType.CO2, None): self.co2,
            (SensorType.LUX, None): self.lux,
            (SensorType.PRESSION, None): self.pression,
            (SensorType.PRESENCE, None): float(self.presence),
        }
        for e, v in self.soil.items():
            out[(SensorType.HUMIDITE_SOL, e)] = v
        if self.p.hydro:
            out |= {
                (SensorType.PH, None): self.ph,
                (SensorType.EC, None): self.ec,
                (SensorType.TEMP_EAU, None): self.t_eau,
                (SensorType.NIVEAU_CUVE, None): self.niveau,
            }
        return out


def _rampe(x0: float, cible: float, dt: float, duree_s: float) -> tuple[float, float]:
    """Rampe de pente 1 / `duree_s` vers `cible` : (niveau moyen sur le pas, niveau à la fin)."""
    if duree_s <= 0 or x0 == cible:
        return cible, cible
    ecart = abs(cible - x0)
    pente = 1.0 / duree_s
    atteinte = ecart / pente  # s pour atteindre la cible
    if atteinte >= dt:
        x1 = x0 + math.copysign(pente * dt, cible - x0)
        return (x0 + x1) / 2, x1
    moyenne = (atteinte * (x0 + cible) / 2 + (dt - atteinte) * cible) / dt
    return moyenne, cible


def _premier_ordre(x0: float, cible: float, dt: float, tau_s: float) -> tuple[float, float]:
    """1er ordre de constante `tau_s` vers `cible`, exact : (moyenne sur le pas, fin)."""
    if tau_s <= 0:
        return cible, cible
    a = math.exp(-dt / tau_s)
    return cible + (x0 - cible) * tau_s / dt * (1 - a), cible + (x0 - cible) * a


class ZoneModelPhysique(ZoneModel):
    """Modèle physique (docs/18 S3) : humidité absolue `ha` (g/m³) comme état, HR déduite,
    chaleur latente de la brumisation et de la condensation, retards des actionneurs,
    évaporation et appoint de la cuve. Même API que `ZoneModel` ; `hr` reste affectable
    (forçages des scénarios) : l'humidité absolue est recalculée à la T° du moment."""

    def __init__(
        self, zone: str, params: ZoneParams | None = None, seed: int = 0, t0: float = 18.0
    ):
        self.ha = humidite_absolue(t0, 70.0)
        super().__init__(zone, params, seed, t0)
        self.ventilo, self.chauffage = 0.0, 0.0  # niveaux effectifs à la fin du dernier pas
        self.chaleur_led = 0.0  # part (0..1) de la chaleur des LED déjà rendue à l'air
        self._led = 0.0  # la même, moyenne du dernier pas
        self.t_paroi = t0
        self.condensation_paroi_g_m3 = 0.0  # eau condensée sur la paroi au dernier pas
        self.condensation_paroi = 0.0  # la même au total, g par m³ d'air
        self.brume_g_m3 = 0.0  # eau évaporée par la brumisation au dernier pas
        self.condensation_g_m3 = 0.0  # eau condensée au dernier pas
        self.evaporation_cuve = 0.0  # % de la cuve évaporés au total
        self.appoint_cuve = 0.0  # % de la cuve ajoutés par le flotteur au total
        self.appoint_ouvert = False  # flotteur d'appoint ouvert (hystérésis bas / haut)

    @property
    def hr(self) -> float:
        return min(100.0, hr_de(self.t, self.ha))

    @hr.setter
    def hr(self, value: float) -> None:
        self.ha = humidite_absolue(self.t, min(100.0, max(0.0, value)))

    @property
    def ecart_rosee_paroi(self) -> float:
        """T° de paroi moins point de rosée de l'air (°C) ; négatif : la paroi ruisselle."""
        return self.t_paroi - point_rosee(self.ha)

    @property
    def hausse_led(self) -> float:
        """Hausse de T° (°C) à l'équilibre, LED à 100 %, serre fermée."""
        p = self.p
        part_par = min(1.0, p.led_umol_j / PAR_UMOL_J)
        return p.puissance_led_w * (1 - part_par) / p.deperdition_w_k

    def _paroi(self, dt: float, w: WeatherState) -> float:
        """Avance `t_paroi` et rend sa moyenne sur le pas : bilan entre l'air, l'extérieur, le
        ciel (la nuit) et la chaleur de l'eau condensée au pas précédent."""
        p = self.p
        nuit = 1 - min(1.0, w.rayonnement / 50)
        ciel = p.echange_paroi_ciel * p.ecart_ciel_clair * (1 - 0.85 * w.nuages) * nuit
        latente = 0.0
        if p.surface_paroi_m2_m3 > 0:
            latente = (
                CHALEUR_LATENTE_J_G * self.condensation_paroi_g_m3 / dt / p.surface_paroi_m2_m3
            )
        cible = (p.echange_paroi_air * self.t + p.echange_paroi_ext * w.t_ext - ciel + latente) / (
            p.echange_paroi_air + p.echange_paroi_ext
        )
        moyenne, self.t_paroi = _premier_ordre(self.t_paroi, cible, dt, p.inertie_paroi_s)
        return moyenne

    def _actionneurs(self, act: dict[str, float], dt: float) -> tuple[float, float]:
        p = self.p
        self._led, self.chaleur_led = _premier_ordre(
            self.chaleur_led, act.get(Actuator.LED, 0.0), dt, p.inertie_led_s
        )
        vent, self.ventilo = _rampe(
            self.ventilo, act.get(Actuator.VENTILO, 0.0), dt, p.retard_ventilo_s
        )
        heat, self.chauffage = _premier_ordre(
            self.chauffage, act.get(Actuator.CHAUFFAGE, 0.0), dt, p.inertie_chauffage_s
        )
        return vent, heat

    def _climat(
        self, dt: float, w: WeatherState, rad: float, vent: float, heat: float, mist: float
    ) -> None:
        p, rng = self.p, self.rng
        capacite = p.capacite_thermique_j_m3_k
        ha_ext = humidite_absolue(w.t_ext, w.hr_ext)
        ha_sat = humidite_absolue(self.t, 100.0)
        # la brumisation n'apporte que l'eau que l'air peut encore évaporer
        brume = min(mist * p.brumisation_g_m3_s * dt, max(0.0, ha_sat - self.ha))
        lumiere = min(1.0, w.rayonnement / 800)
        transpiration = (
            p.transpiration_g_m3_h_kpa
            / 3600
            * min(self.vpd, 4.0)
            * (p.transpiration_nuit + (1 - p.transpiration_nuit) * lumiere)
        )
        k_sun = p.hausse_soleil / (800 * p.transmission)
        t_paroi = self._paroi(dt, w)
        # résistances air-paroi et paroi-extérieur en série : la paroi prend cette part de
        # l'écart, et sans ciel ni condensation la perte est exactement (t_ext − t) / tau_s
        part = p.echange_paroi_ext / (p.echange_paroi_air + p.echange_paroi_ext)
        dT = (
            (t_paroi - self.t) / (p.tau_s * part)
            + k_sun * rad / p.tau_s
            + heat * p.hausse_chauffage / p.tau_s
            + self._led * self.hausse_led / p.tau_s
            - vent * (self.t - w.t_ext) / p.tau_ventilation_s
        )
        dha = (
            transpiration
            - (self.ha - ha_ext) / p.tau_hr_s
            - vent * (self.ha - ha_ext) / p.tau_ventilation_s
        )
        self.t += (
            dT * dt
            - CHALEUR_LATENTE_J_G * brume / capacite
            + 0.02 * math.sqrt(dt / 10) * rng.standard_normal()
        )
        ha = self.ha + dha * dt + brume + 0.002 * math.sqrt(dt / 10) * rng.standard_normal()
        # paroi sous le point de rosée : l'air y laisse de l'eau (analogie de Lewis), sans
        # descendre sous l'humidité saturante à la T° de la paroi
        k = p.surface_paroi_m2_m3 * p.echange_paroi_air / (CP_AIR_J_M3_K * LEWIS)
        exces = max(0.0, ha - humidite_absolue(t_paroi, 100.0))
        self.condensation_paroi_g_m3 = exces * (1 - math.exp(-k * dt))
        self.condensation_paroi += self.condensation_paroi_g_m3
        ha -= self.condensation_paroi_g_m3
        # au-dessus de la saturation, l'eau en trop condense et rend sa chaleur latente :
        # la quantité x telle que l'air réchauffé soit juste saturé (bissection)
        condense = 0.0
        if ha > humidite_absolue(self.t, 100.0):
            bas, haut = 0.0, ha - humidite_absolue(self.t, 100.0)
            for _ in range(40):
                x = (bas + haut) / 2
                t_x = self.t + CHALEUR_LATENTE_J_G * x / capacite
                bas, haut = (x, haut) if ha - x > humidite_absolue(t_x, 100.0) else (bas, x)
            condense = haut
            ha -= condense
            self.t += CHALEUR_LATENTE_J_G * condense / capacite
        self.ha, self.brume_g_m3, self.condensation_g_m3 = max(0.01, ha), brume, condense

    def _hydro(self, dt: float, act: dict[str, float]) -> None:
        super()._hydro(dt, act)
        p = self.p
        # évaporation à la surface : pression de vapeur à la T° de l'eau moins celle de l'air
        ecart = max(0.0, p_sat(self.t_eau) - p_sat(self.t) * self.hr / 100)
        evap = min(self.niveau, p.evaporation_cuve_pct_jour_kpa * ecart * dt / 86400)
        self._niveau_eau_claire(-evap)
        self.evaporation_cuve += evap
        if p.appoint_flotteur_bas > 0:
            if self.niveau < p.appoint_flotteur_bas:
                self.appoint_ouvert = True
            elif self.niveau >= p.appoint_flotteur_haut:
                self.appoint_ouvert = False
            if self.appoint_ouvert:
                ajout = min(p.appoint_pct_min / 60 * dt, 100.0 - self.niveau)
                self._niveau_eau_claire(ajout)
                self.appoint_cuve += ajout
                self.appoint_ouvert = self.niveau < p.appoint_flotteur_haut

    def _niveau_eau_claire(self, delta: float) -> None:
        """Eau pure ajoutée (appoint) ou retirée (évaporation) : les sels restent, l'EC suit
        l'inverse du volume."""
        avant = self.niveau
        self.niveau = min(100.0, max(0.0, avant + delta))
        if avant > 0 and self.niveau > 0:
            self.ec *= avant / self.niveau


MODELES: dict[str, type[ZoneModel]] = {"simple": ZoneModel, "physique": ZoneModelPhysique}
