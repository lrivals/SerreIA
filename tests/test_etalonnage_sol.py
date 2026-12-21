"""Soil probe calibrated by weighing (docs/22 L10): curve, route `/api/pesees`, publication."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from backend.config.export import build_config
from backend.db import models as m
from backend.etalonnage_sol import calibrate, curve
from edge.controller.config import EauSolCfg, SerreCfg

from .api_utils import make_api

T0 = datetime(2026, 10, 12, 9, 0, tzinfo=UTC)
# 11 L pot of 3 kg dry: 0.45, 0.35 and 0.22 of water
PESEES = [(70, 7.95), (50, 6.85), (24, 5.42)]


def test_weighings_give_the_curve_and_the_capacity():
    r = calibrate(3.0, PESEES, 11, teneur_10kpa=0.25)
    assert r["probleme"] is None and r["fiable"] and r["ecart_max"] == 0
    cfg = EauSolCfg(**r["eau_sol"])
    assert cfg.points == [(24, 0.22), (50, 0.35), (70, 0.45)] and cfg.capacite == 0.45
    assert cfg.eau_consommee(70) == 0 and cfg.eau_consommee(50) == pytest.approx(0.5)


def test_contradictory_weighings_are_averaged():
    assert curve([(20, 0.2), (40, 0.36), (44, 0.34), (70, 0.45)]) == [
        (20, 0.2), (42, 0.35), (70, 0.45),
    ]  # fmt: skip
    assert curve([(40, 0.3), (40, 0.34), (70, 0.45)]) == [(40, 0.32), (70, 0.45)]
    many = curve([(5 * i, 0.04 * i) for i in range(20)])
    assert len(many) == 8 and many[0] == (0, 0) and many[-1] == (95, 0.76)


@pytest.mark.parametrize(
    "seche, pesees, volume, teneur, probleme",
    [
        (3.0, PESEES, None, 0.25, "volume"),
        (None, PESEES, 11, 0.25, "substrat sec"),
        (3.0, PESEES[:1], 11, 0.25, "deux pesées"),
        (3.0, PESEES, 11, None, "−10 kPa"),
        (3.0, PESEES, 11, 0.5, "au-dessus de la capacité"),
        (3.0, PESEES[:2], 11, 0.25, "laisser sécher encore"),
        (6.0, PESEES, 11, 0.25, "pesée impossible"),  # lighter than the dry pot
        (3.0, [(70, 15.0), (24, 5.42)], 11, 0.25, "pesée impossible"),
    ],
)
def test_what_is_missing_is_said(seche, pesees, volume, teneur, probleme):
    r = calibrate(seche, pesees, volume, teneur_10kpa=teneur)
    assert r["eau_sol"] is None and not r["fiable"] and probleme in r["probleme"]


def test_a_noisy_curve_is_not_reliable():
    r = calibrate(0.0, [(20, 2.0), (40, 4.4), (44, 3.4), (70, 4.5)], 10, teneur_10kpa=0.25)
    assert r["eau_sol"] and r["ecart_max"] > 0.03 and not r["fiable"]
    deux = calibrate(3.0, [PESEES[0], PESEES[2]], 11, teneur_10kpa=0.25)
    assert deux["eau_sol"] and not deux["fiable"]  # nothing checks the straight line


# --- API ---


@pytest.fixture
def api(tmp_path):
    return make_api(tmp_path, now=T0)


def peser(api, masse, emplacement="z1-A1", **kw):
    body = {"emplacement": emplacement, "masse_kg": masse, **kw}
    return api.client.post("/api/pesees", json=body)


def lire(api, **kw):
    return api.client.get("/api/pesees", params={"emplacement": "z1-A1", **kw}).json()


def test_the_probe_is_read_when_the_pot_is_weighed(api):
    assert peser(api, 3.0, sec=True).status_code == 201
    r = peser(api, 7.95)
    assert r.status_code == 422 and "sonde muette" in r.json()["detail"]
    with api.sessions.begin() as s:
        for i, (v, q) in enumerate([(69, "ok"), (70, "ok"), (99, "suspect"), (71, "ok")]):
            s.add(m.Mesure(ts=T0 - timedelta(minutes=i), capteur_id="sol", zone="z1",
                           type="humidite_sol", noeud="esp32-02", emplacement="z1-A1", valeur=v,
                           unite="%", qualite=q))  # fmt: skip
    r = peser(api, 7.95).json()
    assert r["sonde"] == 70 and r["pesees"][1]["sonde"] == 70
    assert r["pesees"][1]["teneur"] == 0.45 and r["pesees"][0]["teneur"] is None
    assert lire(api)["pesees"] == r["pesees"]


def test_calibration_applied_then_exported_then_removed(api):
    c = api.client
    peser(api, 3.0, sec=True)
    refus = c.post("/api/pesees/appliquer", json={"emplacement": "z1-A1", "teneur_10kpa": 0.25})
    assert refus.status_code == 422 and "deux pesées" in refus.json()["detail"]
    for sonde, masse in PESEES:
        assert peser(api, masse, sonde=sonde).status_code == 201
    assert "−10 kPa" in lire(api)["probleme"]
    r = lire(api, teneur_10kpa=0.25, debit_l_h=30)
    assert r["eau_sol"]["debit_l_h"] == 30 and r["actuel"] is None  # a preview
    r = c.post("/api/pesees/appliquer",
               json={"emplacement": "z1-A1", "teneur_10kpa": 0.25, "debit_l_h": 30})  # fmt: skip
    assert r.status_code == 200 and r.json()["actuel"] == r.json()["eau_sol"]

    def exported():
        with api.sessions() as s:
            return SerreCfg.model_validate({"config_version": 1, **build_config(s)})

    cfg = exported()
    assert cfg.eau_sol["z1-A1"].debit_l_h == 30 and cfg.eau_sol["z1-A1"].capacite == 0.45
    assert cfg.securite.t_max == 35  # the rest is kept
    # the settings in force are the default of the next calibration
    peser(api, 6.0, sonde=36)
    r = lire(api)
    assert len(r["eau_sol"]["points"]) == 4 and r["eau_sol"]["teneur_10kpa"] == 0.25

    assert c.delete("/api/pesees/etalonnage/z1-A1").status_code == 204
    assert exported().eau_sol == {} and len(lire(api)["pesees"]) == 5


def test_refusals_and_deletion(api):
    c = api.client
    assert peser(api, 3.0, emplacement="z9-A1").status_code == 404
    assert peser(api, 0).status_code == 422 and peser(api, 3, sonde=120).status_code == 422
    pid = peser(api, 3.0, sec=True).json()["pesees"][0]["id"]
    assert c.delete(f"/api/pesees/{pid}").status_code == 204
    assert c.delete(f"/api/pesees/{pid}").status_code == 404
    assert lire(api)["pesees"] == []


def test_a_new_pot_does_not_inherit_the_weighings_of_a_deleted_one(api):
    """z1-A3, created then deleted: its weighings and its curve go with it."""
    c = api.client
    new = {"id": "z1-A3", "zone_id": "z1", "code": "A3", "mode_culture": "terre",
           "contenant": {"type": "pot", "volume_l": 11}}  # fmt: skip
    r = c.post("/api/emplacements", json=new)
    assert r.status_code == 201, r.text
    peser(api, 3.0, "z1-A3", sec=True)
    for sonde, masse in PESEES:
        peser(api, masse, "z1-A3", sonde=sonde)
    r = c.post("/api/pesees/appliquer", json={"emplacement": "z1-A3", "teneur_10kpa": 0.25})
    assert r.status_code == 200
    assert c.delete("/api/emplacements/z1-A3").status_code == 204
    with api.sessions() as s:
        assert not s.scalars(select(m.Pesee)).all()
        assert "z1-A3" not in s.scalars(select(m.Serre)).one().parametres["eau_sol"]
