"""Greenhouse configuration exported by the UI to the Pi (docs/09 §8), `serre.yaml`.

Zones, emplacements and active plants (species, recipe, stage), actuators with their
limits, safety limits. The controller reloads the file when it changes and records its
`config_version` in every decision, which makes decisions replayable.

Besides what the controller uses, the file describes the whole greenhouse model of
docs/09 (containers, declared sensors, cameras and their regions, tanks): the seed loads
it into the database and `backend/config/export.py` writes it back.
"""

import logging
from datetime import date, datetime, time
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from common.decision import DecisionRule, load_decision
from common.mqtt import Actuator, SensorType
from common.paths import CODE, resolve

from .pathogenes import PathogenesCfg, load_pathogenes
from .recipes import (
    PlantStage,
    Recipe,
    Setpoints,
    load_recipes,
    recipes_only,
    zone_setpoints,
)

log = logging.getLogger(__name__)

ROOT = CODE  # root of the code: the checkout, or site-packages (common.paths)
# serre.yaml of the site in a release (common.paths), else the one of the repository
DEFAULT_CONFIG = resolve("edge/controller/serre.yaml")

ModeCulture = Literal["terre", "substrat", "hydro_nft", "hydro_dwc", "ebb_flow", "aeroponie"]
# Longest heating command (docs/18 C1), MAX_HEAT_S of the firmware: renewed by the rule.
CHAUFFAGE_MAX_S = 7200.0
HYDRO = ("hydro_nft", "hydro_dwc", "ebb_flow", "aeroponie")
STADE_AUTO = "auto"  # stage computed from `date_semis` and the `duree_j` of the recipe


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def capteur_id(noeud: str, sensor: str, emplacement: str | None = None) -> str:
    """Id of a measurement channel (node × type × emplacement), as the ingestion sees it."""
    return f"{noeud}-{sensor}" + (f"-{emplacement}" if emplacement else "")


class PlanteCfg(_Cfg):
    id: str
    espece: str  # key of vision/datasets/taxonomy.yaml, or any other species
    recette: str
    stade: str  # a stage of the recipe, or "auto" (docs/22 L1: needs date_semis)
    prioritaire: bool = False
    variete: str | None = None
    date_semis: date | None = None
    date_plantation: date | None = None
    notes: str | None = None


class ContenantCfg(_Cfg):
    type: Literal[
        "pot", "jardiniere", "sac_de_culture", "godet", "canal_NFT", "bac_DWC", "pleine_terre"
    ]
    volume_l: float | None = None
    materiau: str | None = None  # plastique, terre_cuite, geotextile
    drainage: bool | None = None


class EmplacementCfg(_Cfg):
    id: str
    mode_culture: ModeCulture
    plante: PlanteCfg | None = None
    contenant: ContenantCfg | None = None


class PlageCfg(_Cfg):
    debut: time
    fin: time

    def contains(self, t: time) -> bool:
        if self.debut <= self.fin:
            return self.debut <= t < self.fin
        return t >= self.debut or t < self.fin  # over midnight


class ZoneCfg(_Cfg):
    id: str = Field(pattern=r"^z\d+$")
    nom: str = ""
    emplacements: list[EmplacementCfg] = Field(default_factory=list)
    jour_debut: time = time(6, 0)  # start of the photoperiod (local time)
    presence_autorisee: list[PlageCfg] = Field(
        default_factory=lambda: [PlageCfg(debut=time(7, 0), fin=time(21, 0))]
    )
    cuve: bool | str = False  # the zone pumps from a tank (true: its own, str: a shared one)

    @property
    def cuve_id(self) -> str | None:
        if isinstance(self.cuve, str):
            return self.cuve
        return f"cuve-{self.id}" if self.cuve else None

    @property
    def hydro(self) -> bool:
        return any(e.mode_culture in HYDRO for e in self.emplacements)

    @property
    def modes(self) -> set[str]:
        return {e.mode_culture for e in self.emplacements}

    @property
    def cycles(self) -> bool:
        """Roots watered by pump cycles (NFT…); not in DWC, where they stay in the tank."""
        return self.hydro and not self.modes & set(HYDRO) <= {"hydro_dwc"}

    @property
    def plants(self) -> list[PlanteCfg]:
        return [e.plante for e in self.emplacements if e.plante is not None]


class ActionneurCfg(_Cfg):
    id: str
    zone: str
    type: Actuator
    noeud: str = "esp32-04"
    commande: Literal["on_off", "pwm"] = "on_off"
    # Longest "on" of one command: pumps and heating, must be <= the firmware limit.
    duree_max_s: float | None = None
    duree_s: float | None = None  # duration of a routine "on" (watering, misting)
    impulsion_s: float | None = None  # dosing pumps: one pulse
    melange_s: float = 600.0  # dosing pumps: wait before re-measuring
    delai_min_s: float = 0.0  # minimal time between two "on"
    marche_min_s: float = 300.0  # regulation: minimal "on" time (no short cycles)
    arret_min_s: float = 300.0  # regulation: minimal "off" time before the next start
    recirculation: bool = False  # the pump only moves the water of the tank (NFT)
    puissance_w: float | None = None
    ppfd_max: float | None = None  # LED: µmol/m²/s at canopy level, 100 %
    debit_l_h: float | None = None  # pumps: flow, base of the water estimate (docs/09 §5)
    debit_ml_min: float | None = None  # dosing pumps: flow, base of the inputs estimate

    @property
    def marche_max_s(self) -> float | None:
        """`duree_max_s`; a heater always has one, even when the file does not set it."""
        if self.duree_max_s is None and self.type == Actuator.CHAUFFAGE:
            return CHAUFFAGE_MAX_S
        return self.duree_max_s

    @model_validator(mode="after")
    def _pump_bounded(self) -> "ActionneurCfg":
        if self.type.is_pump and self.duree_max_s is None:
            raise ValueError(f"{self.id}: duree_max_s est obligatoire pour une pompe")
        return self


class CuveCfg(_Cfg):
    id: str
    volume_l: float | None = None


class CapteurCfg(_Cfg):
    """A sensor device: one channel per measured type (an SHT41 gives temperature and
    humidite). `emplacements_couverts` links its measurements to plants (`*`: the whole
    zone); a soil probe covers its own emplacement."""

    id: str  # sht41-z1
    modele: str  # SHT41, capacitif-sol, EZO-pH… (BOM of docs/06 §1.2)
    noeud: str
    zone: str
    mesures: list[SensorType] = Field(min_length=1)
    emplacement: str | None = None  # soil probe: field `emplacement` of its readings
    cuve: bool = False  # measures the tank of the zone (pH, EC, temp_eau, niveau_cuve)
    emplacements_couverts: list[str] | Literal["*"] = "*"
    etalonnage: dict | None = None  # {date, methode, coefficients}
    plage: tuple[float, float] | None = None  # physical range (min, max)

    def canaux(self) -> list[tuple[str, SensorType]]:
        return [(capteur_id(self.noeud, m, self.emplacement), m) for m in self.mesures]

    def couverts(self, zone: "ZoneCfg") -> list[str]:
        if self.emplacement is not None:
            return [self.emplacement]
        if self.emplacements_couverts == "*":
            return [e.id for e in zone.emplacements]
        return list(self.emplacements_couverts)


class CameraCfg(_Cfg):
    """`regions`: normalised [x, y, w, h] of each visible emplacement in the image; a
    detection is assigned to the region containing the centre of its bbox (docs/09 §4)."""

    id: str = Field(pattern=r"^[a-z0-9_-]+$")  # <camera_id> segment of the vision topic
    zone: str
    emplacements_visibles: list[str] = Field(min_length=1)
    regions: dict[str, tuple[float, float, float, float]] = Field(default_factory=dict)


class EauSolCfg(_Cfg):
    """Calibration of the soil probe of an emplacement in its substrate (docs/22 L10,
    procedure in docs/09 §5). Water contents are volumetric, 0 to 1."""

    points: list[tuple[float, float]] = Field(min_length=2, max_length=8)  # probe %, content
    capacite: float = Field(gt=0, lt=1)  # container capacity: watered, then drained
    teneur_10kpa: float = Field(gt=0, lt=1)  # at −10 kPa: the easily available water is used
    eau_consommee_max: float = Field(default=0.3, gt=0, le=1)  # `2018-savvas#038.0`: 0.2 to 0.4
    drainage: float = Field(default=0.2, ge=0, le=0.5)  # drained share of the water brought,
    # 0.2 to 0.3, `2018-savvas#036.0`
    debit_l_h: float | None = Field(default=None, gt=0)  # measured flow of its dripper; without
    # it, the flow of the pump shared evenly between the emplacements of the zone

    @model_validator(mode="after")
    def _curve(self) -> "EauSolCfg":
        if self.teneur_10kpa >= self.capacite:
            raise ValueError("teneur_10kpa doit être < capacite")
        for (x0, y0), (x1, y1) in pairwise(self.points):
            if x1 <= x0 or y1 <= y0:
                raise ValueError("points : % de sonde et teneurs strictement croissants")
        # A curve that stops above the trigger would never see a drier soil.
        if self.points[0][1] > self.teneur_10kpa or self.points[-1][1] < self.capacite:
            raise ValueError("points : la courbe doit aller de teneur_10kpa à capacite")
        return self

    def teneur(self, sonde: float) -> float:
        """Water content for a probe %, linear between the points, constant beyond."""
        if sonde <= self.points[0][0]:
            return self.points[0][1]
        for (x0, y0), (x1, y1) in pairwise(self.points):
            if sonde <= x1:
                return y0 + (y1 - y0) * (sonde - x0) / (x1 - x0)
        return self.points[-1][1]

    def manque(self, sonde: float) -> float:
        """Water content missing up to the capacity."""
        return max(0.0, self.capacite - self.teneur(sonde))

    def apport_l(self, sonde: float, volume_l: float) -> float:
        """Litres to bring so that the pot is full again once `drainage` of them is drained."""
        return self.manque(sonde) * volume_l / (1 - self.drainage)

    def eau_consommee(self, sonde: float) -> float:
        """Share of the easily available water already used, 0 to 1."""
        return min(1.0, self.manque(sonde) / (self.capacite - self.teneur_10kpa))


class HysteresisCfg(_Cfg):
    temperature: float = 1.0  # °C
    humidite: float = 5.0  # %
    humidite_sol: float = 5.0  # %


class SecuriteCfg(_Cfg):
    t_max: float = 35.0
    t_min: float = 5.0
    ph_min: float = 4.5
    ph_max: float = 8.0
    niveau_cuve_min: float = 10.0  # %
    capteur_muet_s: float = 300.0
    capteur_fige_s: float = 1800.0
    capteur_absent_s: float = 600.0  # declared sensor never received since the start
    horloge_ecart_max_s: float = 30.0  # node clock vs controller clock (docs/18 M3)
    # heating on for `chauffage_effet_s` without + `chauffage_effet_min` °C (docs/18 S4)
    chauffage_effet_s: float = 900.0
    chauffage_effet_min: float = 0.5
    # No watering seen although one is due (docs/22 L15): `irrigation_manquee` waterings in a
    # row (soil dry, or NFT cycles), or `irrigation_sonde_h` with a muted soil probe.
    irrigation_manquee: int = Field(default=3, ge=1)
    irrigation_sonde_h: float = Field(default=12.0, gt=0)
    # Jump filter (docs/24 P5, L5-a): largest plausible change of a measure between two
    # readings 30 s apart (scaled with the gap). A larger one is held, unused by the rules,
    # until the next reading confirms it, and opens an alert for `saut_alerte_s`.
    saut_max: dict[str, Annotated[float, Field(gt=0)]] = Field(
        default_factory=lambda: {
            SensorType.TEMPERATURE: 5.0,
            SensorType.TEMPERATURE_EXT: 5.0,
            SensorType.HUMIDITE: 15.0,
            SensorType.PRESSION: 5.0,
            SensorType.CO2: 1000.0,
            SensorType.PH: 2.0,
            SensorType.EC: 2.0,
        }
    )
    saut_alerte_s: float = Field(default=600.0, gt=0)


class RisqueCfg(_Cfg):
    # % above which the leaves are assumed wet: default, and per zone once calibrated on
    # visual observations (docs/22 L6, `backend/humectation.py`).
    hr_humectation: float = 90.0
    hr_humectation_zones: dict[str, Annotated[float, Field(ge=50, lt=100)]] = Field(
        default_factory=dict
    )
    humectation_h: float = 10.0
    t_min: float = 10.0
    t_max: float = 25.0
    # % above which a disease confirmed by vision is acted upon (risk, vision_rules) and
    # its alert escalated (vision_alerts): the single source of this threshold (docs/18 C7)…
    hr_vision: float = 85.0
    hr_vision_fin: float = 80.0  # … until it falls below this one (docs/18 C5)
    ventilation_s: float = 900.0
    periode_s: float = 3600.0  # preventive ventilation at most once per period
    hr_critique: float = 95.0  # % above which humidity is vented even while heating

    @model_validator(mode="after")
    def _hysteresis(self) -> "RisqueCfg":
        if self.hr_vision_fin > self.hr_vision:
            raise ValueError("hr_vision_fin doit être <= hr_vision")
        return self

    def seuil_humectation(self, zone: str) -> float:
        return self.hr_humectation_zones.get(zone, self.hr_humectation)


class LumiereCfg(_Cfg):
    lux_vers_ppfd: float = 0.0185  # indicative daylight factor (docs/09 §5)
    pwm_complement: float = 100.0
    maintien_s: float = 1800.0  # minimal time between two complement decisions


class PrevisionCfg(_Cfg):
    modele: Path | None = Path("edge/models/forecast")  # missing directory: level 2 disabled
    hr_max_nuit: float = 85.0
    ventilation_s: float = 900.0
    ecart_sigma: float = 4.0  # anomaly when |measure - forecast| > k sigma


class VisionCfg(_Cfg):
    """Vision thresholds shared by `risk.py`, `vision_rules.py` and `vision_alerts.py`
    (docs/18 C7), block `vision:` of `regles.yaml`.

    Not repeated here, so that each notion has a single source:
    - the per capture rule (aggregation of the leaves, `seuil` on p_anormal) is the
      `decision:` block of the file `decision` (edge/config.yaml, docs/15 B0), the same
      as the offline evaluation and the camera service;
    - the humidity above which a disease seen by vision matters is `risque.hr_vision`
      of serre.yaml (with its hysteresis `hr_vision_fin`).
    """

    decision: Path = Path("edge/config.yaml")  # its `decision:` block: the capture rule
    # N consecutive captures that confirm a classification: per emplacement (vision_rules),
    # per camera for the mildew risk (risk.py) and the alert smoothing (vision_alerts).
    confirmations: int = Field(default=3, ge=1)
    # Alert smoothing: every one of the N capture scores >= seuil, or their mean.
    mode: Literal["consecutif", "moyenne"] = "consecutif"
    # Cameras that only see species outside the taxonomy: threshold on score_anomalie.
    anomalie_hors_taxonomie: float = Field(default=0.6, ge=0, le=1)
    # Critical alert: persistent humid weather disease and HR > risque.hr_vision for N h.
    hr_duree_h: float = Field(default=6.0, ge=0)
    # Diseases favoured by a wet atmosphere (last segment of the taxonomy class).
    maladies_humides: tuple[str, ...] = ("mildiou", "cladosporiose", "septoriose")


class ReglesCfg(_Cfg):
    """Thresholds of the "classification → action" rules (docs/10 §5), `regles.yaml`."""

    vision: VisionCfg = Field(default_factory=VisionCfg)
    classe_conf_min: float = Field(default=0.6, ge=0, le=1)
    anomalie_seuil: float = Field(default=0.7, ge=0, le=1)
    recapture_s: float = 3600.0
    expiration_s: float = 7200.0
    hr_abaissement: float = 10.0
    hr_abaissement_h: float = 72.0
    hr_min_abaissement: float = 60.0  # the lowered HR max never goes below (docs/22 L7)
    surface_baisse: float = Field(default=0.15, gt=0, lt=1)
    surface_fenetre_h: float = 48.0
    brumisation_s: float = 30.0
    # A disease episode (its alert) ends this long after its conditions (docs/18 C5).
    fin_sans_cause_s: float = 3600.0
    validation: dict[str, bool] = Field(default_factory=dict)  # rule id -> born `proposee`

    @model_validator(mode="before")
    @classmethod
    def _legacy_confirmations(cls, data):
        """A top-level `confirmations` (regles.yaml before docs/18 C7) goes to `vision:`,
        unless the block sets it."""
        if isinstance(data, dict) and "confirmations" in data:
            data = dict(data)
            n = data.pop("confirmations")
            vision = data.get("vision") or {}
            if isinstance(vision, VisionCfg):
                vision = vision.model_dump()
            data["vision"] = {"confirmations": n, **vision}
        return data

    @property
    def confirmations(self) -> int:
        return self.vision.confirmations

    def needs_validation(self, rule_id: str, default: bool) -> bool:
        return self.validation.get(rule_id, default)


def load_vision_rule(regles: ReglesCfg) -> DecisionRule:
    """Per capture rule of the file named by `vision.decision`; defaults if it is absent."""
    path = regles.vision.decision
    path = resolve(path)
    if not path.exists():
        log.warning("%s absent : règle de décision vision par défaut", path)
        return DecisionRule()
    return load_decision(path)[0]


class SerreCfg(_Cfg):
    config_version: int = Field(ge=0)
    nom: str = "serre"
    fuseau: str = "Europe/Paris"
    tarif_kwh: float | None = None  # €/kWh, cost of the estimated consumption (docs/09 §5)
    recettes: Path | dict[str, Recipe] = Path("edge/controller/recettes.yaml")  # or inline
    regles: Path | ReglesCfg = Path("edge/controller/regles.yaml")  # or inline
    pathogenes: Path | PathogenesCfg = Path("edge/controller/pathogenes.yaml")  # or inline
    zones: list[ZoneCfg] = Field(min_length=1)
    cuves: list[CuveCfg] = Field(default_factory=list)
    actionneurs: list[ActionneurCfg] = Field(default_factory=list)
    capteurs: list[CapteurCfg] = Field(default_factory=list)
    cameras: list[CameraCfg] = Field(default_factory=list)
    hysteresis: HysteresisCfg = Field(default_factory=HysteresisCfg)
    securite: SecuriteCfg = Field(default_factory=SecuriteCfg)
    risque: RisqueCfg = Field(default_factory=RisqueCfg)
    lumiere: LumiereCfg = Field(default_factory=LumiereCfg)
    eau_sol: dict[str, EauSolCfg] = Field(default_factory=dict)  # per emplacement (docs/22 L10)
    prevision: PrevisionCfg = Field(default_factory=PrevisionCfg)

    @field_validator("recettes", mode="before")
    @classmethod
    def _drop_anchors(cls, v):
        return recipes_only(v) if isinstance(v, dict) else v

    @model_validator(mode="after")
    def _check(self) -> "SerreCfg":
        zones = {z.id: z for z in self.zones}
        if len(zones) != len(self.zones):
            raise ValueError("zones en double")
        emps = {e.id: z.id for z in self.zones for e in z.emplacements}
        if len(emps) != sum(len(z.emplacements) for z in self.zones):
            raise ValueError("emplacements en double")
        if unknown := set(self.eau_sol) - set(emps):
            raise ValueError(f"eau_sol : emplacements inconnus {sorted(unknown)}")
        seen = set()
        for a in self.actionneurs:
            if a.zone not in zones:
                raise ValueError(f"{a.id}: zone inconnue {a.zone}")
            if (a.zone, a.type) in seen:
                raise ValueError(f"{a.id}: un seul {a.type} par zone (topic cmd/{a.type})")
            seen.add((a.zone, a.type))
        if unknown := set(self.risque.hr_humectation_zones) - set(zones):
            raise ValueError(f"risque.hr_humectation_zones : zones inconnues {sorted(unknown)}")
        declared = {c.id for c in self.cuves}
        for z in self.zones:
            if isinstance(z.cuve, str) and z.cuve not in declared:
                raise ValueError(f"{z.id}: cuve inconnue {z.cuve}")

        def in_zone(owner: str, zone: str, emplacements) -> None:
            for e in emplacements:
                if emps.get(e) != zone:
                    raise ValueError(f"{owner}: emplacement {e} hors de la zone {zone}")

        ids = set()
        for c in self.capteurs:
            if c.zone not in zones:
                raise ValueError(f"{c.id}: zone inconnue {c.zone}")
            if c.id in ids:
                raise ValueError(f"capteur {c.id} en double")
            ids.add(c.id)
            if c.cuve and zones[c.zone].cuve_id is None:
                raise ValueError(f"{c.id}: la zone {c.zone} n'a pas de cuve")
            in_zone(c.id, c.zone, c.couverts(zones[c.zone]))
        channels = [ch for c in self.capteurs for ch, _ in c.canaux()]
        if len(set(channels)) != len(channels):
            raise ValueError("deux capteurs déclarent le même canal (noeud, mesure, emplacement)")
        for cam in self.cameras:
            if cam.zone not in zones:
                raise ValueError(f"{cam.id}: zone inconnue {cam.zone}")
            in_zone(cam.id, cam.zone, cam.emplacements_visibles)
            extra = set(cam.regions) - set(cam.emplacements_visibles)
            if extra:
                raise ValueError(f"{cam.id}: régions d'emplacements non visibles {sorted(extra)}")
            for e, (x, y, w, h) in cam.regions.items():
                if not (0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1):
                    raise ValueError(f"{cam.id}: région {e} hors de [0, 1]")
        if len({c.id for c in self.cameras}) != len(self.cameras):
            raise ValueError("caméras en double")
        return self

    def zone(self, zone: str) -> ZoneCfg:
        return next(z for z in self.zones if z.id == zone)

    def actuator(self, zone: str, actuator: Actuator | str) -> ActionneurCfg | None:
        return next((a for a in self.actionneurs if a.zone == zone and a.type == actuator), None)

    def camera(self, camera: str) -> CameraCfg | None:
        return next((c for c in self.cameras if c.id == camera), None)

    def plant_at(self, emplacement: str) -> PlanteCfg | None:
        for z in self.zones:
            for e in z.emplacements:
                if e.id == emplacement:
                    return e.plante
        return None

    def emplacement_of(
        self, camera: str, bbox: tuple[float, float, float, float] | None
    ) -> str | None:
        """Emplacement of a detection of `camera` (docs/09 §4), see `resolve_emplacement`."""
        cam = self.camera(camera)
        if cam is None:
            return None
        return resolve_emplacement(
            bbox, [(e, cam.regions.get(e)) for e in cam.emplacements_visibles]
        )

    def resolve(self, path: Path) -> Path:
        return resolve(path)

    def load_pathogenes(self) -> PathogenesCfg:
        if isinstance(self.pathogenes, PathogenesCfg):
            return self.pathogenes
        return load_pathogenes(self.resolve(self.pathogenes))

    def load_regles(self) -> ReglesCfg:
        if isinstance(self.regles, ReglesCfg):
            return self.regles
        path = self.resolve(self.regles)
        if not path.exists():
            log.warning("%s absent : seuils par défaut des règles vision", path)
            return ReglesCfg()
        return ReglesCfg.model_validate(yaml.safe_load(path.read_text()) or {})

    def load_recipes(self) -> dict[str, Recipe]:
        if isinstance(self.recettes, dict):
            return dict(self.recettes)
        return load_recipes(self.resolve(self.recettes))


class Greenhouse:
    """Loaded configuration + recipes, with the setpoints of each zone."""

    def __init__(
        self,
        cfg: SerreCfg,
        recipes: dict[str, Recipe],
        especes: set[str] | None = None,
        today: date | None = None,
    ):
        from .coherence import check, known_species

        self.cfg, self.recipes = cfg, recipes
        self.regles = cfg.load_regles()
        self.decision = load_vision_rule(self.regles)  # per capture rule (docs/15 B0)
        self.pathogenes = cfg.load_pathogenes()
        self.especes = known_species() if especes is None else especes
        self.today = today or datetime.now(ZoneInfo(cfg.fuseau)).date()
        self.stades: dict[str, str] = {}  # plant id -> current stage (resolved "auto")
        for z in cfg.zones:
            for p in z.plants:
                if p.recette not in recipes:
                    raise ValueError(f"plante {p.id}: recette inconnue {p.recette}")
                self.stades[p.id] = self._resolve_stage(p)
                recipes[p.recette].stage(self.stades[p.id])
        self.setpoints: dict[str, Setpoints | None] = {
            z.id: zone_setpoints(
                [PlantStage(p.recette, self.stades[p.id], p.prioritaire) for p in z.plants],
                recipes,
                z.hydro,
            )
            for z in cfg.zones
        }
        for zone, sp in self.setpoints.items():
            if sp is not None and sp.incompatibles:
                log.warning("plantes incompatibles dans %s : %s", zone, ", ".join(sp.incompatibles))
        self.warnings = check(cfg, self.especes)  # configuration warnings (docs/09 §3)
        for w in self.warnings:
            log.warning("configuration : %s", w)

    def _resolve_stage(self, p: PlanteCfg) -> str:
        """The declared stage, or for "auto" the stage of the plant's age (docs/22 L1)."""
        if p.stade != STADE_AUTO:
            return p.stade  # a manual stage always wins
        if p.date_semis is None:
            raise ValueError(f"plante {p.id}: stade auto sans date_semis")
        stade = self.recipes[p.recette].stage_for_age((self.today - p.date_semis).days)
        if stade is None:
            raise ValueError(f"plante {p.id}: stade auto mais {p.recette} n'a pas de duree_j")
        return stade

    @property
    def auto_stages(self) -> bool:
        return any(p.stade == STADE_AUTO for z in self.cfg.zones for p in z.plants)

    @property
    def version(self) -> int:
        return self.cfg.config_version

    def emplacement_setpoints(self, zone: str, emplacement: str) -> Setpoints | None:
        """Setpoints of the plant of one emplacement (soil moisture is per emplacement)."""
        e = next((e for e in self.cfg.zone(zone).emplacements if e.id == emplacement), None)
        if e is None or e.plante is None:
            return self.setpoints.get(zone)
        p = e.plante
        return zone_setpoints([PlantStage(p.recette, self.stades[p.id])], self.recipes, False)

    def vision_auto(self, camera: str) -> bool:
        """May the vision results of this camera trigger automatic decisions? Not when it
        only sees plants of species outside the taxonomy (docs/09 §2): their
        classifications are shown, only `score_anomalie` gives a simple alert. An
        undeclared camera, or one that sees no plant, keeps the default behaviour."""
        cam = self.cfg.camera(camera)
        if cam is None:
            return True
        plants = [p for e in cam.emplacements_visibles if (p := self.cfg.plant_at(e))]
        return not plants or any(p.espece in self.especes for p in plants)


def resolve_emplacement(
    bbox: tuple[float, float, float, float] | None,
    regions: list[tuple[str, tuple[float, float, float, float] | list[float] | None]],
) -> str | None:
    """Emplacement of a detection (docs/09 §4): the region containing the bbox centre;
    otherwise (phase 1 whole image, or no matching region), the only emplacement seen by
    the camera if any. `regions`: (visible emplacement, its region or None)."""
    if bbox is not None:
        cx, cy = bbox[0] + bbox[2] / 2, bbox[1] + bbox[3] / 2
        for emplacement, region in regions:
            if region is None:
                continue
            x, y, w, h = region
            if x <= cx <= x + w and y <= cy <= y + h:
                return emplacement
    return regions[0][0] if len(regions) == 1 else None


def load_greenhouse(path: Path = DEFAULT_CONFIG, today: date | None = None) -> Greenhouse:
    cfg = SerreCfg.model_validate(yaml.safe_load(Path(path).read_text()))
    return Greenhouse(cfg, cfg.load_recipes(), today=today)


class ConfigWatcher:
    """Hot reload: `get()` reloads the file when its mtime changed, or when the day changed
    and a plant has an automatic stage; a broken file keeps the previous configuration
    (logged). The day is the one last given by `on_day` (the controller, whose clock may be
    simulated), else the one of the machine."""

    def __init__(self, path: Path = DEFAULT_CONFIG):
        self.path = Path(path)
        self.mtime = self.path.stat().st_mtime
        self.day: date | None = None
        self.greenhouse = load_greenhouse(self.path)
        log.info("configuration v%d chargée (%s)", self.greenhouse.version, self.path)

    def on_day(self, now: datetime) -> None:
        self.day = now.astimezone(ZoneInfo(self.greenhouse.cfg.fuseau)).date()

    def get(self) -> Greenhouse:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return self.greenhouse
        gh = self.greenhouse
        today = self.day or datetime.now(ZoneInfo(gh.cfg.fuseau)).date()
        new_day = gh.auto_stages and today != gh.today
        if mtime != self.mtime or new_day:
            self.mtime = mtime
            try:
                self.greenhouse = load_greenhouse(self.path, today)
                log.info("configuration v%d rechargée", self.greenhouse.version)
            except (OSError, ValueError, KeyError, yaml.YAMLError):
                log.exception(
                    "configuration invalide, version %d conservée", self.greenhouse.version
                )
        return self.greenhouse
